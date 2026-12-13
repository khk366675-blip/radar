"""Build a resumable index of DART product and sales disclosures for all listings."""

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

PARSER_VERSION = 3
PROSPECTUS = "투자설명서"


class Missing(ValueError):
    pass


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def check_status(response):
    if isinstance(response, dict) and response.get("status") in {"010", "011", "012", "020"}:
        raise Missing("응답 " + response["status"])


def filing_choices(code, corp, key, today, *, periodic=None):
    params = {
        "crtfc_key": key,
        "corp_code": corp,
        "bgn_de": (today - timedelta(days=550)).strftime("%Y%m%d"),
        "end_de": today.strftime("%Y%m%d"),
        "pblntf_ty": "A",
        "last_reprt_at": "Y",
        "page_count": 100,
    }
    response = periodic if periodic is not None else json.loads(
        sources.fetch(API + "list.json?" + urlencode(params))
    )
    check_status(response)
    if response.get("status") not in {"000", "013"}:
        raise Missing("정기공시 목록 오류")
    choices = {}
    for item in response.get("list") or []:
        if item.get("stock_code") != code or item.get("corp_code") != corp:
            continue
        if periodic is not None and item.get("rcept_no", "")[:8] < params["bgn_de"]:
            continue
        match = re.fullmatch(
            r"(?:\[[^\]]+\])*(사업보고서|반기보고서|분기보고서)\((20\d\d[.]\d\d)\)",
            re.sub(r"\s+", "", item.get("report_nm", "")),
        )
        if match and re.fullmatch("[0-9]{14}", item.get("rcept_no", "")):
            key_type = "annual" if match[1] == "사업보고서" else "interim"
            row = (match[2], item["rcept_no"], match[1])
            choices[key_type] = max(choices.get(key_type, ()), row)
    if not choices and response.get("list") and periodic is None:
        raise Missing("정기보고서 식별 불가")
    return [
        (choices[k][1], choices[k][2]) for k in ("annual", "interim") if k in choices
    ]


def prospectus_id(code, corp, key, today):
    """Search the issuer's recent filings only when periodic disclosures are absent."""
    params = {
        "crtfc_key": key,
        "corp_code": corp,
        "bgn_de": (today - timedelta(days=180)).strftime("%Y%m%d"),
        "end_de": today.strftime("%Y%m%d"),
        "sort": "date",
        "sort_mth": "desc",
        "page_count": 100,
    }
    response = json.loads(sources.fetch(API + "list.json?" + urlencode(params)))
    check_status(response)
    if response.get("status") not in {"000", "013"}:
        raise Missing("투자설명서 목록 오류")
    for item in response.get("list") or []:
        # Filings from before listing may have no exchange ticker.
        if item.get("corp_code") != corp or (
            item.get("stock_code") or ""
        ).strip() not in {"", code}:
            continue
        title = re.sub(r"\s+", "", item.get("report_nm", ""))
        if "철회신고서" in title:
            raise Missing("철회 공시 확인 필요")
        if re.fullmatch(r"(?:\[[^\]]+\])*투자설명서", title):
            rid = item.get("rcept_no", "")
            if re.fullmatch("[0-9]{14}", rid):
                return rid
            break
    raise Missing("정기보고서·투자설명서 미확인")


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


def business_url(page, rid, corp, kind="사업보고서"):
    if kind not in {
        "사업보고서",
        "분기보고서",
        "반기보고서",
        PROSPECTUS,
    } or not re.search(r"<title>[^<]*/[^/<]*" + kind + "/", page):
        raise Missing("공시 유형 확인")
    if kind == PROSPECTUS and not re.fullmatch(r"[0-9]{8}", corp):
        raise Missing("투자설명서 법인코드 필요")
    if corp and f"openCorpInfoNew('{corp}'" not in page:
        raise Missing("법인코드 불일치")
    issuer_section = kind != PROSPECTUS
    fields = ("rcpNo", "dcmNo", "eleId", "offset", "length", "dtd")
    for part in re.split(r"""(?=node\d+\[["']text["']\]\s*=)""", page):
        block = part[:2000]
        node = re.match(r"(node[0-9]+)\[", block)
        if not node:
            continue
        pairs = re.findall(
            node[1] + r"""\[['"](\w+)['"]\]\s*=\s*['"]([^"']+)['"]""", block
        )
        values = dict(pairs)
        title = re.sub(r"\s+", "", clean(values.get("text", "")))
        if kind == PROSPECTUS and re.match(r"제\d+부", title):
            issuer_section = (
                title == "제2부발행인에관한사항" and values.get("rcpNo") == rid
            )
        if not issuer_section or not re.fullmatch(r"(?:II|Ⅱ|2)[.]?사업의내용", title):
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


def linked_annual(page, rid):
    """Follow the DART family menu only for a selected attachment of this receipt."""

    def menu(name):
        m = re.search(
            r"""<select\b[^>]*\bid=["']""" + name + r"""["'][^>]*>(.*?)</select>""",
            page,
            re.S | re.I,
        )
        return re.findall(r"<option\b([^>]*)>", m[1], re.I) if m else []

    # Do not follow historical versions of a normal report or unrelated links.
    if not any(
        re.search(r"\bselected\b", opt, re.I)
        and re.search(rf"""\bvalue=["']rcpNo={rid}&(?:amp;)?dcmNo=\d+["']""", opt)
        for opt in menu("att")
    ):
        return None
    choices = []
    for opt in menu("family"):
        if re.search(r"\bselected\b", opt, re.I):
            return None
        match = re.search(r"""\bvalue=["']rcpNo=([0-9]{14})["']""", opt)
        if match and re.search(r"""\btitle=["'](?:\[정정\])?사업보고서["']""", opt):
            choices.append(match[1])
    return max(choices) if choices and max(choices) < rid else None


def report_source(rid, corp, kind="사업보고서"):
    main = decode(sources.fetch(DART + rid))
    try:
        return rid, business_url(main, rid, corp, kind)
    except Missing as exc:
        if (
            kind != "사업보고서"
            or str(exc) != "사업의 내용 목차 미확인"
            or not re.fullmatch("[0-9]{8}", corp)
        ):
            raise
        parent = linked_annual(main, rid)
        if not parent:
            raise
    page = decode(sources.fetch(DART + parent))
    return parent, business_url(page, parent, corp, kind)


def meaningful(lines):
    # Suppress rows made up exclusively of labels, including cached v0.6.0 rows.
    def is_header(line):
        value = re.sub(r"\s+", "", line)
        return bool(
            re.fullmatch(
                r"(?:[가-힣][.]|\([가-힣]\)|[0-9]+[.])?(?:유형|부문|계정|주요상품명|국가|비중\(%\)|외부매출액|영업수익|영업이익|\(감가상각비\)|매출총계|판매경로별매출비중|판매경로|제품구분|적용분야|\[당사제품적용분야\]|설명|브랜드|사업구분|주요사업내용(?:등)?|매출액|매출총이익|총매출액|내부매출액|비고|주요제품및서비스|대상회사|대상품목별|제품명|제품설명|회사명?|분류|주요내용\(제품명\)|특징|비율\(%\)|사업의내용\(요약\)|합병에관한사항|수익창출상품및제공형태|제공형태|내용|\[20\d\d년,?연결\]|[<>·])+",
                value,
            )
        )

    return [line for line in lines if not is_header(line)]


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
        title = re.sub(r"^([124][.])(?:\([^()]{1,30}\)|\[[^\]]{1,30}\])", r"\1", title)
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
        for line in meaningful(dict.fromkeys(lines)):
            if not re.search("[가-힣a-zA-Z]{2}", line.replace(" ", "")) or re.fullmatch(
                r"(?:제품명|품목명|주요제품|실적|매출구분|전년동기|주요제품및서비스|매출실적|매출액|제품의내용|수주상황|판매경로|매출현황|사업내용|금액|구분|사업부|제품군|사업내용|품목|품명|제품별|항목|주요품목|제품및서비스|용도|판매유형|매출유형|설명|매출액및비율|제\d+기|[·])+",
                line.replace(" ", ""),
            ):
                continue
            result[key].append(line)
            if len(result[key]) >= 14:
                break
    if not any(result.values()) and overview:
        result["overview"] = meaningful(overview)
    if not any(result.values()):
        raise Missing("제품·매출 본문 미확인")
    return result


def fetch_company(code, corp, key, financial, today, old, *, periodic=None, reader=None):
    options = []
    if periodic is not None:
        options = filing_choices(code, corp, key, today, periodic=periodic)
    elif key and corp:
        try:
            options = filing_choices(code, corp, key, today)
        except (Missing, RuntimeError, ValueError):
            if not financial.get("rid"):
                raise
    if not options and key and corp and not financial.get("rid"):
        if old.get("rid") and old.get("kind") != PROSPECTUS:
            raise Missing("정기보고서 미확인 · 이전 자료 유지")
        options.append((prospectus_id(code, corp, key, today), PROSPECTUS))
    via_history = not options
    recent = financial.get("rid", "")
    if re.fullmatch("[0-9]{14}", recent) and financial.get("q"):
        quarter = financial["q"][-1]
        kind = {"4": "사업보고서", "2": "반기보고서"}.get(quarter, "분기보고서")
        if not options and kind != "사업보고서":
            try:
                options.append(
                    (history(decode(sources.fetch(DART + recent))), "사업보고서")
                )
            except (Missing, RuntimeError):
                pass
        if not any(
            k == kind or (k != "사업보고서" and kind != "사업보고서")
            for _, k in options
        ):
            options.append((recent, kind))
    if not options:
        raise Missing("법인코드 또는 정기보고서 필요")
    for i, (rid, kind) in enumerate(options):
        try:
            if old.get("listed_rid", old.get("rid")) == rid:
                return dict(old, via_history=via_history, kind=kind)
            if old.get("rid") and rid < old["rid"] and via_history:
                raise Missing("과거 보고서로 변경 보류")
            if reader and kind == "사업보고서" and not via_history:
                body_id, page = reader(rid)
                url = DART + body_id
            else:
                body_id, url = report_source(rid, corp, kind)
                page = decode(sources.fetch(url))
            data = excerpts(page)
            return dict(
                data,
                rid=body_id,
                listed_rid=rid,
                kind=kind,
                via_history=via_history,
                url=url,
                checked=str(today),
                corp=corp,
            )
        except (Missing, RuntimeError) as exc:
            if (i + 1 == len(options) or "법인코드 불일치" in str(exc)
                    or re.search(r"응답 01[012]|응답 020|HTTP 429", str(exc))):
                raise
            if old.get("rid") and reader and kind == "사업보고서":
                # Keep the last good annual excerpt on a failed refresh.
                raise
    raise Missing("정기보고서 미확인")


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
    # Reserve at most a quarter of the batch for retries while unseen issuers remain.
    retry = [
        code
        for code, old in records.items()
        if old.get("error")
        and (old.get("parser") != PARSER_VERSION or old.get("attempt", "") < str(today))
    ]
    listed = {x["code"] for x in items}
    retry = sorted(
        listed.intersection(retry),
        key=lambda code: (records[code].get("attempt", ""), code),
    )[: max(1, limit // 4)]
    targets = (
        retry + [code for code in queue(items, records, today) if code not in retry]
    )[:limit]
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
        return dict(
            old,
            name=names[code],
            attempt=str(today),
            error=reason,
            parser=PARSER_VERSION,
        )

    print(
        f"사업 내용 조회 대상 {len(targets)}개사 · 이전 미확인 재시도 {len(retry)}개사 · 저장된 결과에서 이어서 실행",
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
                print(f"사업 내용 {i}/{len(targets)} · 미확인 {failed}", flush=True)
    return 2 if failed else 0
