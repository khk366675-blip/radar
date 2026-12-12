"""Compare like-for-like DART annual product tables, independent of screening signals."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from urllib.parse import urlencode

from . import business as b
from .contracts import clean, decode
from .customs import put

SCHEMA = 1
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
        and any(RATIO.fullmatch(norm(c)) for c in rows[1])
        and any("매출" in c for c in rows[1])
    )
    lower = list(map(norm, rows[1])) if second else head
    labels = [j for j, h in enumerate(head) if LABEL.fullmatch(h)]
    # A split classification column can be e.g. platform and revenue type.
    if not labels and "구분" in head and second:
        labels = [j for j, h in enumerate(head) if h == "구분"]
    elif labels:
        labels = labels[:1]
    if not labels:
        return None
    years = [YEAR.search(v) for v in top]
    shares = []
    combined = []
    for j, h in enumerate(lower):
        if j in labels:
            continue
        if any(years) and (not years[j] or years[j][0] != year):
            continue
        if RATIO.fullmatch(h) and (
            any("매출" in k for k in lower) or h.startswith("매출")
        ):
            shares.append((j, True))
        elif not second and (
            years[j] or "매출액비율" in h or "매출액비중" in h or h == "매출액"
        ):
            combined.append((j, False))
    shares = shares or combined
    return labels, shares[0] if len(shares) == 1 else None, 2 if second else 1


def product_table(rows, year):
    if len(rows) < 2:
        return
    spec = columns(rows, year)
    if not spec:
        return
    labels, share, start = spec
    prior_share = None
    if share and any(YEAR.search(v) for v in rows[0]):
        prev = columns(rows, str(int(year) - 1))
        if prev:
            prior_share = prev[1]
    entries = {}
    values = []
    valid = bool(share)
    for row in rows[start:]:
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
    if not entries:
        return
    if not valid or not 99.5 <= sum(values) <= 100.5:
        for entry in entries.values():
            entry["value"] = None
    return (tuple(norm(rows[0][j]) for j in labels), entries)


def tables(page, year):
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
        for n, match in enumerate(
            re.finditer(r"<table\b[^>]*>.*?</table>", part, re.I | re.S), 1
        ):
            context = (context + " " + clean(part[end : match.start()])).strip()[-90:]
            end = match.end()
            rows = grid(match[0])
            if not rows or re.search(
                "가격|단가|생산능력|점유율|시장규모|원재료|매입", norm("".join(rows[0]))
            ):
                continue
            parsed = product_table(rows, year)
            if parsed:
                yield (*parsed, dict(number=n, context=context))


def compare(before, after, year):
    old = list(tables(before, str(int(year) - 1)))
    new = list(tables(after, str(year)))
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
            and not cur["restated"]
            and k not in prev_text
            and not any(
                v in k or SequenceMatcher(None, v, k).ratio() >= 0.82 for v in left
            )
        ):
            changes.append(
                dict(kind="추가 표기", label=cur["label"], after=cur["value"])
            )
    return dict(
        changes=changes,
        source=src,
        target=dest,
        measured=score[0],
        prior=[v["label"] for v in left.values()],
        current=[v["label"] for v in right.values()],
    )


def pair(code, corp, key, today):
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
    payload = json.loads(b.sources.fetch(b.API + "list.json?" + urlencode(params)))
    if (
        payload.get("status") not in {"000", "013"}
        or int(payload.get("total_page") or 0) > 1
    ):
        raise b.Missing("사업보고서 목록 재확인")
    by_period = {}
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
            period = match[1] + "." + match[2]
            by_period[period] = max(rid, by_period.get(period, ""))
    if not by_period:
        raise Skip("사업보고서 없음")
    this = max(by_period)
    last = str(int(this[:4]) - 1) + this[4:]
    if last not in by_period or by_period[last] == by_period[this]:
        raise Skip("전년 동월 사업보고서 없음")
    return dict(
        period=this, prev_period=last, rid=by_period[this], prev_rid=by_period[last]
    )


def load_report(rid, corp):
    main = decode(b.sources.fetch(b.DART + rid))
    url = b.business_url(main, rid, corp)
    page = decode(b.sources.fetch(url))
    if not HEADING.search(page):
        raise b.Missing("본문 수신 재확인")
    return page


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


def run(root, limit, today=None):
    today = today or datetime.now(b.sources.KST).date()
    key = os.getenv("DART_API_KEY", "").strip()
    ready, stored, active = snapshot(root)
    if not ready or not key:
        print("15번은 14번에 저장된 기업과 2번에 등록한 DART 키가 필요합니다.")
        return 1

    def due(code):
        entry = active.get(code, {})
        return entry.get("attempt", "") <= str(
            today - timedelta(days=1 if entry.get("error") else 30)
        )

    def order(code):
        return active.get(code, {}).get("attempt", ""), hashlib.sha256(
            code.encode()
        ).hexdigest()

    targets = sorted(filter(due, ready), key=order)[:limit]
    print(
        f"사업보고서 전년 비교 {len(targets)}곳 · 수집된 기업 {len(ready)}곳 · 14번 기록은 유지됩니다.",
        flush=True,
    )

    def worker(code):
        time.sleep(0.35)
        old = active.get(code, {})
        meta = dict(ready[code], attempt=str(today))
        try:
            filings = pair(code, meta["corp"], key, today)
            meta.update(filings)
            if old.get("checked") and all(old.get(k) == v for k, v in filings.items()):
                return dict(old, attempt=str(today), checked=str(today), error="")
            before = load_report(meta["prev_rid"], meta["corp"])
            after = load_report(meta["rid"], meta["corp"])
            return dict(
                meta, checked=str(today), **compare(before, after, meta["period"][:4])
            )
        except Skip as exc:
            return dict(meta, checked=str(today), skip=str(exc))
        except b.Missing as exc:
            reason = str(exc)
        except Exception as exc:
            reason = "조회 오류 · " + type(exc).__name__
        return dict(old or ready[code], attempt=str(today), error=reason)

    errors = skipped = found = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(worker, c): c for c in targets}
        for i, future in enumerate(as_completed(jobs), 1):
            row = future.result()
            stored[jobs[future]] = row
            errors += bool(row.get("error"))
            skipped += bool(row.get("skip")) and not bool(row.get("error"))
            found += bool(row.get("changes")) and not bool(row.get("error"))
            if not i % 5 or i == len(targets):
                put(root / "business" / "changes.json", stored)
                print(
                    f"연간 비교 {i}/{len(targets)} · 변화 {found} · 보류 {skipped} · 오류 {errors}",
                    flush=True,
                )
    return 2 if errors else 0
