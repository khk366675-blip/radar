"""Same-item follow-up. Keep cumulative sales distinct from single quarters."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import time
from datetime import date, datetime
from urllib.parse import urlencode

from . import amounts, annual, business, changes, financials
from .customs import put


class Hold(ValueError):
    pass


def positive(row):
    return row["growth"] > 0 and row["change"] > 0 and row["op"] > 0


def company_pair(q, period, asof):
    """Validate the two adjacent single quarters independently of product data."""
    p = q.get("prior")
    if not p or not re.fullmatch(r"20\d\dQ[1-4]", period) or q.get("q") != period:
        return
    if (p.get("q") != financials.previous(period) or p.get("basis") != q.get("basis")
            or q.get("basis") not in {"CFS", "OFS"} or p.get("rid") == q.get("rid")):
        return
    parts = []
    for x in (p, q):
        rid = x.get("rid", "")
        if (not re.fullmatch(r"\d{14}", rid) or rid[:8] > asof.replace("-", "")
                or any(type(x.get(k)) is not int for k in financials.FIELDS)
                or min(x["rev"], x["prev_rev"]) <= 0):
            return
        m = financials.metrics(x)
        parts.append(dict(q=x["q"], rid=rid, growth=m["growth"],
                          change=m["change"], op=x["op"], margin=m["margin"]))
    return dict(parts=parts, sustained=all(map(positive, parts)))


def periods(q):
    year, n = int(q["q"][:4]), int(q["q"][-1])
    return [f"{y}Q{i}" for y in (year-1, year) for i in (n-1, n)]


def identity(row, q):
    """Invalidate on changed receipts, restated data or any changed annual evidence."""
    items = [(x["label"], x["before"], x["after"], x["current"]["path"])
             for x in row["sales"] if "delta" in x]
    cols = ["q", "basis", "rid", "rev", "prev_rev", "y_rev", "y_prev_rev"]
    key = [1, row["corp"], row["prev_rid"], row["rid"], row.get("body_rid"),
           row.get("prev_body_rid"), row.get("sales_version"), items,
           [[x.get(k) for k in cols] for x in (q["prior"], q)]]
    return hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()


def eligible(row, q, market):
    if (row.get("error") or row.get("skip") or not q or row.get("name") != q.get("name")
            or q.get("corp") not in (None, "", row["corp"])
            or changes.needs_sales_review(row)
            or not any("delta" in a for a in row.get("sales", []))):
        return False
    period, asof = market.get("period", ""), market.get("asof", "")
    if (not re.fullmatch(r"\d{8}", row.get("corp", ""))
            or not re.fullmatch(r"20\d\d-\d\d-\d\d", asof)
            or not company_pair(q, period, asof) or period[-1] not in "23"
            or row.get("period") != f"{int(period[:4])-1}.12"
            or any(row.get(k, "9")[:8] > asof.replace("-", "") for k in ("prev_rid", "rid"))):
        return False
    return all(type(x.get(k)) is int and x[k] > 0
               for x in (q["prior"], q) for k in ("y_rev", "y_prev_rev"))


def receipts(code, corp, q, key, cutoff):
    params = dict(crtfc_key=key, corp_code=corp, pblntf_ty="A", last_reprt_at="Y",
                  bgn_de=f"{int(q['q'][:4])-1}0101", end_de=cutoff.strftime("%Y%m%d"),
                  page_count=100)
    payload = json.loads(business.sources.fetch(financials.API+"list.json?"+urlencode(params)))
    business.check_status(payload)
    if (payload.get("status") != "000" or str(payload.get("total_page", 1)) != "1"
            or str(payload.get("total_count", len(payload.get("list", [])))) != str(len(payload.get("list", [])))):
        raise business.Missing("정기공시 목록 확인")
    required = periods(q)
    out = {}
    for x in payload.get("list", []):
        if (x.get("corp_code") != corp or (x.get("stock_code") or "").strip() not in {"", code}
                or "철" in (x.get("rm") or "")):
            continue
        m = re.fullmatch(r"(?:\[기재정정\])?(분기|반기)보고서\((20\d\d)\.(03|06|09)\)",
                         amounts.compact(x.get("report_nm", "")))
        if not m or (m[1] == "반기") != (m[3] == "06"):
            continue
        period = m[2]+"Q"+str(int(m[3])//3)
        rid = x.get("rcept_no", "")
        if period not in required or not re.fullmatch(r"\d{14}", rid):
            continue
        closing = m[2]+m[3]+("31" if m[3] == "03" else "30")
        if period in out or not closing < rid[:8] <= params["end_de"]:
            raise Hold("접수일 또는 중복 공시 확인")
        out[period] = rid
    if set(out) != set(required) or len(set(out.values())) != 4:
        raise Hold("양년 동기 원문 4건 미확보")
    if any(out[x["q"]] != x["rid"] for x in (q, q["prior"])):
        raise Hold("전사 실적과 접수번호 불일치")
    return {p: out[p] for p in required}


def read_page(root, key, rid, corp, period):
    path = root / "business" / "interim" / corp / (rid+".json.gz")
    token = [rid, corp, period, 1]
    saved = annual.read_cache(path, token)
    if saved and saved[0] == rid and saved[2] == annual.XML:
        return saved[1]
    time.sleep(0.25)
    _, page = annual.download(key, rid, corp, financials.REPORT[period[-1]], listed_period=period)
    annual.save_cache(path, token, rid, page, annual.XML)
    return page


def period_view(rows, caption, note, period):
    """Resolve alternative headings only in a receipt-bound quarterly filing.

    This supplies a column label, never a value. The ordinary parser must still
    reconcile that column to the independently filed cumulative statement.
    """
    year, q = period[:4], period[-1]
    month = 3 * int(q)
    day = 31 if q == "1" else 30
    header = list(map(amounts.compact, rows[0]))
    context = amounts.compact(caption)
    text = context + amounts.compact(note) + "".join(header)
    if re.search(r"단독|당분기만|개월|월간|전망|추정|예측|계획|목표|가이던스|직전분기|하반기|[~∼]", text):
        return
    # A closing date is not in itself a duration. Only allow one explicit
    # sales column, a matching period end and the full statement tie-out.
    dates = re.findall(r"(?<!\d)(20\d\d)(?:년|[./-])0?(\d{1,2})(?:월|[./-])0?(\d{1,2})(?!\d)", context)
    if any((y, int(m), int(d)) != (year, month, day) for y, m, d in dates):
        return
    if dates and not any(amounts.YEAR.search(h) for h in header):
        cols = [j for j, h in enumerate(header)
                if re.fullmatch(r"매출액(?:\((?:비율|비중|%)\))?", h)]
        if (len(cols) != 1 or set(amounts.YEAR.findall(context)) != {year}
                or re.search(r"분기|반기|개월|전기|전년|누계|제\d+기", text)):
            return
        j = cols[0]
        header[j] = year + "년" + {"1": "1분기", "2": "반기", "3": "3분기"}[q] + header[j]
        return [header, *rows[1:]], "결산 기준일·누적 합계 대조"

    if re.search("분기|반기", amounts.compact(note)):
        return
    current = []
    for j, h in enumerate(header):
        years = set(amounts.YEAR.findall(h))
        if not years or not re.search("분기|반기", h):
            continue
        if len(years) != 1:
            return
        y = next(iter(years))
        if y < year:
            if re.search(r"당분기|당반기", h):
                return
            # Exclude explicitly dated prior-year comparator headings from
            # the current-period selector. Their original columns stay put.
            header[j] = y + "년비교기간"
            continue
        if y != year:
            return
        tag = re.sub(r"20\d\d(?:년도?)?|제\d+기|[()\[\]]", "", h)
        label = {"1": r"(?:1분기|당분기|분기)", "2": r"(?:상반기|반기|당반기|2분기)",
                 "3": r"(?:3분기|당분기|분기)"}[q]
        match = re.fullmatch(label + r"(?:누적|누계)?(매출액(?:비율|비중|%)?)?", tag)
        if not match:
            return
        current.append(j)
        header[j] = year + "년" + {"1": "1분기", "2": "반기", "3": "3분기"}[q] + (match[1] or "")
    if current and len(current) <= 2 and header != list(map(amounts.compact, rows[0])):
        return [header, *rows[1:]], "공시 기간·누적 합계 대조"


def interim_table(rows, caption, note, period, total, basis):
    """Select a marked interim column, then prove YTD with statement totals."""
    year, q = period[:4], period[-1]
    label = {"1": "1분기", "2": "(?:당?반기|2분기)", "3": "(?:3분기|당분기)"}[q]
    if len(rows) < 3:
        return
    heading = list(map(amounts.compact, rows[0]))
    context = amounts.compact(caption)
    if re.search(r"(?:[1-4]분기|반기)", re.sub(label, "", context)):
        return
    for start, end in re.findall(r"([0-9'’./-]+)[~∼]([0-9'’./-]+)", context):
        prefix = rf"(?:{year}|['’]{year[-2:]})[./-]"
        month = 3*int(q)
        day = 31 if q == "1" else 30
        if (not re.fullmatch(prefix+r"0?1[./-]0?1[.]?", start)
                or not re.fullmatch(prefix+rf"0?{month}[./-]{day}[.]?", end)):
            return
    if re.search(r"전망|예상|3개월|월간|실적예측|계획|목표|직전분기|분기단독|당분기만|연결조정|내부거래",
                 context + "".join(heading) + amounts.compact(note)):
        return
    marker = re.compile(label)
    tagged = [j for j, h in enumerate(heading) if marker.search(h)]
    if tagged:
        for j in tagged:
            if "당분기" in heading[j] and not re.search("누적|누계", heading[j]+context):
                return
            if set(amounts.YEAR.findall(heading[j])) not in ({year}, set()):
                return
            if not amounts.YEAR.search(heading[j]) and not re.search(r"제\d+기", heading[j]):
                return
    elif (not marker.search(context) or set(amounts.YEAR.findall(context)) != {year}
          or any(amounts.YEAR.search(h) for h in heading)):
        return
    # Make an isolated parser view only after checking the interim label.
    # No annual column may masquerade as the target period.
    if any(year in amounts.YEAR.findall(h) and j not in tagged for j, h in enumerate(heading)):
        return
    for j in tagged:
        h = re.sub(r"20\d\d(?:년도?)?|제\d+기|[()\[\]]|누계|누적", "", heading[j])
        h = marker.sub("", h)
        h = re.sub(rf"^0?{int(q)*3}월", "", h)
        if h not in {"", "매출액", "매출액비율", "매출액비중", "매출액%"}:
            return
        heading[j] = year+"년"+h
    if not tagged:
        # Only a single undated, explicit sales column with an exact period caption.
        if heading.count("매출액") != 1:
            return
        heading[heading.index("매출액")] = year+"년매출액"
    context = re.sub(r"['’]?\d{2,4}[./-]0?1[./-]0?1[.]?[~∼]['’]?\d{2,4}[./-]0?[369][./-]3[01]", "", context)
    context = marker.sub("", context)
    # Keep word boundaries for scope extraction (e.g. 사업부문 vs a named division).
    scope = amounts.scope(" ".join([caption, *rows[0], note]))
    if not scope:
        return
    meta = {}
    parsed = changes.product_table([heading, *rows[1:]], year, context, note, meta, False)
    if not parsed:
        return
    info = meta["sales"]
    col = info.get("current", {})
    reported = col.get("total")
    if not reported or info["reason"]:
        return
    if ("연결" in scope and basis != "CFS"
            or re.search("별도|개별", scope) and basis != "OFS"):
        return
    if reported["won"] <= 0 or abs(reported["won"] - total) > min(reported["step"], total//1000):
        raise Hold("전사 누적 매출과 품목 표 합계 불일치")
    return dict(entries=parsed[1], scope=scope, unit=info["unit"],
                accounting=sorted(amounts.accounting_basis(info)),
                header=rows[0][col["column"]-1], column=col["column"],
                total=reported["won"], statement=total, gap=col["gap"])


def extract(page, period, total, basis):
    found, fallback = [], []
    for grid, cap, note, number, _ in changes.product_grids(page):
        t = interim_table(grid, cap, note, period, total, basis)
        if not t and len(grid) >= 3:
            view = period_view(grid, cap, note, period)
            if view:
                fallback.append((view, grid, cap, note, number))
        if t:
            found.append(dict(t, table=number))
    # A date-only subsidiary table must not displace an explicit period
    # table already reconciled to the issuer's consolidated statement.
    if not found:
        for (adjusted, proof), grid, cap, note, number in fallback:
            t = interim_table(adjusted, cap, note, period, total, basis)
            if t:
                found.append(dict(t, table=number, header=grid[0][t["column"]-1],
                                  proof=proof, caption=cap[-250:]))
    if len(found) != 1:
        raise Hold("누적 기간·표·합계 확인 불가" if not found else "누적 매출 표 중복")
    return found[0]


def growth(before, after, tolerance):
    change = after-before
    return dict(before=before, after=after, delta=change, tolerance=tolerance,
                growth=round(100*change/before, 5) if before > 0 else None,
                direction=("증가" if change > tolerance else "감소" if change < -tolerance
                           else "차이 미확정"))


def reconcile(row, q, pages):
    p = q["prior"]
    totals = [p["y_prev_rev"], q["y_prev_rev"], p["y_rev"], q["y_rev"]]
    if any(abs(totals[j+1]-totals[j]-q[k]) > 1000
           for j, k in [(0, "prev_rev"), (2, "rev")]):
        raise Hold("전사 누적 차액과 단일 분기 불일치")
    tables = []
    for period, total in zip(periods(q), totals):
        try:
            tables.append(extract(pages[period], period, total, q["basis"]))
        except Hold as exc:
            raise Hold(period+" · "+str(exc)) from None
    if len({t["scope"] for t in tables}) != 1 or len({tuple(t["accounting"]) for t in tables}) != 1:
        raise Hold("분기별 연결·별도 또는 인식 기준 변경")
    annual_info = row["target"]["sales"]
    scope = annual_info["scope"]
    if (("연결" in scope and q["basis"] != "CFS")
            or (re.search("별도|개별", scope) and q["basis"] != "OFS")
            or sorted(amounts.accounting_basis(annual_info)) != tables[0]["accounting"]):
        raise Hold("연간·분기 매출 기준 차이")
    items = {}
    for a in row["sales"]:
        if "delta" not in a:
            continue
        key = changes.norm(a["label"])
        path = list(map(changes.norm, a["current"]["path"]))
        cells = []
        for t in tables:
            entry = t["entries"].get(key, {})
            v = entry.get("sales", {})
            cell = v.get("current", {})
            if (v.get("duplicate") or list(map(changes.norm, v.get("path", []))) != path
                    or cell.get("won", -1) < 0):
                break
            share = entry.get("value")
            if share is not None and abs(share-100*cell["won"]/t["total"]) > 0.5 + 100*cell["step"]/t["total"]:
                break
            cells.append(dict(cell, row=v["row"]))
        if len(cells) != 4:
            continue
        b0, b1, d0, d1 = [x["won"] for x in cells]
        if b1 < b0 or d1 < d0:
            continue
        earlier = growth(b0, d0, (cells[0]["step"]+cells[2]["step"])/2)
        last = growth(b1-b0, d1-d0, sum(x["step"] for x in cells)/2)
        items[a["label"]] = dict(earlier=earlier, last=last, cells=cells,
                                 sustained=a["delta"] > 0 and earlier["direction"] == last["direction"] == "증가")
    if not items:
        raise Hold("동일 품목·경로 또는 누적 차액 검증 불가")
    for t in tables:
        del t["entries"]
    return dict(items=items, tables=tables)


def review_cached(root, row, q, record, asof):
    """Recheck held periods using the original four receipts, without fetching."""
    if (not isinstance(record.get("hold"), str) or "누적 기간·표·합계" not in record["hold"]
            or record.get("items") or record.get("error") or record.get("asof") != asof
            or record.get("id") != identity(row, q)):
        return record
    links = record.get("links")
    required = periods(q)
    if not isinstance(links, dict) or set(links) != set(required):
        return record
    corp = row["corp"]
    if (not re.fullmatch(r"\d{8}", corp) or links[q["q"]] != q["rid"]
            or links[q["prior"]["q"]] != q["prior"]["rid"]):
        return record
    pages = {}
    for period in required:
        rid = links[period]
        close = period[:4] + {"1": "0331", "2": "0630", "3": "0930"}[period[-1]]
        if (not isinstance(rid, str) or not re.fullmatch(r"\d{14}", rid)
                or not close < rid[:8] <= asof.replace("-", "")):
            return record
        path = root / "business" / "interim" / corp / (rid+".json.gz")
        saved = annual.read_cache(path, [rid, corp, period, 1])
        if not saved or saved[0] != rid or saved[2] != annual.XML:
            return record
        pages[period] = saved[1]
    if len(set(links.values())) != 4:
        return record
    try:
        result = reconcile(row, q, pages)
    except (ValueError, KeyError, IndexError, TypeError):
        return record
    checked = dict(record, **result, cached_review=True, links={p: links[p] for p in required})
    del checked["hold"]
    return checked


def run(root, key, today, limit, *, paused=None):
    market = business.read(root / "market.json")
    if not market.get("rows") or not market.get("asof") or limit <= 0:
        print("분기 실적 자료가 없습니다. 11번에서 먼저 수집하세요.")
        return 0
    cutoff = min(today, date.fromisoformat(market["asof"]))
    path = root / "business" / "continuity.json"
    store = business.read(path)
    if not isinstance(store, dict):
        raise ValueError("분기 저장 기록 확인")
    active = changes.snapshot(root)[2]
    queue = []
    for q in market["rows"]:
        code = q["code"]
        row = active.get(code)
        if not row or not eligible(row, q, market):
            continue
        token = identity(row, q)
        prev = store.get(code, {})
        retry = prev.get("error") and prev.get("retry_version") != 2
        same = prev.get("id") == token and not retry
        if same and prev.get("asof") == str(cutoff) and (
                not prev.get("error") or prev.get("attempt") == str(today)):
            continue
        queue.append(((not retry, prev.get("attempt", "")), code, token, q))
    if not queue:
        print("대기 중인 분기 대조가 없습니다. 이미 처리한 원문은 다시 받지 않습니다.")
        return 0
    selected = sorted(queue)[:limit]
    print(f"품목 분기 대조 · {len(selected)}곳 · 연간 조회와 별도", flush=True)
    clock = time.monotonic()

    def worker(task):
        _, code, token, q = task
        row = active[code]
        result = dict(id=token, attempt=str(today), asof=str(cutoff), retry_version=2)
        stage = "공시 목록"
        try:
            links = receipts(code, row["corp"], q, key, cutoff)
            result["links"] = links
            pages = {}
            for period, rid in links.items():
                stage = period + " 원문"
                pages[period] = read_page(root, key, rid, row["corp"], period)
            stage = "품목 검산"
            result.update(reconcile(row, q, pages))
        except Hold as exc:
            result["hold"] = str(exc)
        except Exception as exc:
            # Only locally defined error labels can reach the report.
            reason = type(exc).__name__
            if isinstance(exc, business.sources.NetworkFailure):
                reason = exc.category
            if isinstance(exc, RuntimeError) and str(exc) == "HTTP 429":
                reason = "HTTP 429"
            if isinstance(exc, business.Missing) and re.fullmatch(
                r"응답 (?:\d{3}|형식 확인)|HTTP \d{3}|분기보고서 (?:서식|유형) 확인|반기보고서 (?:서식|유형) 확인"
                r"|법인코드 불일치|원본 (?:하위 목차 미확인|인코딩 확인|형식 확인|파일 크기 확인)"
                r"|접수번호 원본 파일 미확인|사업의 내용 원본 구분 불가|압축파일 확인|정기공시 목록 확인"
                r"|DNS 오류|네트워크 오류|시간 초과|연결 끊김|TLS 오류|통신 오류|응답 확인 필요", str(exc)
            ):
                reason = str(exc)
            result["error"] = stage + " · " + reason
        return code, result

    errors = done = verified = held = 0
    stopped = False
    # At most three issuers in flight. Only the main thread writes the
    # checkpoint, and each issuer still processes its filings in order.
    with ThreadPoolExecutor(max_workers=3) as pool:
        for start in range(0, len(selected), 3):
            tasks = [pool.submit(worker, t) for t in selected[start:start+3]]
            outages = 0
            for job in as_completed(tasks):
                code, result = job.result()
                message = result.get("error", "")
                blocked = bool(re.search(r"(?:응답 01[012]|응답 020|HTTP 429)$", message))
                stopped |= blocked
                outages += int(annual.is_transport(message))
                if paused is not None and blocked:
                    # A quota failure isn't a completed check. Preserve the prior row.
                    paused.set()
                    errors += 1
                    print("분기 대조 중단 ·", message, flush=True)
                    continue
                store[code] = result
                put(path, store)
                done += 1
                errors += int("error" in result)
                held += int("hold" in result)
                verified += int("items" in result)
                label = result.get("hold") or result.get("error") or f'{len(result["items"])}품목 검증'
                print(f"분기 {done}/{len(selected)} · {active[code]['name']} · {label}", flush=True)
            if stopped or (errors >= 3 if paused is None else outages == 3):
                if paused is not None:
                    paused.set()
                print("분기 원문 추가 요청 중단 · 연간 비교 결과 유지")
                break
    print(f"분기 {time.monotonic()-clock:.1f}초 · 검증 {verified}곳 · 보류 {held}곳 · 오류 {errors}곳"
          f" · 미시도 {len(queue)-done}곳", flush=True)
    return 2 if errors else 0


def resume(root, limit):
    key = os.getenv("DART_API_KEY", "").strip()
    if not key:
        print("2번에서 DART 키를 등록하세요.")
        return 1
    today = datetime.now(business.sources.KST).date()
    return run(root, key, today, min(15, limit)) or 0
