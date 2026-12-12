"""Build a resumable index of annual product and sales disclosures for all listings."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from urllib.parse import urlencode

from . import sources
from .contracts import cells, clean, decode
from .customs import put
from .financials import API, DART


class Missing(ValueError):
    pass


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def annual_id(code, corp, key, today):
    params = {
        "crtfc_key": key,
        "corp_code": corp,
        "bgn_de": (today - timedelta(days=550)).strftime("%Y%m%d"),
        "end_de": today.strftime("%Y%m%d"),
        "pblntf_ty": "A",
        "last_reprt_at": "Y",
        "page_count": 100,
    }
    response = json.loads(sources.fetch(API + "list.json?" + urlencode(params)))
    if response.get("status") not in {"000", "013"}:
        raise Missing("정기공시 목록 오류")
    choices = []
    for item in response.get("list") or []:
        if item.get("stock_code") != code or item.get("corp_code") != corp:
            continue
        match = re.fullmatch(
            r"(?:\[[^\]]+\])*사업보고서\((20\d\d[.]\d\d)\)",
            re.sub(r"\s+", "", item.get("report_nm", "")),
        )
        if match and re.fullmatch("[0-9]{14}", item.get("rcept_no", "")):
            choices.append((match[1], item["rcept_no"]))
    if not choices:
        raise Missing("사업보고서 미확인")
    return max(choices)[1]


def history(page):
    sel = re.search(
        r'<select\b[^>]*id=["\']history["\'][^>]*>(.*?)</select>', page, re.S | re.I
    )
    found = (
        re.findall(
            r'<option[^>]*rcpNo=(\d{14})"[^>]*title="(?:\[[^\]]+\])*사업보고서"', sel[1]
        )
        if sel
        else []
    )
    if not found:
        raise Missing("직전 사업보고서 미확인")
    return found[0]


def business_url(page, rid, corp):
    if not re.search(r"<title>[^<]*/[^/<]*사업보고서/", page):
        raise Missing("사업보고서 유형 확인")
    if corp and f"openCorpInfoNew('{corp}'" not in page:
        raise Missing("법인코드 불일치")
    fields = ("rcpNo", "dcmNo", "eleId", "offset", "length", "dtd")
    for part in re.split(r"var\s+node1\s*=\s*\{\s*\}", page)[1:]:
        values = dict(
            re.findall(r"""node1\[['"](\w+)['"]\]\s*=\s*"([^"]*)""", part[:1000])
        )
        if re.sub(r"\s+", "", values.get("text", "")) not in {
            "II.사업의내용",
            "Ⅱ.사업의내용",
        }:
            continue
        if values.get("rcpNo") != rid or not all(
            re.fullmatch("[0-9]+", values.get(k, "")) for k in fields[:-1]
        ):
            continue
        if not re.fullmatch(r"dart[0-9]+[.]xsd", values.get("dtd", "")):
            continue
        return "https://dart.fss.or.kr/report/viewer.do?" + urlencode(
            {k: values[k] for k in fields}
        )
    raise Missing("사업의 내용 목차 미확인")


def excerpts(page):
    """Extract selected section evidence. Never search arbitrary mentions in notes."""
    heading = re.compile(
        r"""<p\b[^>]*class=['"]section-[12]['"][^>]*>(.*?)</p>""", re.S | re.I
    )
    markers = list(heading.finditer(page))
    result = {"products": [], "sales": []}
    overview = []
    for i, m in enumerate(markers):
        title = re.sub(r"\s+", "", clean(m[1]))
        body = page[
            m.end() : markers[i + 1].start() if i + 1 < len(markers) else len(page)
        ]
        if re.match(r"1[.]사업의개요", title):
            overview = [
                clean(text)[:200]
                for text in re.split(
                    r"<br\s*/?>|</p>",
                    re.sub(r"<table\b.*?</table>", " ", body, flags=re.S | re.I),
                    flags=re.I,
                )
                if len(clean(text)) >= 10
            ][:10]
            continue
        if re.match(r"2[.]주요(?:제품|상품|서비스)", title):
            key = "products"
        elif re.match(r"4[.]매출", title):
            key = "sales"
        else:
            continue
        # Keep the first descriptive cells as context. Amounts without units or
        # year headers are not treated as numerical evidence.
        lines = []
        for row in cells(body):
            labels = []
            for item in row:
                if not re.search("[가-힣a-zA-Z]", item):
                    continue
                if re.fullmatch(
                    r"(?:수출|내수|국내|국외|기타|해외|합계|계|총계|구분|제품|상품|소계|매출|서비스|매출액|금액|비율|비중|품목|제?\d+[기년].*)",
                    item.replace(" ", ""),
                ):
                    continue
                if re.search(
                    "^중량$|단위|기준일|매출유형|사업부문|원재료|주요고객|거래처|매입|주요매출처|고객사|판매처|[가-힣]당가격",
                    item.replace(" ", ""),
                ):
                    continue
                labels.append(item)
            if labels and not re.search(
                "구체적용도|주요상표|제품명등|매출액[(]|제품특징|분류코드|제품의개요|판매조직도|판매경로도|^중량$",
                "".join(labels).replace(" ", ""),
            ):
                lines.append(" · ".join(dict.fromkeys(labels[:3]))[:170])
        prose = re.sub(r"<table\b.*?</table>", " ", body, flags=re.S | re.I)
        for sentence in re.split(r"<br\s*/?>|</p>|(?<=다[.])\s+", prose, flags=re.I):
            line = clean(sentence)
            if (
                len(line) >= 15
                and re.search("제조|생산|판매|공급|서비스|매출|수출", line)
                and not re.search("매입|주요고객|거래처|판매처|고객사|원재료", line)
            ):
                lines.append(line[:200])
        for line in dict.fromkeys(lines):
            if not re.search("[가-힣a-zA-Z]{2}", line.replace(" ", "")) or re.fullmatch(
                r"(?:제품명|품목명|주요제품|실적|매출구분|전년동기|주요제품및서비스|매출실적|매출액|제품의내용|수주상황|판매경로|매출현황|사업내용|금액|구분|사업부|제품군|사업내용|품목|품명|제품별|항목|주요품목|제품및서비스|용도|판매유형|매출유형|설명|매출액및비율|제\d+기|[·])+",
                line.replace(" ", ""),
            ):
                continue
            result[key].append(line)
            if len(result[key]) >= 14:
                break
    if not any(result.values()) and overview:
        result["overview"] = overview
    if not any(result.values()):
        raise Missing("제품·매출 본문 미확인")
    return result


def fetch_company(code, corp, key, financial, today, old):
    rid = None
    if key and corp:
        try:
            rid = annual_id(code, corp, key, today)
        except (Missing, RuntimeError, ValueError):
            if not financial:
                raise
    via_history = not rid
    if not rid:
        recent = financial.get("rid", "")
        if not re.fullmatch("[0-9]{14}", recent):
            raise Missing("법인코드 또는 정기보고서 필요")
        rid = (
            recent
            if financial["q"].endswith("4")
            else history(decode(sources.fetch(DART + recent)))
        )
    if old.get("rid") == rid:
        return dict(old, via_history=via_history)
    if old.get("rid") and rid < old["rid"] and via_history:
        raise Missing("과거 보고서로 변경 보류")
    main = decode(sources.fetch(DART + rid))
    url = business_url(main, rid, corp)
    data = excerpts(decode(sources.fetch(url)))
    return dict(
        data, rid=rid, via_history=via_history, url=url, checked=str(today), corp=corp
    )


def queue(items, records, today):
    # Unseen companies always come first. No ranking, signal or sector affects membership.
    def order(code):
        x = records.get(code, {})
        return x.get("attempt", ""), hashlib.sha256(code.encode()).hexdigest()

    codes = []
    for stock in items:
        code = stock["code"]
        record = records.get(code, {})
        delay = 1 if record.get("error") else 30
        if record.get("name", stock["name"]) != stock["name"] or record.get(
            "attempt", ""
        ) <= str(today - timedelta(days=delay)):
            codes.append(code)
    return sorted(codes, key=order)


def run(root, limit, today=None):
    today = today or datetime.now(sources.KST).date()
    catalog = read(root / "listed.json")
    items = catalog.get("items", [])
    if items and not any(x.get("industry") for x in items):
        try:
            # Enrich legacy catalogs without changing the historical universe.
            sectors = {
                r["code"]: r["industry"]
                for r in sources.listings(sources.fetch(sources.LIST_URL))
            }
            for row in items:
                row["industry"] = sectors.get(row["code"], "")
            put(root / "listed.json", catalog)
        except Exception:
            print("업종 갱신 실패 · 기존 상장사 목록 사용")
    if not items:
        print("상장사 목록이 없습니다. 먼저 1번을 실행하세요.")
        return 1
    key = os.environ.get("DART_API_KEY", "").strip()
    ids = read(root / "finance" / "codes.json").get("mapping", {})
    market = {r["code"]: r for r in read(root / "market.json").get("rows", [])}
    if not (ids and key) and not market:
        print("전 종목 자료가 필요합니다. 11번을 먼저 실행하세요.")
        return 1
    folder = root / "business"
    folder.mkdir(exist_ok=True)
    records = read(folder / "index.json")
    targets = queue(items, records, today)[:limit]
    names = {x["code"]: x["name"] for x in items}

    def worker(code):
        time.sleep(0.3)
        old = records.get(code, {})
        corp = ids.get(code, "")
        if (old.get("corp") and old["corp"] != corp) or old.get("name") != names[code]:
            old = {}
        try:
            item = fetch_company(code, corp, key, market.get(code, {}), today, old)
            return dict(item, name=names[code], attempt=str(today), error="")
        except Missing as exc:
            reason = str(exc)
        except Exception as exc:
            reason = "조회 오류 · " + type(exc).__name__
        return dict(old, name=names[code], attempt=str(today), error=reason)

    print(
        f"사업보고서 조회 대상 {len(targets)}개사 · 저장된 결과에서 이어서 실행",
        flush=True,
    )
    failed = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = {pool.submit(worker, c): c for c in targets}
        for i, future in enumerate(as_completed(pending), 1):
            code = pending[future]
            item = future.result()
            failed += bool(item["error"])
            records[code] = item
            if i % 5 == 0 or i == len(targets):
                put(folder / "index.json", records)
                print(f"사업보고서 {i}/{len(targets)} · 미확인 {failed}", flush=True)
    return 2 if failed else 0
