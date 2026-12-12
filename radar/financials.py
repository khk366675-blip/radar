"""Quarterly results for Korean listed companies. All amounts in KRW."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from urllib.parse import urlencode

from . import sources
from .customs import put

API = "https://opendart.fss.or.kr/api/"
REPORT = {"1": "11013", "2": "11012", "3": "11014", "4": "11011"}
DART = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
FIELDS = ("rev", "op", "prev_rev", "prev_op")


class Unavailable(ValueError):
    pass


def previous(q):
    return f"{int(q[:4]) - 1}Q4" if q[-1] == "1" else q[:5] + str(int(q[-1]) - 1)


def target(today):
    y = today.year
    for m, d, period in (
        (11, 15, f"{y}Q3"),
        (8, 15, f"{y}Q2"),
        (5, 16, f"{y}Q1"),
        (4, 1, f"{y - 1}Q4"),
    ):
        if today >= date(y, m, d):
            return period
    return f"{y - 1}Q3"


def periods(q):
    if not re.fullmatch(r"20[1-9][0-9]Q[1-4]", q):
        raise Unavailable("분기 형식 오류")
    items = [q, previous(q)]
    if items[-1][-1] == "4":
        items.append(previous(items[-1]))
    return items


def money(value):
    if value is None:
        return None
    s = str(value).strip().replace("−", "-")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    if re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)", s):
        return int(s.replace(",", ""))
    return None


def account(label):
    name = re.sub(r"\s+", "", label)
    name = re.sub(r"^[Ⅰ-ⅫIVX]+[.]", "", name)
    name = re.sub(r"\(주(?:석)?[\d,~.및-]+\)$", "", name)
    if name in {
        "매출액",
        "매출",
        "수익",
        "매출액(수익)",
        "수익(매출액)",
        "매출수익",
        "영업수익",
    }:
        return "rev"
    if name in {"영업이익", "영업이익(손실)", "영업손익", "영업이익(영업손실)"}:
        return "op"
    if name in {"영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동순현금흐름"}:
        return "cf"
    return None


def enddate(s):
    found = re.findall(r"(20\d\d)[./-]?\s*(\d{1,2})[./-]?\s*(\d{1,2})", s or "")
    return tuple(map(int, found[-1])) if found else None


def expected(q, prior=0):
    m = int(q[-1]) * 3
    return int(q[:4]) - prior, m, 30 if m in (6, 9) else 31


def corp_codes(data):
    found = defaultdict(set)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entry = next(
            i for i in archive.infolist() if i.filename.lower() == "corpcode.xml"
        )
        if entry.file_size > 160_000_000:
            raise Unavailable("고유번호 파일 크기 확인")
        with archive.open(entry) as stream:
            for _, el in ET.iterparse(stream):
                if el.tag != "list":
                    continue
                code = (el.findtext("stock_code") or "").strip()
                corp = (el.findtext("corp_code") or "").strip()
                if re.fullmatch("[A-Z0-9]{6}", code) and re.fullmatch("[0-9]{8}", corp):
                    found[code].add(corp)
                el.clear()
    return {code: next(iter(ids)) for code, ids in found.items() if len(ids) == 1}


def parse_api(rows, q):
    """One issuer, one period. Never fill a missing consolidated line with OFS."""
    if not rows:
        raise Unavailable("보고서 없음")
    basis = "CFS" if any(x["fs_div"] == "CFS" for x in rows) else "OFS"
    data = {"basis": basis, "q": q}
    ids = set()
    for item in rows:
        k = account(item["account_nm"])
        if k not in ("rev", "op") or item["fs_div"] != basis:
            continue
        if item.get("currency") != "KRW":
            raise Unavailable("원화 기준 미확인")
        if item["bsns_year"] != q[:4] or item["reprt_code"] != REPORT[q[-1]]:
            raise Unavailable("보고기간 불일치")
        ids.add(item["rcept_no"])
        for prefix, field in [("thstrm", k), ("frmtrm", "prev_" + k)]:
            at = enddate(item.get(prefix + "_dt"))
            if not at or at != expected(q, int(prefix == "frmtrm")):
                raise Unavailable("12월 결산·비교기간 확인")
            amount = money(item.get(prefix + "_amount"))
            ytd = money(item.get(prefix + "_add_amount"))
            if q[-1] in "14":
                ytd = amount
            elif ytd is None and not re.search(
                rf"{int(q[:4]) - int(prefix == 'frmtrm')}[./-]0?{int(q[-1]) * 3 - 2}[./-]0?1\b",
                item.get(prefix + "_dt") or "",
            ):
                raise Unavailable("3개월·누적 구분 불가")
            if field in data and (data[field], data["y_" + field]) != (amount, ytd):
                raise Unavailable("동일 계정 값 충돌")
            data[field] = amount
            data["y_" + field] = ytd
    if len(ids) != 1 or not re.fullmatch(r"\d{14}", next(iter(ids)) or ""):
        raise Unavailable("접수번호·계정 확인")
    if any(k not in data for k in FIELDS):
        raise Unavailable("손익계정 미확인")
    data["rid"] = next(iter(ids))
    return data


def single(current, prior):
    out = dict(current)
    q = current["q"]
    if q[-1] == "4" and not prior:
        raise Unavailable("4분기 차감자료 없음")
    if prior and (prior["basis"] != current["basis"] or prior["q"] != previous(q)):
        raise Unavailable("연결·별도 또는 분기 불일치")
    for k in FIELDS:
        val = current.get(k)
        if q[-1] != "1" and prior:
            a, b = current.get("y_" + k), prior.get("y_" + k)
            diff = a - b if a is not None and b is not None else None
            if q[-1] == "4":
                val = diff
                out["subtract"] = prior["rid"]
            elif val is None:
                val = diff
                out["subtract"] = prior["rid"]
            elif diff is not None and abs(diff - val) > max(1000, abs(val) * 0.0001):
                raise Unavailable("누적 차이·3개월 값 불일치")
        if val is None:
            raise Unavailable("분기 금액 미확인")
        out[k] = val
    if min(out["rev"], out["prev_rev"]) <= 0:
        raise Unavailable("비교 매출 기준 부족")
    return out


def metrics(s):
    rev, op, old, old_op = [s[k] for k in FIELDS]
    margin = 100 * op / rev
    return {
        "growth": 100 * (rev - old) / old,
        "margin": margin,
        "old_margin": 100 * old_op / old,
        "change": 100 * (op * old - old_op * rev) / (rev * old),
        "gain": op - old_op,
    }


def evaluate(history, company):
    current = single(history[0], history[1])
    prior = single(history[1], history[2] if len(history) > 2 else None)
    m = metrics(current)
    p = metrics(prior)
    op, old = current["op"], current["prev_op"]
    if op > 0 and old < 0:
        signal = "흑자 전환"
    elif op < 0 and old >= 0:
        signal = "적자 전환"
    elif op > 0 and old > 0 and m["growth"] >= 10 and m["change"] >= 2:
        signal = "매출·이익률 동반 개선"
    elif op > 0 and old == 0:
        signal = "흑자 진입"
    elif op < 0 and old < op:
        signal = "적자 축소"
    elif op <= 0:
        signal = "적자·손익분기"
    elif m["change"] <= -2:
        signal = "이익률 하락"
    else:
        signal = "기타"
    risks = []
    if m["growth"] < 0:
        risks.append("매출 감소")
    if m["change"] > 0 and m["margin"] < p["margin"]:
        risks.append("직전 분기 대비 마진 하락")
    if m["growth"] < p["growth"]:
        risks.append("매출 성장 둔화")
    if current["prev_rev"] < 1_000_000_000:
        risks.append("전년 매출 10억 미만")
    if op > 0 and current.get("y_op") is not None and current["y_op"] < 0:
        risks.append("누적 영업적자")
    if current.get("cf") is not None and current["cf"] < 0:
        risks.append("누적 영업현금흐름 음수")
    if prior["op"] > 0 and op > 0 and old < 0:
        risks.append("직전 분기도 흑자")
    return {
        **company,
        **m,
        **current,
        "prior": {**prior, **p},
        "signal": signal,
        "risks": risks,
        "accel": m["growth"] - p["growth"],
        "sustained": m["change"] > 0
        and p["change"] > 0
        and m["growth"] > 0
        and p["growth"] > 0,
    }


def build(companies, statements, q, asof, source):
    rows = []
    omitted = []
    for stock in companies:
        try:
            history = []
            for t in periods(q):
                item = statements.get((stock["code"], t))
                if not item:
                    raise Unavailable(t + " 자료 없음")
                if isinstance(item, str):
                    raise Unavailable(t + " " + item)
                history.append(item)
            rows.append(evaluate(history, stock))
        except Unavailable as ex:
            omitted.append(
                {"code": stock["code"], "name": stock["name"], "reason": str(ex)}
            )
    rows.sort(
        key=lambda x: (
            x["signal"] in ("흑자 전환", "매출·이익률 동반 개선"),
            x["sustained"],
            x["gain"],
        ),
        reverse=True,
    )
    return {
        "period": q,
        "asof": str(asof),
        "source": source,
        "total": len(companies),
        "rows": rows,
        "omitted": omitted,
        "counts": dict(Counter(r["signal"] for r in rows)),
    }


def save_result(root, name, result):
    if result["total"] and not result["rows"]:
        reasons = Counter(x["reason"] for x in result["omitted"])
        raise Unavailable("비교 가능 0개사 · " + reasons.most_common(1)[0][0])
    put(root / (name + ".json"), result)
    return result


def batch(key, stocks, q):
    params = {
        "crtfc_key": key,
        "corp_code": ",".join(x["corp"] for x in stocks),
        "bsns_year": q[:4],
        "reprt_code": REPORT[q[-1]],
    }
    data = json.loads(sources.fetch(API + "fnlttMultiAcnt.json?" + urlencode(params)))
    status = str(data.get("status", ""))
    if status not in {"000", "013"}:
        code = status if re.fullmatch("[0-9]{3}", status) else "미확인"
        raise Unavailable("OpenDART 응답 " + code)
    by_code = defaultdict(list)
    for row in data.get("list") or []:
        if row.get("sj_div") in ("IS", "CIS") and row.get("fs_div") in ("CFS", "OFS"):
            by_code[row["stock_code"]].append(row)
    out = {}
    for x in stocks:
        code = x["code"]
        try:
            out[code] = parse_api(by_code[code], q)
        except Unavailable as ex:
            out[code] = str(ex)
    return out


def market(root, key, q, today, refresh=False):
    if not key:
        raise Unavailable("OpenDART 키 미설정 · 2번에서 확인하세요")
    folder = root / "finance"
    folder.mkdir(exist_ok=True)
    listed = root / "listed.json"
    desc = json.loads(listed.read_text(encoding="utf8")) if listed.exists() else {}
    if desc.get("date") != str(today):
        desc = {
            "date": str(today),
            "items": sources.listings(sources.fetch(sources.LIST_URL)),
        }
        put(listed, desc)
    stocks = [{k: r[k] for k in ("code", "name", "market")} for r in desc["items"]]
    if not stocks:
        raise Unavailable("상장사 목록 없음")
    path = folder / "codes.json"
    saved = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    if refresh or saved.get("day") != str(today):
        mapping = corp_codes(
            sources.fetch(API + "corpCode.xml?" + urlencode({"crtfc_key": key}))
        )
        if not mapping:
            raise Unavailable("고유번호 응답 확인 필요")
        put(path, {"day": str(today), "mapping": mapping})
    else:
        mapping = saved["mapping"]
    statements = {}
    group = []
    for stock in stocks:
        code = stock["code"]
        if code not in mapping:
            statements[code, q] = "고유번호 매칭 실패"
        else:
            group.append(dict(stock, corp=mapping[code]))
    for t in periods(q):
        for i in range(0, len(group), 100):
            subset = group[i : i + 100]
            digest = hashlib.sha256(
                str([(r["code"], r["corp"]) for r in subset]).encode()
            ).hexdigest()[:20]
            path = folder / f"batch_{t}_{digest}.json"
            saved = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
            if refresh or saved.get("day") != str(today):
                time.sleep(0.25)
                items = batch(key, subset, t)
                put(path, {"day": str(today), "items": items})
            else:
                items = saved["items"]
            for code, item in items.items():
                statements[code, t] = item
            print(f"분기 실적 {t} · {i + len(subset)}/{len(group)}", flush=True)
    return save_result(
        root, "market", build(stocks, statements, q, today, "코스피·코스닥 · OpenDART")
    )


def run(root, mode, days, quarter=None, refresh=False):
    from .statements import focus

    today = datetime.now(sources.KST).date()
    stamp = datetime.now(sources.KST).isoformat(timespec="seconds")
    q = quarter or target(today)
    root.mkdir(exist_ok=True, parents=True)
    error = ""
    try:
        periods(q)
        if mode == "focus":
            result = focus(root, q, today, days)
        else:
            result = market(
                root, os.environ.get("DART_API_KEY", "").strip(), q, today, refresh
            )
        print(
            q,
            "비교",
            len(result["rows"]),
            "제외",
            len(result["omitted"]),
            result["counts"],
        )
    except Unavailable as ex:
        error = str(ex)
    except Exception as ex:
        error = "재무 조회 실패 · " + type(ex).__name__
    put(root / (mode + "_status.json"), {"attempt": stamp, "error": error, "period": q})
    if error:
        print(error, "· 이전 결과 유지")
    return 2 if error else 0
