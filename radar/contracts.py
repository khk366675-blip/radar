"""DART exchange filings. Keep receipt-level evidence separate from issuer sales."""

from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlencode

from . import sources
from .store import latest, save

BASE = "https://dart.fss.or.kr"
SCHEMA = 1


def kind(title):
    title = re.sub(r"\s+", "", title.split(" · ", 1)[-1])
    if not re.search("공급계약|판매계약", title):
        return None
    if re.search("해지|철회|해제", title):
        return "해지·철회"
    if "정정" in title:
        return "정정"
    return "체결" if "체결" in title else "기타"


def receipt(row):
    m = re.search(r"[?&]rcpNo=(\d{14})(?:&|$)", row["link"])
    return m[1] if m else ""


def viewer(main, rid):
    if not re.fullmatch(r"[0-9]{14}", rid):
        raise ValueError("접수번호")
    page = main.decode("utf-8", "replace")
    for args in re.findall(r"\bviewDoc\s*\(([^)]{1,220})\)", page):
        p = [x.strip(" \r\t\n'\"") for x in args.split(",")]
        if (
            len(p) >= 6
            and p[0] == rid
            and p[5] == "HTML"
            and all(re.fullmatch("[0-9]+", x) for x in p[1:5])
        ):
            url = (
                BASE
                + "/report/viewer.do?"
                + urlencode(
                    dict(
                        zip(
                            ("rcpNo", "dcmNo", "eleId", "offset", "length", "dtd"),
                            p[:6],
                        )
                    )
                )
            )
            break
    else:
        raise ValueError("본문 주소 미확인")
    family = re.search(
        r"""<select\b[^>]*\bid=['"]family['"][^>]*>(.*?)</select>""",
        page,
        re.IGNORECASE | re.DOTALL,
    )
    ids = re.findall(r"rcpNo=([0-9]{14})", family[1]) if family else []
    return url, sorted(set(ids) - {rid}) if rid in ids else []


def decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp949", "replace")


def clean(val):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", val)).split())


def cells(page):
    # Use individual cells, retaining the leading '-' on counterparty revenue.
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.IGNORECASE | re.DOTALL):
        line = [
            clean(x)
            for x in re.findall(
                r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.IGNORECASE | re.DOTALL
            )
        ]
        if line:
            yield line


def integer(s):
    if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*원?", s):
        return int(s.replace(",", "").replace("원", "").strip())


def day(s):
    try:
        return date.fromisoformat(s.replace(".", "-").replace("/", "-"))
    except ValueError:
        return None


def correction_amount(value):
    # Some rows combine total and ratio in a single cell. Only an
    # unambiguous first amount and optional percent are eligible.
    m = re.fullmatch(
        r"(?:-\s+)?([0-9][0-9,]*)\s*원?(?:\s+[-(]?\s*[0-9]+(?:\.[0-9]+)?%?\)?)?", value
    )
    return integer(m[1]) if m else None


def amended(prefix, amount, stop, allow_confirmed=False):
    changes = {}
    for row in prefix:
        field = row[0].replace(" ", "")
        if len(row) == 2 and "정정사유" in field:
            changes["reason"] = row[1]
        if len(row) != 3:
            continue
        before, after = row[-2:]
        if "계약내역" in field and "계약금액" in before:
            field += before.split(":")[0].replace(" ", "")
            before = re.sub(r"^.*?계약금액\s*[:：]\s*", "", before)
            after = re.sub(r"^.*?계약금액\s*[:：]\s*", "", after)
        if (
            "계약금액" in field
            and not re.search("조건부|외화|기타투자", field)
            and ("확정" not in field or allow_confirmed)
        ):
            was = correction_amount(before)
            current = correction_amount(after)
            if was is not None and current is not None and amount is not None:
                if current == amount:
                    changes["old_amount"] = was
                    changes["delta"] = amount - was
                else:
                    changes["conflict"] = True
        if (
            ("종료일" in field or field.endswith("계약기간"))
            and stop
            and day(before)
            and day(after) == stop
        ):
            changes["old_end"] = str(day(before))
            changes["moved_days"] = (stop - day(before)).days
    if changes.get("conflict"):
        changes.pop("old_amount", None)
        changes.pop("delta", None)
    return changes


def parse(data, row, asof=None):
    page = decode(data)
    lines = list(cells(page))
    heading = next(
        (
            i
            for i, x in enumerate(lines)
            if len(x) == 2
            and re.match(r"1[.]판매[·ㆍ・]?공급계약", x[0].replace(" ", ""))
        ),
        None,
    )
    if heading is None:
        raise ValueError("계약표 미확인")
    body = lines[heading:]
    values = {}
    for fields in body:
        if len(fields) >= 2:
            k = re.sub(r"^\d+[.]", "", fields[-2].replace(" ", ""))
            values.setdefault(k, fields[-1])

    def get(*keys):
        return next(
            (
                values[k]
                for k in keys
                if k in values and values[k] not in ("", "-", "—")
            ),
            "",
        )

    tag = kind(row["title"])
    cancel = tag == "해지·철회" or "해지" in body[0][0]
    correction = tag == "정정" or any(
        "정정사유" in x[0].replace(" ", "") for x in lines[:heading]
    )
    tag = "해지·철회" if cancel else "정정" if correction else tag
    amount = (
        integer(get("해지금액(원)", "계약해지금액(원)"))
        if cancel
        else integer(get("계약금액총액(원)", "계약금액(원)"))
    )
    confirmed = integer(get("확정계약금액", "확정계약금액(원)"))
    contingent = integer(get("조건부계약금액", "조건부계약금액(원)"))
    sales = integer(get("최근매출액(원)"))
    ratio = get("매출액대비(%)").rstrip("%").strip()
    percent = float(ratio) if re.fullmatch(r"\d+(?:\.\d+)?", ratio) else None
    start = day(get("시작일"))
    end = day(get("종료일"))
    duration = (end - start).days + 1 if start and end and end >= start else None
    region = get("판매ㆍ공급지역", "판매·공급지역", "판매공급지역")
    subject = get("-체결계약명", "체결계약명") or body[0][-1]
    party = get("계약상대방", "계약상대")
    relation = get("-회사와의관계")
    signed = get("계약(수주)일자", "해지일자")
    conditional = bool(contingent) or get("조건부계약여부") == "해당"
    facts = amended(
        lines[:heading], amount, end, not conditional and confirmed == amount
    )
    if cancel:
        facts["reason"] = get("주요해지사유", "해지사유") or facts.get("reason", "")
    issues = ["정정표·본문 불일치"] if facts.get("conflict") else []
    if not amount:
        issues.append("금액 미확인")
    if not sales:
        issues.append("매출 기준 미확인")
    if not duration:
        issues.append("기간 확인")
    if (
        sales
        and amount
        and percent is not None
        and abs(amount / sales * 100 - percent) > 0.11
    ):
        issues.append("비율 불일치")
    if conditional and not confirmed:
        issues.append("확정분 미확인")
    if confirmed and amount and confirmed + (contingent or 0) != amount:
        issues.append("확정분 불일치")
    base = confirmed if confirmed is not None else amount
    if not cancel and base == 0:
        issues.append("확정분 없음")
    if end and asof and end < asof and tag == "체결":
        issues.append("기간 종료")
    scale = None
    if not issues and tag == "체결":
        scale = 100 * base / sales * min(1, 365 / duration)
    flags = []
    if conditional:
        flags.append("조건부 포함")
    if get("유보기한"):
        flags.append("공시유보 확인")
    if not party:
        flags.append("상대 미공개")
    if relation and relation not in (
        "없음",
        "해당없음",
        "해당 없음",
        "미해당",
        "없 음",
        "관계없음",
        "관계 없음",
    ):
        flags.append("관계 · " + relation[:40])
    if start and (day(row["day"]) - start).days > 90:
        flags.append("시작 후 90일 경과")
    if "자회사" in row["title"]:
        flags.append("자회사 공시")
    if re.search(
        "예상물량|예상금액|추정금액|예상수량|추정치", clean(page).replace(" ", "")
    ):
        flags.append("추정 근거 확인")
    return dict(
        tag=tag,
        amount=amount,
        confirmed=confirmed,
        contingent=contingent,
        sales=sales,
        ratio=percent,
        subject=subject,
        party=party,
        region=region,
        signed=signed,
        start=str(start or ""),
        end=str(end or ""),
        days=duration,
        scale=scale,
        flags=flags,
        issues=issues,
        refs=sorted(set(re.findall(r"rcpNo=([0-9]{14})", page))),
        **facts,
    )


def load_document(row, root, fetch, asof):
    rid = receipt(row)
    if not rid:
        raise ValueError("접수번호 누락")
    folder = root / "contracts" / rid[:6]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (rid + ".html")
    meta = folder / (rid + ".json")
    if target.is_file() and meta.is_file():
        raw = target.read_bytes()
        context = json.loads(meta.read_text(encoding="utf-8"))
        if context["digest"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("캐시 불일치")
        cached = True
    else:
        url, family = viewer(fetch(BASE + "/dsaf001/main.do?rcpNo=" + rid), rid)
        raw = fetch(url)
        context = {
            "viewer": url,
            "family": family,
            "digest": hashlib.sha256(raw).hexdigest(),
            "retrieved": datetime.now(sources.KST).isoformat(),
        }
        cached = False
    result = parse(raw, row, asof)
    if not cached:
        for path, data in ((target, raw), (meta, json.dumps(context).encode())):
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
    return {**row, **context, **result, "uid": rid, "schema": SCHEMA}


def collect(db, root, start, today, now):
    tasks = [
        x
        for x in latest(db, "dart")
        if str(start) <= x["day"] <= str(today) and kind(x["title"])
    ]
    lock = threading.Lock()

    def paced(url):
        with lock:
            time.sleep(0.42)
        return sources.fetch(url, 3000000)

    def worker(row):
        try:
            return load_document(row, root, paced, today)
        except Exception as ex:
            return {
                **row,
                "uid": receipt(row) or row["uid"],
                "error": type(ex).__name__,
            }

    failed = added = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, result in enumerate(pool.map(worker, tasks), 1):
            if "error" in result:
                failed += 1
            else:
                added += save(db, "contracts", [result], now)
            if i == 1 or i % 10 == 0 or i == len(tasks):
                print(f"공급계약 원문 {i}/{len(tasks)} · 실패 {failed}", flush=True)
    return failed, len(tasks) - failed, added


def summarize(dart, details):
    """Annotate only explicit links between filings of the same issuer."""
    by_id = {x["uid"]: x for x in details}
    groups = {"ranked": [], "review": [], "changes": [], "missing": []}
    affected = set()
    for x in details:
        if x["tag"] in ("정정", "해지·철회"):
            for rid in x["family"] + x["refs"]:
                affected.add((x["code"], rid))
    for raw in dart:
        if not kind(raw["title"]):
            continue
        rid = receipt(raw)
        x = by_id.get(rid)
        if not x or x["code"] != raw["code"]:
            groups["missing"].append(raw)
            continue
        if x["tag"] != "체결":
            groups["changes"].append(x)
            continue
        exclude = list(x["issues"])
        if (x["code"], rid) in affected:
            exclude.append("연결된 정정·해지 확인")
        if "자회사 공시" in x["flags"]:
            exclude.append("자회사 공시")
        if exclude or x["scale"] is None:
            groups["review"].append({**x, "issues": exclude})
        else:
            groups["ranked"].append(x)
    groups["ranked"].sort(key=lambda x: (x["scale"], x["amount"]), reverse=True)
    groups["changes"].sort(
        key=lambda x: (x["tag"] == "해지·철회", abs(x.get("delta", 0)), x["day"]),
        reverse=True,
    )
    return groups


def from_saved_list(root, days):
    from datetime import timedelta, timezone

    from .store import connect

    db = connect(root)
    try:
        last = db.execute(
            "SELECT max(started) FROM runs WHERE source='dart' AND status='정상'"
        ).fetchone()[0]
        if not last:
            print("저장된 OpenDART 목록이 없습니다. 먼저 1번으로 수집하세요.")
            return 1
        today = datetime.fromisoformat(last).astimezone(sources.KST).date()
        failed, total, added = collect(
            db,
            root,
            today - timedelta(days - 1),
            today,
            datetime.now(timezone.utc).isoformat(),
        )
        from .customs import put

        put(
            root / "contract_attempt.json",
            {
                "at": datetime.now(sources.KST).strftime("%Y-%m-%d %H:%M"),
                "ref": str(today),
                "total": total,
                "failed": failed,
            },
        )
        print("공급계약 본문", total, "신규·변경", added, "실패", failed)
        return 2 if failed else 0
    finally:
        db.close()
