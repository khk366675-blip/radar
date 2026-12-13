"""Bind otherwise undated product sales to explicit annual columns in section 4."""

from __future__ import annotations

import re

from . import amounts as am
from .contracts import clean


SALES = re.compile(r"매출액(?:\((?:비율|비중|%)\))?")
UNSAFE = re.compile(
    r"분기|반기|누적|개월|전망|예상|계획|목표|추정|전기(?:매출|실적|기준)|당기|전년|제\d+기|"
    r"USD|EUR|JPY|CNY|달러|위안|엔화|[$€¥]|수주액|매출원가|수량|단가|가격|내부거래|연결조정", re.I
)


def candidate(meta):
    info = meta.get("sales", {})
    headers = info.get("headers", [])
    text = am.compact(" ".join([*headers, info.get("caption", ""), info.get("note", "")]))
    return ("전기" not in text and info.get("reason") == "결산연도·매출액 열 미확인"
            and not am.YEAR.search(text) and not UNSAFE.search(text)
            and sum(bool(SALES.fullmatch(am.compact(h))) for h in headers) == 1)


def product(page, meta, entries, year):
    from . import changes as c

    for rows, caption, note, number, _ in c.product_grids(page):
        if number != meta["number"] or rows[0] != meta["sales"]["headers"]:
            continue
        spec = c.columns(rows, year)
        if not spec or spec[2] != 1 or any(len(r) != len(rows[0]) for r in rows):
            return
        col = next(i for i, h in enumerate(rows[0]) if SALES.fullmatch(am.compact(h)))
        info, items = am.evidence(rows, spec[0], 1, year, caption, note, c.norm,
                                  False, reference_column=col)
        total = info.get("current", {}).get("total")
        if info["reason"] or not total or total["won"] <= 0:
            return
        values = {k: dict(v, sales=items.get(k, {})) for k, v in entries.items()}
        return info, values


def references(page):
    from . import changes as c

    headings = list(c.HEADING.finditer(page))
    for i, heading in enumerate(headings):
        if not re.match(r"4\.매출", am.compact(clean(heading[1]))):
            continue
        end = headings[i+1].start() if i+1 < len(headings) else len(page)
        section = page[heading.end():end]
        tables = list(re.finditer(r"<table\b[^>]*>.*?</table>", section, re.I | re.S))
        last, legend = 0, ""
        for n, match in enumerate(tables, 1):
            caption = (legend + " " + clean(section[last:match.start()])).strip()[-250:]
            last, legend = match.end(), ""
            rows = c.grid(match[0])
            if rows and len(rows) <= 2 and "단위" in clean(match[0]):
                legend = caption + " " + clean(match[0])
                continue
            if len(rows) < 3 or any(len(r) != len(rows[0]) for r in rows):
                continue
            stop = tables[n].start() if n < len(tables) else len(section)
            tail = clean(section[last:stop])[:200]
            note = tail if re.match(r"^(?:※|주\s*\d*\)|\*|연결|별도|개별)", tail) else ""
            yield n, caption, note, rows


def reference(rows, caption, note, year):
    from . import changes as c

    # Only explicit years. A fiscal term, column order or document date
    # alone does not identify a sales period.
    head = list(map(am.compact, rows[0]))
    context = am.compact(caption + " " + note)
    units = re.findall(r"단위[:：](백만원|천원|억원|원)(?=[)\],%]|$)", context)
    if (len(units) != 1 or UNSAFE.search(context) or re.search(r"(?:,|/)(?:백만원|천원|억원|원)", context) or not am.annual_period("", caption, year, 12)
            or not am.scope(caption + " " + note) or "매출" not in context + "".join(head)):
        return
    if any(re.search(r"분기|반기|누적|개월|계획|목표|예상|전망|증감|수량|가격|단가|판매량|전년대비|달러|USD|EUR|JPY|CNY|[$€¥]", h, re.I)
           for h in head):
        return
    labels = [j for j, h in enumerate(head) if c.LABEL.fullmatch(c.norm(h))]
    if not labels:
        return
    cols = {}
    lower = list(map(am.compact, rows[1]))
    split = any(h in {"금액", "매출액", "매출금액", "비중", "비율", "%"} for h in lower)
    for j, h in enumerate(head):
        match = re.fullmatch(r"(?:제?\d+기)?\(?(\d{4})(?:년도?|연도)?\)?(?:\(제?\d+기\))?", h)
        if not match or (split and lower[j] not in {"금액", "매출액", "매출금액"}):
            continue
        if match[1] in cols:
            return
        cols[match[1]] = j
    years = (str(int(year)-1), year)
    if not all(y in cols for y in years) or max(labels) >= min(cols.values()):
        return
    pair = [cols[y] for y in years]
    unit = units[0]
    totals, entries = [], {}
    for n, r in enumerate(rows, 1):
        if n <= 1 + int(split):
            continue
        names = {c.norm(v) for v in r[:min(cols.values())]}
        if any(re.search("연결조정|내부거래|상계|매출차감", v) for v in names):
            return
        if names & {"수출", "내수", "국내", "해외", "국외"}:
            continue
        parts = list(dict.fromkeys(c.norm(r[j]) for j in labels))
        key = "".join(part for part in parts if part not in am.TOTAL | {"소계"})
        cells = [am.parse(r[j], unit) for j in pair]
        if not key and names & am.TOTAL:
            if names <= am.TOTAL | {"", "소계"}:
                totals.append((n, cells))
        elif key:
            entries.setdefault(key, []).append((n, cells))
    if len(totals) != 1 or totals[0][0] != len(rows) or not all(totals[0][1]):
        return
    proof = dict(unit=unit, columns=[j+1 for j in pair], headers=[rows[0][j] for j in pair],
                 total_row=totals[0][0], totals=totals[0][1], caption=caption, note=note)
    return proof, entries


def agrees(x, y):
    if not x or not y or "won" not in x or "won" not in y:
        return False
    test = am.check(x, y)
    return abs(test["difference"]) <= test["tolerance"]


def locate(page, year):
    matches = []
    for number, caption, note, rows in references(page):
        found = reference(rows, caption, note, str(year))
        if found:
            matches.append((number, *found))
    return matches[0] if len(matches) == 1 else None


def verify(before, after, year, left, right, src, dest):
    """Both section 2 totals and each admitted item must agree with section 4."""
    from . import changes as c

    if not candidate(src) or not candidate(dest):
        return
    match = locate(after, year)
    if not match:
        return
    number, proof, entries = match
    old = product(before, src, left, str(int(year)-1))
    new = product(after, dest, right, str(year))
    if not old or not new:
        return
    a, left = old
    b, right = new
    if a["scope"] != b["scope"] or am.basis_changed(a, b) or am.basis_changed(b, proof):
        return
    scope = am.scope(proof["caption"] + " " + proof["note"])
    if scope != "표 기준" and b["scope"] != "표 기준" and scope != b["scope"]:
        return
    if not all(agrees(info["current"]["total"], total)
               for info, total in zip((a, b), proof["totals"])):
        return
    b["prior"] = dict(year=a["year"], column=proof["columns"][0],
                      header=proof["headers"][0], total=proof["totals"][0])
    proof["table"] = number
    b["reference"] = proof
    for key in left.keys() & right.keys():
        items = entries.get(key, [])
        if len(items) != 1:
            continue
        n, cells = items[0]
        old_cell = left[key]["sales"].get("current")
        current = right[key]["sales"]
        if agrees(old_cell, cells[0]) and agrees(current.get("current"), cells[1]):
            current.update(prior=cells[0], reference_row=n, reference_current=cells[1])
    prev, cur = dict(src, sales=a), dict(dest, sales=b)
    sales = am.compare(left, right, prev, cur, c.norm)
    if not any("delta" in row for row in sales):
        return
    for row in sales:
        if "delta" in row:
            row["basis"] = "양년 주요 제품 표와 당기 매출 실적 표의 품목·합계 대조"
        elif row.get("reason") == "전년 비교 금액 미기재":
            row["reason"] = "매출 실적 표에서 동일 품목·양년 금액 확인 불가"
    return prev, cur, sales
