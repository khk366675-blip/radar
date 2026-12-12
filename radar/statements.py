"""Read public DART statements for issuers with comparable supply contracts."""

import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlencode

from . import sources
from .contracts import cells, summarize
from .customs import put
from .financials import (
    FIELDS,
    REPORT,
    Unavailable,
    account,
    build,
    enddate,
    expected,
    money,
    periods,
    save_result,
)
from .store import connect, latest

SINGLE = "https://opendart.fss.or.kr/disclosureinfo/fnltt/singl/list.do?"
UNITS = {"원": 1, "천원": 1000, "백만원": 1000000}
TITLE = re.compile(
    r"(연결)?(포괄손익계산서|손익계산서|현금흐름표|자본변동표|재무상태표)"
)


def blocks(body):
    section = []
    for row in cells(body):
        if len(row) == 1 and TITLE.fullmatch(re.sub(r"\s+", "", row[0])):
            if section:
                yield section
            section = [row]
        elif section:
            section.append(row)
    if section:
        yield section


def parse_table(body, q, basis, rid):
    data = {"basis": basis, "q": q, "rid": rid}
    for section in blocks(body):
        title = re.sub(r"\s+", "", section[0][0])
        cash = title.endswith("현금흐름표")
        if not (cash or title.endswith("손익계산서")):
            continue
        if title.startswith("연결") != (basis == "CFS"):
            continue
        if len(section) < 5:
            continue
        if any(enddate(section[i + 1][0]) != expected(q, i) for i in (0, 1)):
            if cash:
                continue
            raise Unavailable("12월 결산·비교기간 확인")
        unit = re.fullmatch(
            r"\(단위:(원|천원|백만원)\)", re.sub(r"\s+", "", section[3][0])
        )
        if not unit:
            if cash:
                continue
            raise Unavailable("원화 단위 미확인")
        multiplier = UNITS[unit[1]]
        paired = any(
            [re.sub(r"\s+", "", s) for s in row] == ["3개월", "누적"] * 2
            for row in section[:8]
        )
        for row in section[4:]:
            k = account(row[0])
            if not k or (k == "cf") != cash:
                continue
            if cash:
                keys = ["cf"]
            elif paired:
                keys = [k, "y_" + k, "prev_" + k, "y_prev_" + k]
            elif q[-1] in "14":
                keys = [k, "prev_" + k]
            else:
                raise Unavailable("3개월 열 미확인")
            if len(row) <= len(keys):
                continue
            for key, s in zip(keys, row[1:]):
                val = money(s)
                if val is not None:
                    val *= multiplier
                if key in data and data[key] != val:
                    if cash:
                        data["cf"] = None
                        continue
                    raise Unavailable("동일 계정 값 충돌")
                data[key] = val
                if not cash and not paired:
                    data["y_" + key] = val
    if any(k not in data for k in FIELDS):
        raise Unavailable("손익계정 미확인")
    return data


def document(corp, q, toc):
    url = SINGLE + urlencode(
        {
            "textCrpCik": corp,
            "selectYear": q[:4],
            "reportCode": REPORT[q[-1]],
            "selectToc": toc,
        }
    )
    page = sources.fetch(url).decode("utf-8")
    link = re.search(
        r'src="https://dart[.]fss[.]or[.]kr/+(report/viewer[.]do[?]rcpNo=(\d{14})&[^"]+)"',
        page,
    )
    if not link:
        if "해당하는 내용이 없습니다" in page:
            return None
        raise Unavailable("DART 문서 주소 미확인")
    body = sources.fetch("https://dart.fss.or.kr/" + html.unescape(link[1])).decode(
        "utf-8"
    )
    if "손익계산서" not in re.sub(r"\s+", "", body) and re.search(
        "해당(?:사항)?\\s*없", body
    ):
        return None
    return parse_table(body, q, "CFS" if toc == 0 else "OFS", link[2])


def issuer(folder, stock, q, day):
    corp = stock["corp"]
    if not re.fullmatch(r"[0-9]{8}", corp):
        return {q: "법인코드 미확인"}
    path = folder / f"issuer_{corp}_{q}.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf8"))
        if saved["day"] == day:
            return saved["items"]
    items = {}
    for period in periods(q):
        try:
            time.sleep(0.3)
            item = document(corp, period, 0) or document(corp, period, 5)
            if not item:
                raise Unavailable("보고서 없음")
            items[period] = item
        except Unavailable as ex:
            items[period] = str(ex)
            return items
        except Exception:
            items[period] = "DART 원문 조회 실패"
            return items
    put(path, {"day": day, "items": items})
    return items


def companies(root, days):
    db = connect(root)
    try:
        last = db.execute(
            "SELECT max(started) FROM runs WHERE source='dart' AND status='정상'"
        ).fetchone()[0]
        if not last:
            raise Unavailable("공시 목록 없음 · 1번으로 수집하세요")
        ref = datetime.fromisoformat(last).astimezone(sources.KST).date()
        start = ref - timedelta(days - 1)

        def recent(src):
            return [r for r in latest(db, src) if str(start) <= r["day"] <= str(ref)]

        dart = recent("dart")
        corp = {r["code"]: r.get("corp", "") for r in dart}
        ranked = summarize(dart, recent("contracts"))["ranked"]
    finally:
        db.close()
    found = {}
    for r in ranked:
        code = r["code"]
        found.setdefault(
            code,
            dict(
                name=r["title"].split(" · ")[0],
                code=code,
                corp=corp[code],
                contract=r["uid"],
                scale=r["scale"],
                ratio=r["ratio"],
            ),
        )
    return list(found.values())[:40], str(ref)


def focus(root, q, today, days):
    stocks, ref = companies(root, days)
    folder = root / "finance"
    folder.mkdir(exist_ok=True)
    statements = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = pool.map(lambda stock: issuer(folder, stock, q, str(today)), stocks)
        for i, (stock, items) in enumerate(zip(stocks, tasks), 1):
            statements.update({(stock["code"], t): v for t, v in items.items()})
            if i % 5 == 0 or i == len(stocks):
                print(f"재무 원문 {i}/{len(stocks)}", flush=True)
    result = build(stocks, statements, q, today, "공급계약 · DART 원문")
    result.update(ref=ref, days=days)
    return save_result(root, "focus", result)
