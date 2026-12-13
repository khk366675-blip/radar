"""Compare like-for-like DART annual product tables, independent of screening signals."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from threading import Event
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from urllib.parse import urlencode

from . import amounts, annual, business as b, sales_reference
from .contracts import clean, decode
from .customs import put

SCHEMA = 1
RETRY_VERSION = 2
SALES_VERSION = 3
THRESHOLD = 3
LABEL = re.compile(
    r"(?:주요)?(?:품목명?|제품(?:군|명|및서비스)?|상품명?|서비스명?|생산품목|제품구분|제품종류|제품및상품)"
)
SKIP = re.compile(
    r"(?:기타.*|그외.*|합계.*|총계.*|소계.*|매출합계|매출액|총매출액|매출총계|기타매출|제품|상품|제품및상품|상품및제품|용역|서비스|내수|수출|국내|해외|구분|품목|제\d+기|연결조정.*|내부거래.*|부문간.*|조정|공통|계)"
)
RATIO = re.compile(r"(?:매출액?|구성)?(?:비중|비율|구성비|점유율)(?:퍼센트)?$")
YEAR = re.compile(r"20\d{2}(?=년|[.]\d{1,2}|\s|$)")
HEADING = re.compile(
    r"""<p\b[^>]*class=['"]section-[12]['"][^>]*>(.*?)</p>""", re.I | re.S
)


class Skip(Exception):
    """A valid disclosure with insufficient comparable evidence."""


def norm(value):
    return re.sub(r"[^가-힣a-z0-9]", "", unicodedata.normalize("NFKC", value).lower())


def grid(table):
    """Keep row and column positions even with multi-level headings."""
    spans = {}
    out = []
    for i, tr in enumerate(re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S)):
        if i >= 1000:
            return []
        row = spans.pop(i, {})
        col = 0
        for attrs, body in re.findall(
            r"<t[dh]\b([^>]*)>(.*?)</t[dh]>", tr, re.I | re.S
        ):
            while col in row:
                col += 1
            dims = dict(
                re.findall(r"""(rowspan|colspan)\s*=\s*['"]?(\d+)""", attrs.lower())
            )
            h, w = int(dims.get("rowspan", 1)), int(dims.get("colspan", 1))
            if not (0 < h <= 150 and 0 < w <= 60 and col + w <= 60):
                return []
            val = clean(body)
            for j in range(col, col + w):
                if j in row:
                    return []
                row[j] = val
                for k in range(i + 1, i + h):
                    spans.setdefault(k, {})[j] = val
            col += w
        if row:
            out.append([row.get(j, "") for j in range(max(row) + 1)])
    return out


def pct(cell, explicit):
    value = re.sub(r"\s+", "", cell)
    m = re.fullmatch(r"[\d,]+(?:\.\d+)?\((\d+(?:\.\d+)?)%\)", value) or re.fullmatch(
        r"(\d+(?:\.\d+)?)%", value
    )
    if not m and explicit:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)", value)
    if not m:
        return None
    v = float(m[1])
    return v if 0 <= v <= 100 else None


def columns(rows, year):
    top = rows[0]
    head = list(map(norm, top))
    second = (
        len(rows) > 1
        and len(rows[1]) == len(top)
        and (
            (any(RATIO.fullmatch(norm(c)) for c in rows[1])
             and any("매출" in norm(c) for c in top + rows[1]))
            or (any(YEAR.search(c) for c in top) and "매출액" in map(norm, rows[1]))
            or (any(YEAR.search(c) for c in rows[1]) and "매출액" in head
                and not any(YEAR.search(c) for c in top))
        )
    )
    lower = list(map(norm, rows[1])) if second else head
    labels = [j for j, h in enumerate(head) if LABEL.fullmatch(h)]
    # A split classification column can be e.g. platform and revenue type.
    if not labels and "구분" in head and second:
        labels = [j for j, h in enumerate(head) if h == "구분"]
    elif labels:
        # Keep each level under a single merged product heading.
        labels = [i for i in labels if head[i] == head[labels[0]]]
    if not labels:
        return None
    years = [YEAR.search(v) for v in top]
    if second and not any(years) and any(YEAR.search(v) for v in rows[1]):
        years = [YEAR.search(v) for v in rows[1]]
        lower = head
    shares = []
    combined = []
    for j, h in enumerate(lower):
        if j in labels:
            continue
        if any(years) and (not years[j] or years[j][0] != year):
            continue
        if not second and years[j]:
            h = re.sub(r"20\d{2}(?:년도?)?|제\d+기", "", h)
        if RATIO.fullmatch(h) and (
            any("매출" in k for k in lower + head) or h.startswith("매출")
        ):
            shares.append((j, True))
        elif not second and (
            (years[j] and not h) or "매출액비율" in h or "매출액비중" in h or h == "매출액"
        ):
            combined.append((j, False))
    shares = shares or combined
    return labels, shares[0] if len(shares) == 1 else None, 2 if second else 1


def product_table(rows, year, caption="", note="", evidence=None, comparative=True, month=12):
    if len(rows) < 2:
        return
    # A unit caption can be inside the same table. A fiscal term can
    # also occupy a separate row between the years and metric names.
    if len(rows) > 2 and "단위" in " ".join(rows[0]) and not any(
        LABEL.fullmatch(norm(v)) or norm(v) == "구분" for v in rows[0]
    ):
        caption += " " + " ".join(dict.fromkeys(rows[0]))
        rows = rows[1:]
    original = rows
    if (
        len(rows) > 3
        and len(rows[1]) == len(rows[0])
        and any(YEAR.search(v) for v in rows[0])
    ):
        if any(re.fullmatch("제[0-9]+기", norm(v)) for v in rows[1]) and any(
            RATIO.fullmatch(norm(v)) for v in rows[2]
        ):
            rows = [rows[0], *rows[2:]]
    spec = columns(rows, year)
    if not spec:
        return
    labels, share, start = spec
    depth = start + len(original) - len(rows)
    if evidence is not None:
        sales, items = amounts.evidence(
            original, labels, depth, year, caption, note, norm, comparative, month
        )
        evidence["sales"] = sales
    if any("주요사업내용" in norm(v) for v in rows[0]) and all(
        norm(rows[0][j]) == "구분" for j in labels
    ):
        return  # Company or segment classifications cannot establish a new product.
    prior_share = None
    if share and any(YEAR.search(v) for row in rows[:start] for v in row):
        prev = columns(rows, str(int(year) - 1))
        if prev:
            prior_share = prev[1]
    entries = {}
    values = []
    valid = bool(share)
    for index, row in enumerate(rows[start:]):
        if len(row) != len(rows[0]):
            valid = False
            continue
        label = " · ".join(dict.fromkeys(row[j] for j in labels))
        key = norm(label)
        if any(
            norm(v).endswith(("소계", "합계", "총계")) or norm(v) in {"계", "총매출액"}
            for v in row
        ):
            continue
        fraction = None
        if share:
            j, explicit = share
            fraction = pct(row[j], explicit)
            if fraction is None:
                # Exclude only paired dashes already reconciled by the money
                # validator. A missing percentage alone still invalidates shares.
                col = sales.get("current", {}) if evidence is not None else {}
                if (evidence is None or depth + 1 + index not in col.get("omitted", [])
                        or sales["reason"] or j != col["column"]):
                    valid = False
            else:
                values.append(fraction)
        if (
            not (2 <= len(key) <= 65)
            or not re.search("[가-힣a-z]", key)
            or SKIP.fullmatch(key)
            or any(norm(row[j]) in {"기타", "합계", "소계", "총계"} for j in labels)
        ):
            continue
        if key in entries:
            valid = False
        entries[key] = {
            "label": label,
            "value": fraction,
            "restated": pct(row[prior_share[0]], prior_share[1])
            if prior_share
            else None,
        }
    if evidence is not None:
        for k, entry in entries.items():
            entry["sales"] = items.get(k, {})
    if not entries:
        return
    if not valid or not 99.5 <= sum(values) <= 100.5:
        for entry in entries.values():
            entry["value"] = None
    return (tuple(norm(rows[0][j]) for j in labels), entries)


def bind_terms(page, rows, caption, year):
    """Bind numbered periods by matching complete revenue columns in this filing."""
    if (len(rows) < 5 or any(len(row) != len(rows[0]) for row in rows)
            or not amounts.annual_period(" ".join(rows[0] + rows[1]), caption, year, 12)):
        return
    if amounts.YEAR.search(" ".join(rows[0])) or re.search(
            r"예상|계획|목표|전망|추정|누적|분기|반기|USD|달러", caption, re.I):
        return
    terms = {}
    for j, name in enumerate(rows[0]):
        term = re.fullmatch(r"제(\d{1,3})기", amounts.compact(name))
        if not term:
            continue
        t = int(term[1])
        if norm(rows[1][j]) == "매출액":
            if t in terms:
                return
            terms[t] = j
    if len(terms) < 2 or max(terms)-min(terms)+1 != len(terms):
        return
    units = re.findall(r"단위[:：](백만원|천원|억원|원)(?=[)\],]|$)", amounts.compact(caption))
    if len(units) != 1 or not any(norm(v) in amounts.TOTAL for v in rows[-1]):
        return
    unit = units[0]

    def signature(table, col):
        cells = [amounts.parse(row[col], unit) for row in table[2:]]
        if not all(cells):
            return
        values = tuple(x["won"] for x in cells)
        if (min(values) > 0 and sum(values[:-1]) == values[-1]
                and len(set(values[:-1])) >= 2):
            return values

    target = {t: signature(rows, j) for t, j in terms.items()}
    if None in target.values() or len(set(target.values())) != len(target):
        return
    matches = []
    for n, m in enumerate(re.finditer(r"<table\b[^>]*>.*?</table>", page, re.I | re.S), 1):
        if "매출액" not in norm(clean(m[0][:5000])):
            continue
        ref = grid(m[0])
        if (len(ref) != len(rows) or any(len(row) != len(ref[0]) for row in ref)
                or not any(norm(v) in amounts.TOTAL for v in ref[-1])):
            continue
        # Only take a directly preceding unit legend, never an earlier table's unit.
        context = amounts.compact(clean(page[max(0, m.start()-500):m.start()]))
        if re.search("분기|반기|개월|누적|예상|계획|목표|전망|추정", context[-48:]):
            continue
        if not re.search(rf"단위[:：]{unit}[)\]]$", context):
            continue
        found = {}
        for j, h in enumerate(ref[0]):
            date = re.fullmatch(r"(20\d\d)년(?:\((전전기|전기|당기)\))?", amounts.compact(h))
            if date and norm(ref[1][j]) == "매출액":
                y = int(date[1])
                if date[2] and {int(year): "당기", int(year)-1: "전기",
                                int(year)-2: "전전기"}.get(y) != date[2]:
                    found = {}
                    break
                if y in found:
                    found = {}
                    break
                found[y] = (signature(ref, j), j+1)
        high = max(terms)
        if all(found.get(int(year)+t-high, (None,))[0] == values
               for t, values in target.items()):
            matches.append((n, found))
    if len(matches) != 1:
        return
    number, found = matches[0]
    converted, proof = list(rows[0]), []
    for j, name in enumerate(rows[0]):
        term = re.fullmatch(r"제(\d{1,3})기", amounts.compact(name))
        if term and int(term[1]) in terms:
            y = int(year)+int(term[1])-max(terms)
            converted[j] = f"{y}년({name})"
            if j == terms[int(term[1])]:
                proof.append(dict(term=name, year=y, column=found[y][1]))
    return [converted, *rows[1:]], dict(table=number, columns=proof, details=len(rows)-3)


def product_grids(page):
    markers = list(HEADING.finditer(page))
    for i, m in enumerate(markers):
        title = re.sub(r"\s+", "", clean(m[1]))
        if not re.match(
            r"2[.](?:\([^()]{1,30}\)|\[[^\]]{1,30}\])?주요(?:제품|상품|서비스)", title
        ):
            continue
        part = page[
            m.end() : markers[i + 1].start() if i + 1 < len(markers) else len(page)
        ]
        end = 0
        context = ""
        matches = list(re.finditer(r"<table\b[^>]*>.*?</table>", part, re.I | re.S))
        unit = ""
        for n, match in enumerate(matches, 1):
            gap = clean(part[end : match.start()])
            context = (context + " " + gap).strip()[-90:]
            caption = (unit + " " + gap).strip()[-250:]
            unit = ""
            end = match.end()
            if re.search(r"(?:가격|단가)(?:의)?변동(?:추이|현황)", norm(context[-38:])):
                continue
            rows = grid(match[0])
            if rows and len(rows) <= 2 and "단위" in clean(match[0]) and not any(
                LABEL.fullmatch(norm(cell)) for cell in rows[0]
            ):
                unit = (gap + " " + clean(match[0]))[-250:]
                continue
            if not rows or re.search(
                "가격|단가|생산능력|점유율|시장규모|원재료|매입", norm("".join(rows[0]))
            ):
                continue
            stop = matches[n].start() if n < len(matches) else len(part)
            tail = clean(part[end:stop])[:200]
            note = re.split(r"\s+(?:[가-힣][.]|\(?\d+\)|\d+[.])\s+", tail)[0] if re.match(
                r"^(?:※|\(\s*\*+\s*\)|주\s*\d*\)|\(?단\s*위|연결|별도|개별|\*|기준)", tail
            ) else ""
            yield rows, caption, note, n, context


def tables(page, year, comparative=True, month=12):
    for rows, caption, note, n, context in product_grids(page):
        meta = dict(number=n, context=context)
        if month == 12 and any(re.fullmatch(r"제\d+기", norm(v)) for v in rows[0]):
            binding = bind_terms(page, rows, caption, year)
            if binding:
                rows, meta["term_reference"] = binding
        parsed = product_table(rows, year, caption, note, meta, comparative, month)
        if parsed:
            yield (*parsed, meta)


def compare(before, after, year, month=12):
    old = list(tables(before, str(int(year) - 1), comparative=False, month=month))
    new = list(tables(after, str(year), month=month))
    if not old or not new:
        raise Skip("품목 표 미확인")
    pairs = []
    for hdr, left, src in old:
        for hdr2, right, dest in new:
            if hdr != hdr2:
                continue
            if any(("종속회사" in t["context"]) for t in (src, dest)):
                continue
            common = left.keys() & right.keys()
            if not common or len(common) * 2 < max(len(left), len(right)):
                continue
            measured = any(
                left[k]["value"] is not None and right[k]["value"] is not None
                for k in common
            )
            pairs.append(((measured, len(common)), left, right, src, dest))
    if not pairs:
        raise Skip("품목 분류 변경·공통 항목 부족")
    pairs.sort(key=lambda x: x[0], reverse=True)
    score, left, right, src, dest = pairs[0]
    if len(pairs) > 1 and pairs[1][0] == score and pairs[1][1:3] != (left, right):
        raise Skip("비교할 표 구분 불가")
    prev_text = norm(clean(before))
    changes = []
    for k, cur in right.items():
        if k in left:
            a, c = left[k]["value"], cur["value"]
            if (
                a is not None
                and cur["restated"] is not None
                and abs(a - cur["restated"]) > 0.11
            ):
                raise Skip("전년 비교 수치 불일치")
            if a is not None and c is not None and abs(round(c - a, 5)) >= THRESHOLD:
                changes.append(
                    dict(
                        kind="비중 상승" if c > a else "비중 하락",
                        label=cur["label"],
                        before=a,
                        after=c,
                        delta=round(c - a, 4),
                    )
                )
        elif (
            len(k) >= 3
            and not re.search(r"㈜|\(주\)|주식회사", cur["label"])
            and not cur["restated"]
            and k not in prev_text
            and not any(
                v in k or SequenceMatcher(None, v, k).ratio() >= 0.82 for v in left
            )
        ):
            changes.append(
                dict(kind="추가 표기", label=cur["label"], after=cur["value"])
            )
    sales = amounts.compare(left, right, src, dest, norm)
    if month == 12:
        bound = sales_reference.verify(before, after, year, left, right, src, dest)
        if bound:
            src, dest, sales = bound
    return dict(
        changes=changes,
        sales=sales,
        sales_version=SALES_VERSION,
        source=src,
        target=dest,
        measured=score[0],
        prior=[v["label"] for v in left.values()],
        current=[v["label"] for v in right.values()],
    )


def attachment_body(history, code, corp, period, latest):
    """A correction to an attachment must not overwrite the annual body."""
    if not isinstance(history, dict) or not isinstance(history.get("list"), list):
        return
    if (history.get("status") != "000" or str(history.get("total_page", 1)) != "1"
            or str(history.get("total_count", len(history["list"]))) != str(len(history["list"]))):
        return
    forms = {}
    suffix = f"사업보고서({period})"
    for item in history.get("list", []):
        if not isinstance(item, dict):
            return
        if item.get("corp_code") != corp:
            continue
        name = re.sub(r"\s+", "", item.get("report_nm", ""))
        if not name.endswith(suffix):
            continue
        rid = item.get("rcept_no", "")
        if (not re.fullmatch(r"\d{14}", rid) or rid in forms or rid > latest
                or (item.get("stock_code") or "").strip() not in {"", code}
                or "철" in (item.get("rm") or "")):
            return
        forms[rid] = name[:-len(suffix)]
    if forms.get(latest) not in {"[첨부정정]", "[첨부추가]"}:
        return
    bodies = []
    for rid, prefix in sorted(forms.items()):
        if prefix in {"[첨부정정]", "[첨부추가]"}:
            continue
        if prefix not in {"", "[기재정정]"} or (bodies and not prefix):
            return
        bodies.append(rid)
    if bodies and not forms[bodies[0]]:
        return bodies[-1]


def pair(code, corp, key, today, failed_rids=(), *, periodic=None):
    params = dict(
        crtfc_key=key,
        corp_code=corp,
        bgn_de=(today - timedelta(days=1100)).strftime("%Y%m%d"),
        end_de=today.strftime("%Y%m%d"),
        pblntf_ty="A",
        pblntf_detail_ty="A001",
        last_reprt_at="Y",
        page_count=100,
    )
    payload = periodic if periodic is not None else json.loads(
        b.sources.fetch(b.API + "list.json?" + urlencode(params))
    )
    if (
        payload.get("status") not in {"000", "013"}
        or int(payload.get("total_page") or 0) > 1
    ):
        raise b.Missing("사업보고서 목록 재확인")
    by_period = {}
    attachments = set()
    for x in payload.get("list") or []:
        if x.get("corp_code") != corp or (x.get("stock_code") or "").strip() not in {
            "",
            code,
        }:
            continue
        match = re.fullmatch(
            r"(?:\[[^\]]+\])*사업보고서\((20\d{2})[.](0[1-9]|1[0-2])\)",
            re.sub(r"\s+", "", x.get("report_nm", "")),
        )
        rid = x.get("rcept_no", "")
        if (
            match
            and re.fullmatch(r"\d{14}", rid)
            and rid[:8] <= today.strftime("%Y%m%d")
        ):
            if (rid in failed_rids or
                    re.match(r"^\[첨부(?:정정|추가)\]", amounts.compact(x["report_nm"]))):
                attachments.add(rid)
            period = match[1] + "." + match[2]
            by_period[period] = max(rid, by_period.get(period, ""))
    if not by_period:
        raise Skip("사업보고서 없음")
    this = max(by_period)
    last = str(int(this[:4]) - 1) + this[4:]
    if last not in by_period or by_period[last] == by_period[this]:
        raise Skip("전년 동월 사업보고서 없음")
    result = dict(period=this, prev_period=last, rid=by_period[this], prev_rid=by_period[last])
    if {by_period[this], by_period[last]} & attachments:
        params["last_reprt_at"] = "N"
        try:
            history = json.loads(b.sources.fetch(b.API + "list.json?" + urlencode(params)))
        except (RuntimeError, ValueError, OSError):
            # Still allow the exact receipt's viewer to resolve its parent.
            return result
        b.check_status(history)
        for prefix, period in (("", this), ("prev_", last)):
            rid = by_period[period]
            if rid in attachments:
                body = attachment_body(history, code, corp, period, rid)
                if not body:
                    # No historical substitution. The viewer may still provide
                    # an explicit parent link for this exact final receipt.
                    continue
                result[prefix+"annual_rid"] = body
    return result


def request_stage(stage, fn, *args):
    """Only report safe transport categories. Exception strings may include keys."""
    for attempt in range(2):
        try:
            return fn(*args)
        except b.sources.NetworkFailure as exc:
            # sources.fetch has already tried twice. Switch route instead
            # of waiting through two more requests to the same endpoint.
            raise b.Missing(stage + " · " + exc.category) from None
        except RuntimeError as exc:
            message = str(exc)
            if not re.fullmatch(r"HTTP [0-9]{3}|연결 실패 또는 시간 초과", message):
                message = "연결 오류"
            if attempt == 0 and message in {
                "HTTP 500",
                "HTTP 502",
                "HTTP 503",
                "HTTP 504",
                "연결 실패 또는 시간 초과",
            }:
                time.sleep(2)
                continue
            raise b.Missing(stage + " · " + message) from None
        except b.Missing as exc:
            raise b.Missing(stage + " · " + str(exc)) from None
        except (ValueError, OSError):
            raise b.Missing(stage + " · 응답 확인 필요") from None


def load_report(rid, corp, period):
    body_id, url = request_stage(period + " 목차", b.report_source, rid, corp)
    page = decode(request_stage(period + " 본문", b.sources.fetch, url))
    if not HEADING.search(page):
        raise b.Missing(period + " 본문 수신 재확인")
    return body_id, page


def eligible(root):
    catalog = b.read(root / "listed.json")
    index = b.read(root / "business" / "index.json")
    ids = b.read(root / "finance" / "codes.json").get("mapping", {})
    ready = {}
    for stock in catalog.get("items", []):
        code = stock["code"]
        doc = index.get(code, {})
        corp = ids.get(code) or doc.get("corp") or ""
        if doc.get("name") != stock["name"] or (
            doc.get("corp") and doc["corp"] != corp
        ):
            continue
        if not re.fullmatch("[0-9]{8}", corp) or not re.fullmatch(
            "[0-9]{14}", doc.get("rid", "")
        ):
            continue
        ready[code] = dict(
            name=stock["name"], corp=corp, anchor=doc["rid"], schema=SCHEMA
        )
    return ready


def snapshot(root):
    ready = eligible(root)
    stored = b.read(root / "business" / "changes.json")
    active = {
        code: stored[code]
        for code, identity in ready.items()
        if code in stored and all(stored[code].get(k) == v for k, v in identity.items())
    }
    return ready, stored, active


def needs_sales_review(row):
    """Leave unaffected previous comparisons eligible for receipt reuse."""
    version = row.get("sales_version")
    if version not in (1, 2):
        return version != SALES_VERSION
    for side in ("source", "target"):
        info = row.get(side, {}).get("sales", {})
        headers = info.get("headers", [])
        if (info.get("reason") == "연간 기간 미확인"
                and re.search(r"['’]\d\d[./-]", info.get("caption", ""))):
            return True
        if info.get("reason") == "결산연도·매출액 열 미확인" and (
            any(re.fullmatch(r"제\d+기매출액", norm(h)) for h in headers)
            or ("매출유형" in map(norm, headers)
                and any(norm(h).endswith("금액") for h in headers))
        ):
            return True
    if version == 2:
        return False
    a = row.get("source", {}).get("sales", {})
    b = row.get("target", {}).get("sales", {})
    if amounts.basis_changed(a, b):
        return True
    for t in (a, b):
        if t.get("reason") in {"연간 기간 미확인", "결합 셀 합계 비율 미확인"}:
            return True
        if t.get("reason") == "결산연도·매출액 열 미확인" and (
            "당기" in t.get("caption", "")
            or (t.get("year") and t["year"] in t.get("caption", "")
                and any(norm(h).startswith(("매출유형", "매출비율", "매출비중"))
                        for h in t.get("headers", [])))
        ):
            return True
    return False


def review_cached(root, rows):
    """Read-only projection of the same two verified receipts. No listing refresh."""
    revised = {}
    for code, row in rows.items():
        if row.get("error") or row.get("skip") or not row.get("annual_routes"):
            continue
        upgrade = needs_sales_review(row)
        if not upgrade and not (sales_reference.candidate(row.get("source", {}))
                                and sales_reference.candidate(row.get("target", {}))):
            continue
        try:
            corp = row["corp"]
            pages = []
            for prefix in ("", "prev_"):
                rid = row.get(prefix+"annual_rid") or row[prefix+"rid"]
                if not re.fullmatch(r"\d{14}", rid) or not re.fullmatch(r"\d{8}", corp):
                    break
                path = root / "business" / "annual" / corp / (rid + ".json.gz")
                data = annual.read_cache(path, [rid, corp, row[prefix+"period"], 1])
                if not data or data[0] != row[prefix+"body_rid"]:
                    break
                if not upgrade and not prefix and not sales_reference.locate(data[1], row["period"][:4]):
                    break
                pages.insert(0, data[1])
            if len(pages) != 2:
                continue
            year, month = map(int, row["period"].split("."))
            if row["prev_period"] != f"{year-1}.{month:02}":
                continue
            result = compare(*pages, year, month)
            if not upgrade and not result["target"]["sales"].get("reference"):
                continue
            # A parser upgrade must not silently replace the selected table
            # or remove a previously published change.
            if (all(row[k]["number"] == result[k]["number"] for k in ("source", "target"))
                    and all(hit in result["changes"] for hit in row["changes"])):
                revised[code] = dict(row, **result, cached_review=True)
        except (Skip, KeyError, ValueError, TypeError, IndexError, OSError):
            continue
    return revised


def mix_targets(targets, active):
    """Interleave the selected groups without changing the allocation."""
    reviews, retries, regular = [], [], []
    for code in targets:
        row = active.get(code, {})
        if row.get("error"):
            retries.append(code)
        elif row and needs_sales_review(row) and not row.get("skip"):
            reviews.append(code)
        else:
            regular.append(code)
    # Spread old network failures across independent five-issuer checkpoints.
    queued = []
    for group, rank in ((regular, 0), (reviews, 1), (retries, 2)):
        queued.extend((i / len(group), rank, code) for i, code in enumerate(group))
    return [code for _, _, code in sorted(queued)]


def compare_company(root, code, identity, old, key, today, prefer_archive, xml_paused,
                    periodic=None):
    """Compare one issuer. The caller owns scheduling and durable writes."""
    trace = {}
    meta = dict(identity, attempt=str(today), retry_version=RETRY_VERSION,
                annual_routes=trace)
    try:
        retry_ids = ()
        if "응답 014" in old.get("error", ""):
            failed = old.get("failed", {})
            retry_ids = ((failed.get("prev_rid"), failed.get("rid")),)
        if periodic is None:
            filings = request_stage("목록", pair, code, meta["corp"], key, today, *retry_ids)
        else:
            filings = pair(code, meta["corp"], key, today, *retry_ids, periodic=periodic)
        meta.update(filings)
        if (
            old.get("checked")
            and old.get("retry_version") == RETRY_VERSION
            and (old.get("skip") or not needs_sales_review(old))
            and all(old.get(k) == v for k, v in filings.items())
            and all(old.get(k) == filings.get(k) for k in ("annual_rid", "prev_annual_rid"))
        ):
            return dict(
                old, attempt=str(today), checked=str(today), error="", failed={}
            )
        # When the viewer was unreachable, try the official archive
        # first. Only follow confirmed annual bodies in the same history.
        prior_error = old.get("error", "")
        prefer = prefer_archive.is_set() or (
            annual.is_transport(prior_error) and "목록" not in prior_error
        )
        meta["prev_body_rid"], before = annual.acquire(
            root, key, meta.get("prev_annual_rid", meta["prev_rid"]), meta["corp"], meta["prev_period"],
            load_report, prefer, trace, xml_paused,
        )
        first = trace[meta["prev_period"]]
        if not prefer and first == annual.XML:
            prefer_archive.set()
        prefer = first.startswith(annual.XML) or prefer_archive.is_set()
        meta["body_rid"], after = annual.acquire(
            root, key, meta.get("annual_rid", meta["rid"]), meta["corp"], meta["period"],
            load_report, prefer, trace, xml_paused,
        )
        if not prefer and trace[meta["period"]] == annual.XML:
            prefer_archive.set()
        return dict(
            meta, checked=str(today),
            **compare(before, after, meta["period"][:4], int(meta["period"][5:]))
        )
    except Skip as exc:
        if old.get("changes") is not None and meta.get("rid") and all(
            meta.get(k) == old.get(k) for k in ("rid", "prev_rid")
        ):
            return dict(old, attempt=str(today), retry_version=RETRY_VERSION,
                        sales_version=SALES_VERSION, sales=[], sales_note=str(exc),
                        annual_routes=trace, error="")
        return dict(meta, checked=str(today), skip=str(exc))
    except b.Missing as exc:
        reason = str(exc)
    except Exception as exc:
        reason = "조회 오류 · " + type(exc).__name__
    # Preserve last good data and store failed receipt IDs separately.
    failed = {
        k: meta[k]
        for k in (
            "rid",
            "prev_rid",
            "period",
            "prev_period",
            "body_rid",
            "prev_body_rid", "annual_rid", "prev_annual_rid",
        )
        if k in meta
    }
    return dict(
        old or identity,
        attempt=str(today),
        error=reason,
        retry_version=RETRY_VERSION,
        failed=failed,
        failed_routes=trace,
        history_checked=True, history_version=2,
    )


def run(root, limit, today=None):
    today = today or datetime.now(b.sources.KST).date()
    key = os.getenv("DART_API_KEY", "").strip()
    ready, stored, active = snapshot(root)
    if not ready or not key:
        print("15번은 14번에 저장된 기업과 2번에 등록한 DART 키가 필요합니다.")
        return 1

    reviewed = review_cached(root, active)
    if reviewed:
        stored.update(reviewed)
        put(root / "business" / "changes.json", stored)
        active.update(reviewed)
        print(f"기존 원문 {len(reviewed)}곳 재검산 · 신규 조회 한도와 별도")

    def due(code):
        entry = active.get(code, {})
        return entry.get("attempt", "") <= str(
            today - timedelta(days=1 if entry.get("error") else 30)
        )

    def order(code):
        return active.get(code, {}).get("attempt", ""), hashlib.sha256(
            code.encode()
        ).hexdigest()

    def unresolved_file(row):
        return "응답 014" in row.get("error", "") and row.get("history_version") != 2

    # Retry old failures promptly without starving unvisited issuers.
    retry = sorted(
        (
            code
            for code, row in active.items()
            if row.get("error")
            and (row.get("retry_version") != RETRY_VERSION or due(code) or unresolved_file(row))
        ),
        key=order,
    )
    retry.sort(key=lambda code: not unresolved_file(active[code]))
    # Give changed table parsing rules a bounded chance to revisit past skips.
    recheck = sorted(
        (
            code
            for code, row in active.items()
            if not row.get("error")
            and row.get("skip")
            in {
                "품목 표 미확인",
                "비교할 표 구분 불가",
                "품목 분류 변경·공통 항목 부족",
            }
            and row.get("retry_version") != RETRY_VERSION
        ),
        key=order,
    )
    # A successful v1 record stays visible until individually upgraded.
    pending = sorted(
        (code for code, row in active.items() if not row.get("error")
         and not row.get("skip") and needs_sales_review(row)),
        key=lambda code: (not active[code].get("sales_version"), order(code)),
    )
    budget = max(1, limit // 4)
    upgrades = pending[:max(1, budget // 2)] if limit > 1 or not retry else []
    failures = retry
    retry = failures[:budget - len(upgrades)] + upgrades
    retry += recheck[:budget - len(retry)]
    rest = sorted((code for code in ready if due(code)), key=order)
    targets = list(dict.fromkeys(retry + rest + pending + failures + recheck))[:limit]
    targets = mix_targets(targets, active)
    print(
        f"사업보고서 전년 비교 {len(targets)}곳 · 우선 재시도 {len(retry)}곳 · 수집된 기업 {len(ready)}곳 · 14번 기록은 유지됩니다.",
        flush=True,
    )

    prefer_archive = Event()
    if any(annual.XML in (row.get("annual_routes") or {}).values() for row in active.values()):
        prefer_archive.set()
    xml_paused = Event()

    def worker(code):
        time.sleep(0.35)
        return compare_company(root, code, ready[code], active.get(code, {}),
                               key, today, prefer_archive, xml_paused)

    errors = skipped = found = 0
    clock = time.monotonic()
    started = datetime.now(b.sources.KST).strftime("%Y-%m-%d %H:%M:%S")
    retried = upgraded = unseen = 0
    archive_count = cache_count = 0
    stopped = False
    with ThreadPoolExecutor(max_workers=5) as pool:
        for start in range(0, len(targets), 5):
            batch = targets[start:start + 5]
            jobs = {pool.submit(worker, c): c for c in batch}
            transport = 0
            for future in as_completed(jobs):
                row = future.result()
                code = jobs[future]
                old = active.get(code, {})
                unseen += not old
                retried += bool(old.get("error"))
                upgraded += bool(old and not old.get("error") and not old.get("skip")
                                 and needs_sales_review(old))
                if row.get("error"):
                    routes = row.get("failed_routes", {})
                elif row.get("annual_routes") is old.get("annual_routes"):
                    routes = {}
                else:
                    routes = row.get("annual_routes", {})
                archive_count += sum(v.startswith(annual.XML) and "저장본" not in v
                                     for v in routes.values())
                cache_count += sum("저장본" in v for v in routes.values())
                stored[code] = row
                errors += bool(row.get("error"))
                transport += annual.is_transport(row.get("error", ""))
                skipped += bool(row.get("skip")) and not bool(row.get("error"))
                found += bool(row.get("changes")) and not bool(row.get("error"))
            put(root / "business" / "changes.json", stored)
            i = start + len(batch)
            stopped = transport == 5 and i < len(targets)
            elapsed = time.monotonic() - clock
            eta = round(elapsed * (len(targets)-i) / i)
            stats = dict(started=started, planned=len(targets), attempted=i,
                         elapsed=round(elapsed, 1),
                         unseen=unseen, retried=retried, upgraded=upgraded,
                         compared=i-errors-skipped, errors=errors, skipped=skipped,
                         xml=archive_count, cached=cache_count, stopped=stopped,
                         reviewed=len(reviewed))
            try:
                put(root / "business" / "changes_last.json", stats)
            except OSError:
                print("실행 통계 저장 실패 · 비교 결과는 저장했습니다.")
            print(
                f"연간 비교 {i}/{len(targets)} · 변화 {found} · 보류 {skipped} · 오류 {errors} "
                f"· XML {archive_count}건 · 저장본 {cache_count}건 · {elapsed:.0f}초 경과"
                + (f" · 연간 예상 잔여 {eta}초" if i < len(targets) and not stopped else ""),
                flush=True,
            )
            if stopped:
                print(f"5곳 연속 연결 실패 · 나머지 {len(targets)-i}곳은 다음 실행에서 이어갑니다.")
                break
    if not stopped and not xml_paused.is_set():
        from . import continuity
        try:
            if continuity.run(root, key, today, min(15, limit)):
                return 2
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print("품목 분기 대조 보류 · 연간 결과 유지 ·", type(exc).__name__)
            return 2
    return 2 if errors else 0
