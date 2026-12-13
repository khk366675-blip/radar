"""Conservative annual sales evidence. Never derive money from a percentage."""

import re
import unicodedata
from decimal import Decimal

UNITS = {"원": 1, "천원": 1000, "백만원": 10**6, "억원": 10**8}
UNIT = re.compile(r"(?<![가-힣])(?:백만원|천원|억원|원)(?![가-힣])")
YEAR = re.compile(r"(?<!\d)20\d{2}(?!\d)")
NUMBER = r"[+-]?(?:\d{1,18}|\d{1,3}(?:,\d{3}){1,5})(?:\.\d{1,8})?"
CELL = re.compile(rf"({NUMBER}|\({NUMBER}\))(?:\((\d+(?:\.\d+)?)%\))?")
EXCLUDED = re.compile("단가|가격|수량|물량|판매량|생산량|수주|원재료|매입|영업이익|시장점유|매출원가|내부거래|채권|매출총이익|영업수익률|수익률|매출할인|매출채무|목표|전망")
TOTAL = {"총계", "합계", "매출총계", "매출합계", "매출액합계", "총매출액", "총합계", "계"}


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def parse(raw, unit):
    m = CELL.fullmatch(compact(raw))
    if not m or not unit:
        return None
    v = m[1].replace(",", "")
    if v.startswith("("):
        if v[1] in "+-":
            return None
        v = "-" + v[1:-1]
    n = Decimal(v)
    won = n * UNITS[unit]
    if won != int(won):
        return None
    step = max(1, int(Decimal(10) ** n.as_tuple().exponent * UNITS[unit]))
    return dict(raw=raw, won=int(won), step=step)


def scope(text):
    s = compact(text)
    if re.search(r"종속회사|자회사|연결범위(?:의)?변[동경]|분할|합병|재분류|중단사업|사업양수|사업양도", s):
        return None
    kinds = set(re.findall("연결|별도|개별", s.replace("개별재무제표", "별도재무제표")))
    if len(kinds) > 1:
        return None
    segments = re.findall(r"[가-힣A-Za-z0-9&]{1,28}(?:사업부문|부문|사업부|사업본부)", text)
    segments = sorted({v for v in segments if v != "사업부문"})
    return " ".join([*kinds, *segments]) or "표 기준"


def annual_period(title, caption, year, month):
    """Accept explicit calendar years only for December issuers."""
    s = compact(caption + " " + title)
    if month == 12:
        # Require the full year elsewhere and both abbreviated dates to agree.
        if set(YEAR.findall(s)) == {year}:
            short = rf"['’]{year[-2:]}"
            s = re.sub(rf"{short}[./-]0?1[./-]0?1[.]?[~∼]{short}[./-]12[./-]31(?!\d)",
                       "연간", s)
        s = re.sub(
            rf"(?<!\d){year}(?:[./-]0?1[./-]0?1[.]?[~∼]{year}[./-]12[./-]31(?!\d)"
            rf"|년0?1월?[~∼]12월)", "연간", s
        )
    # A percentage range in nearby prose is not a reporting period.
    s = re.sub(r"\d+(?:\.\d+)?%?[~∼]\d+(?:\.\d+)?%", "", s)
    return not re.search("분기|반기|개월|월간|결산기변경|[~∼]", s)


def accounting_basis(info):
    text = compact(info.get("caption", "") + " " + info.get("note", ""))
    return set(re.findall(
        r"총액(?:기준|표시|인식)|순액(?:기준|표시|인식)|유상사급|소급정산|상계\)?(?:처리)?(?:이전|이후|전|후)?",
        text,
    ))


def basis_changed(a, b):
    return accounting_basis(a) != accounting_basis(b)


def metric(headers, year, caption, reported):
    candidates = []
    dated = any(YEAR.search(h) for h in headers)
    for i, header in enumerate(headers):
        h = compact(header)
        years = set(YEAR.findall(h))
        if dated:
            if years != {year}:
                continue
        elif not (
            ("당기" in h and year == reported)
            or ("전기" in h and int(year) == int(reported) - 1)
            or (year == reported and (set(YEAR.findall(caption)) == {year}
                     or (not YEAR.search(caption) and "당기" in caption))
                and not re.search("전기|전년", h))
        ):
            continue
        if EXCLUDED.search(h) or re.search("분기|반기|누적|개월|월간|예상|계획|목표|전년대비|증감", h):
            continue
        if re.search("매출유형|매출구분|매출분류|매출종류|매출품목", h):
            continue
        sales = "매출" in h
        ratio = bool(re.search(r"비율|비중|구성비|점유율|%", h))
        # A parent '매출액' over separate 금액 / 비율 must not turn
        # the percentage subcolumn into an amount.
        leaf = header.split(" / ")[-1]
        if ratio and (not sales or ("매출" not in leaf and re.search("비율|비중|구성비|%", leaf))):
            continue
        bare = re.sub(r"20\d\d년도?|20\d\d|제\d+기|[()\[\]./]", "", h)
        if sales or not bare or (bare == "금액" and "매출" in compact(caption)):
            candidates.append((i, not bare or ratio))
    # A dedicated sales column takes precedence over a neighbouring
    # '매출비중' that also contains the word '매출'.
    direct = [item for item in candidates if not item[1]]
    if direct and all(
        not combined or re.search("비중|비율|구성비|점유율", headers[i])
        for i, combined in candidates
    ):
        candidates = direct
    return candidates[0] if len(candidates) == 1 else (None, False)


def evidence(rows, labels, start, year, caption, note, norm, comparative, month=12, *,
             reference_column=None):
    """Inspect the selected table only. Keep aggregate rows out of the item map."""
    headers = [" / ".join(dict.fromkeys(row[j] for row in rows[:start]))
               for j in range(len(rows[0]))]
    title = " ".join(headers)
    # A unit may be in a caption, in the header, or in a trailing footnote.
    unit_text = " ".join(re.findall(r"단\s*위\s*[:：]?\s*[^)\n]{1,35}", caption + "\n" + note))
    text = unicodedata.normalize("NFKC", unit_text + " " + title)
    text = re.sub(r"단\s*위\s*[:：]?\s*", " ", text)
    units = set(UNIT.findall(re.sub(r"(백\s*만|천|억)\s*원", lambda m: compact(m[0]), text)))
    unit = next(iter(units)) if len(units) == 1 else ""
    basis = scope(" ".join([caption, title, note]))
    info = dict(year=year, unit=unit, scope=basis, headers=headers,
                caption=caption[-250:], note=note[:200])
    reason = ""
    if not unit or re.search(r"USD|EUR|JPY|CNY|달러|엔화|위안|[$€¥]", text, re.I):
        reason = "원화 단위 미확인·혼재"
    elif not basis or re.search("회사명|법인명|종속회사", compact(title)):
        reason = "사업 범위·분류 확인 필요"
    elif not annual_period(title, caption, year, month):
        reason = "연간 기간 미확인"
    elif EXCLUDED.search(compact(caption[-55:])):
        reason = "매출 표 구분 불가"
    extra = [j for j, h in enumerate(headers) if j not in labels and
             re.fullmatch("사업부문|사업부|부문|매출유형|사업구분|부문명", norm(h))]
    kinds = [j for j, h in enumerate(headers) if norm(h) == "매출유형"]
    typed = (len(kinds) == 1 and not EXCLUDED.search(compact(title))
             and any(len(row) == len(headers) and norm(row[kinds[0]]).endswith("매출")
                     for row in rows[start:]))
    items = {}
    for offset, field in [(0, "current"), (1, "prior")]:
        if offset and (not comparative or "current" not in info):
            break
        target = str(int(year) - offset)
        if reference_column is not None and not offset:
            j = reference_column
            combined = compact(headers[j]) != "매출액"
        else:
            j, combined = metric(headers, target, caption, year)
        typed_column = False
        if (j is None and typed and not re.search(
                "누적|예상|계획|목표|전년대비|증감|전망|예측|예산|추정", compact(title))):
            # A bare amount must have one dated column and a sibling ratio.
            choices = [k for k, h in enumerate(headers[:-1])
                       if re.fullmatch(rf"{target}년도?(?:\(제\d+기\))?/금액", compact(h))
                       and norm(h.split(" / ")[-1]) == "금액"
                       and h.split(" / ")[:-1] == headers[k+1].split(" / ")[:-1]
                       and norm(headers[k+1].split(" / ")[-1]) in {"비율", "비중", "구성비"}]
            if len(choices) == 1:
                j = choices[0]
                info["typed"] = typed_column = True
        if j is None:
            if not offset:
                reason = reason or "결산연도·매출액 열 미확인"
            elif any(target in YEAR.findall(h) or "전기" in h for h in headers):
                reason = reason or "전년 비교 열 불명확"
            continue
        col = info[field] = dict(header=headers[j], year=target, column=j + 1)
        if combined and "매출" not in headers[j] and EXCLUDED.search(compact(title)):
            reason = reason or "결합 셀 매출 구분 불가"
        details, totals, ratios = [], [], []
        omitted = []
        plain_total = False
        missing = False
        for i, row in enumerate(rows[start:], start + 1):
            if len(row) != len(headers):
                missing = True
                continue
            names = {norm(v) for v in row}
            if any("내부거래" in n or n.startswith("연결조정") for n in names):
                reason = reason or "내부거래·연결조정 범위 확인 필요"
            if any(s.endswith("소계") for s in names) or "업종코드" in names:
                continue
            raw = row[j]
            v = parse(raw, unit)
            if names & TOTAL:
                totals.append(v)
                if combined and not re.search(r"\(100(?:\.0+)?%\)$", compact(raw)):
                    plain_total = True
                    if "%" in raw or "매출" not in compact(headers[j]):
                        reason = reason or "결합 셀 합계 비율 미확인"
                continue
            if any(s.endswith(("합계", "총계")) for s in names):
                missing = True
                continue
            if combined:
                part = CELL.fullmatch(compact(raw))
                if not part or part[2] is None or not 0 <= float(part[2]) <= 100:
                    v = None
                else:
                    ratios.append(float(part[2]))
            if typed_column and (
                    compact(raw) == "-" and compact(row[j+1]) == "-"):
                # Never assign a value to a dash. Require exact reconciliation
                # of all other rows and a cross-filing prior-year check.
                omitted.append(i)
            elif v is None:
                missing = True
            else:
                details.append(v)
            key = norm("".join(dict.fromkeys(row[k] for k in labels)))
            if not key:
                continue
            item = items.setdefault(key, dict(path=[row[k] for k in extra + labels], row=i))
            if item["row"] != i:
                item["duplicate"] = True
            item[field] = v or dict(raw=raw)
        if totals:
            if len(totals) != 1 or not totals[0] or missing or not details:
                reason = reason or "합계 검산 불가 · 누락·중복 확인"
            else:
                total = col["total"] = totals[0]
                gap = sum(x["won"] for x in details) - total["won"]
                tol = (sum(x["step"] for x in details) + total["step"]) // 2
                col.update(gap=gap, tolerance=tol)
                if omitted:
                    col["omitted"] = omitted
                    if gap or len(omitted) != 1 or len(details) < 2 or total["won"] <= 0:
                        reason = reason or "미기재 행 외 금액 합산 불일치"
                if plain_total:
                    col["detail_share_sum"] = round(sum(ratios), 6)
                    if not 99.5 <= col["detail_share_sum"] <= 100.5:
                        reason = reason or "결합 셀 세부 비중 합계 불일치"
                if abs(gap) > tol:
                    reason = reason or "표 합계 불일치"
        elif combined:
            reason = reason or "결합 셀의 매출 합계 미확인"
    info["reason"] = reason
    return info, items


def check(a, b):
    # Half of each printed last digit. Equal precision gives no licence
    # to change a reported figure by one whole unit.
    tol = 0 if a["step"] == b["step"] else (a["step"] + b["step"]) // 2
    return dict(difference=b["won"] - a["won"], tolerance=tol)


def compare(left, right, src, dest, norm):
    """Cross-check the comparative column before accepting the current pair."""
    a, b = src["sales"], dest["sales"]
    reason = a["reason"] or b["reason"]
    if not reason and basis_changed(a, b):
        reason = "상계·총액·순액 등 매출 인식 기준 주석 차이"
    if not reason and a["scope"] != b["scope"]:
        reason = "연결·별도 또는 사업 범위 변경"
    total_a = a.get("current", {}).get("total")
    total_b = b.get("current", {}).get("total")
    repeated = b.get("prior", {}).get("total")
    if total_a and repeated:
        test = b["total_check"] = check(total_a, repeated)
        if abs(test["difference"]) > test["tolerance"]:
            reason = reason or "전년 합계 재작성·범위 변경 확인"
    if (a.get("typed") or b.get("typed")) and not (total_a and repeated and total_b):
        reason = reason or "매출유형 표 전년 합계 대조 필요"
    if a["scope"] == "표 기준" and not (total_a and repeated and total_b):
        reason = reason or "동일 범위 확인 불가 · 전년 합계 대조 필요"
    rows = []
    for k, cur in right.items():
        old = left.get(k, {})
        p, q = old.get("sales", {}), cur.get("sales", {})
        x, y, z = p.get("current", {}), q.get("current", {}), q.get("prior", {})
        row = dict(label=cur["label"], previous=p, current=q,
                   share_before=old.get("value"), share_after=cur["value"])
        rows.append(row)
        if not old:
            row["reason"] = "전년 동일 품목 미확인"
        elif reason:
            row["reason"] = reason
        elif p.get("duplicate") or q.get("duplicate"):
            row["reason"] = "품목명 중복"
        elif not p.get("path") or not q.get("path"):
            row["reason"] = "품목 경로 미확인"
        elif list(map(norm, p["path"])) != list(map(norm, q["path"])):
            row["reason"] = "사업부·품목 경로 변경"
        elif "won" not in x or "won" not in y:
            row["reason"] = "금액 미기재·형식 미확인"
        elif "prior" in b:
            if "won" not in z:
                row["reason"] = "전년 비교 금액 미기재"
            else:
                test = row["check"] = check(x, z)
                if abs(test["difference"]) > test["tolerance"]:
                    row["reason"] = "전년 금액 불일치 · 정정·재분류 확인"
        if row.get("reason"):
            continue
        # A share and a revenue column may use different denominators.
        # Keep the validated share, but do not combine such figures.
        for item, cell, total in ((old, x, total_a), (cur, y, total_b)):
            if total and total["won"] > 0 and cell["won"] >= 0 and item["value"] is not None:
                implied = cell["won"] * 100 / total["won"]
                if abs(implied - item["value"]) > 0.5 + 100 * cell["step"] / total["won"]:
                    row["reason"] = "표 합계 대비 비중·금액 불일치"
        if row.get("reason"):
            continue
        before, after = x["won"], y["won"]
        delta = after - before
        if x["step"] != y["step"] and 0 < abs(delta) <= (x["step"] + y["step"]) // 2:
            row["reason"] = "표시 단위 차이에 따른 반올림 범위 내 변동"
            continue
        row.update(before=before, after=after, delta=delta,
                   direction="증가" if delta > 0 else "감소" if delta < 0 else "정체",
                   growth=round(delta * 100 / before, 6) if before > 0 else None,
                   basis="전년 원문·비교 열 대조" if "prior" in b else "양년 원문 · 전년 비교 열 없음")
        if total_a and total_b:
            row["total_delta"] = total_b["won"] - total_a["won"]
    return rows


def divergence(row, item):
    """Opposite directions within one reconciled table, beyond printed precision."""
    if row.get("skip") or row.get("error") or "total_delta" not in item or "delta" not in item:
        return
    totals = [row.get(k, {}).get("sales", {}).get("current", {}).get("total", {})
              for k in ("source", "target")]
    cells = [item.get(k, {}).get("current", {}) for k in ("previous", "current")]
    for cell, total in zip(cells, totals):
        if any(type(v.get(k)) is not int for v in (cell, total) for k in ("step", "won")):
            return
        if min(cell["step"], total["step"], total["won"]) <= 0 or not 0 <= cell["won"] <= total["won"]:
            return
    change, overall = item["delta"], item["total_delta"]
    if change != cells[1]["won"]-cells[0]["won"] or overall != totals[1]["won"]-totals[0]["won"]:
        return
    if (change*overall >= 0 or abs(change)*2 <= sum(v["step"] for v in cells)
            or abs(overall)*2 <= sum(v["step"] for v in totals)):
        return
    return "품목 증가·합계 감소" if change > 0 else "품목 감소·합계 증가"
