"""Trading activity on a common calendar. No inference about investor knowledge."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from datetime import datetime, timedelta
from statistics import median
from urllib.parse import unquote, urlencode

from . import sources
from .business import read
from .customs import put

URL = "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"
MARKETS = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
DAYS = 25
FSC = "금융위원회 주식시세정보 · KRX"
SAMPLE = "KRX 일별 시세 · OpenProxy"
QUIET = "거래 둔화"
NORMAL = "중간 범위"
ACTIVE = "거래 확대"
THIN = "저유동성"
MISSING = "판정 보류"


class Unavailable(ValueError):
    """Only fixed messages are allowed to cross the API boundary."""


def name_key(name):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", name)).casefold()


def number(x):
    if not re.fullmatch(r"\d{1,22}", str(x)):
        raise ValueError("integer")
    return int(x)


def normalize(row):
    market = row.get("mrktCtg", row.get("mrktCls"))
    if market not in MARKETS:
        return
    code = str(row["srtnCd"]).strip()
    if not re.fullmatch("[A-Z0-9]{6}", code):
        return
    try:
        value = number(row["trPrc"])
        cap = number(row["mrktTotAmt"])
        volume = number(row["trqu"])
        pct = float(row["fltRt"])
        if cap <= 0 or not math.isfinite(pct) or not -100 < pct <= 300 or bool(volume) != bool(value):
            raise ValueError("quote")
        if not isinstance(row["itmsNm"], str) or not row["itmsNm"].strip():
            raise ValueError("name")
        return code, [row["itmsNm"], MARKETS[market], value, cap, pct, row.get("isinCd", "")]
    except (KeyError, ValueError, TypeError):
        return code, None


def fetch_day(key, day):
    """Request one entire market day. Never publish a partial page set."""
    quotes = {}
    seen = 0
    total = None
    for page in range(1, 51):
        params = dict(serviceKey=unquote(key), basDt=day, numOfRows=1000,
                      pageNo=page, resultType="json")
        try:
            raw = sources.fetch(URL+"?"+urlencode(params))
        except RuntimeError as exc:
            if str(exc) in {"HTTP 401", "HTTP 403"}:
                raise Unavailable("주식시세정보 활용 신청·인증키 확인") from None
            if str(exc) == "HTTP 429":
                raise Unavailable("시세 요청 한도 확인") from None
            raise Unavailable("시세 연결 실패") from None
        if not raw.lstrip().startswith(b"{"):
            raise Unavailable("공공데이터포털 응답 확인 · 주식시세정보 서비스 권한 확인")
        response = json.loads(raw)["response"]
        status = str(response["header"]["resultCode"])
        if status not in {"0", "00", "0000"}:
            raise Unavailable("주식시세정보 활용 신청·호출 한도 확인")
        body = response["body"]
        count = number(body["totalCount"])
        if total is None:
            total = count
        if count != total or int(body.get("pageNo", page)) != page:
            raise Unavailable("시세 페이지 불일치")
        items = (body.get("items") or {}).get("item", [])
        if not total and not items:
            return {}
        if isinstance(items, dict):
            items = [items]
        if not items or seen+len(items) > total:
            raise Unavailable("시세 페이지 누락")
        for item in items:
            if str(item["basDt"]) != day:
                raise Unavailable("시세 기준일 불일치")
            record = normalize(item)
            if record:
                code, data = record
                if code in quotes:
                    raise Unavailable("시세 종목 중복")
                quotes[code] = data
        seen += len(items)
        if seen == total:
            if not quotes:
                raise Unavailable("시세 시장 구분 확인")
            return quotes
        time.sleep(0.12)
    raise Unavailable("시세 페이지 상한")


def metrics(stock, series):
    if not all(series):
        return dict(state=MISSING, reason="25거래일 시세 미완비")
    if any(name_key(v[0]) != name_key(stock["name"]) or v[1] != stock["market"] for v in series):
        return dict(state=MISSING, reason="종목명·시장 변경 또는 불일치")
    if len({v[5] for v in series}) > 1:
        return dict(state=MISSING, reason="표준코드 변경")
    if any(v[2] <= 0 for v in series):
        return dict(state=MISSING, reason="무거래일 포함 · 거래정지 등 확인")
    activity = [v[2]/v[3]*100 for v in series]
    normal, recent = median(activity[:-5]), median(activity[-5:])
    ratio = recent / normal
    turnover = median(v[2] for v in series[-5:])
    high = max(activity[-5:]) / normal
    def move(n):
        return round(100*(math.prod(1+v[4]/100 for v in series[-n:])-1), 3)

    if turnover < 100_000_000:
        state = THIN
    elif ratio >= 2:
        state = ACTIVE
    elif ratio <= 0.7 and high < 3:
        state = QUIET
    else:
        state = NORMAL
    return dict(state=state, recent=round(recent, 6), normal=round(normal, 6),
                ratio=round(ratio, 5), peak=round(high, 4), spike=high >= 3,
                cash=turnover, move5=move(5), move20=move(20),
                daily=[[v[2], v[3], v[4]] for v in series])


def build(items, sessions, source=FSC):
    days = sorted(sessions)
    if len(days) != DAYS or any(datetime.strptime(d, "%Y%m%d").weekday() >= 5 for d in days):
        raise Unavailable("시세 비교 기간 확인")
    if (datetime.strptime(days[-1], "%Y%m%d")-datetime.strptime(days[0], "%Y%m%d")).days > 50:
        raise Unavailable("시세 기간 공백 확인")
    rows = {}
    for stock in items:
        code = stock["code"]
        series = [sessions[d].get(code) for d in days]
        if not any(series):
            continue
        rows[code] = dict(name=stock["name"], market=stock["market"], **metrics(stock, series))
    return dict(version=1, source=source, days=days, rows=rows)


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()


def load_day(folder, key, day, stocks):
    path = folder / (day+".json")
    try:
        saved = read(path)
        if (saved.get("day") == day and saved.get("hash") == digest(saved["rows"])
                and complete(saved["rows"], stocks)):
            return saved["rows"], True
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        pass
    rows = fetch_day(key, day)
    if rows:
        if not complete(rows, stocks):
            raise Unavailable("시장별 시세 수록률 부족")
        put(path, dict(day=day, rows=rows, hash=digest(rows)))
    return rows, False


def complete(rows, stocks):
    for market in MARKETS.values():
        codes = [s["code"] for s in stocks if s["market"] == market]
        if codes and sum(bool(rows.get(c)) and rows[c][1] == market for c in codes) < len(codes)*0.9:
            return False
    return True


def run(root, key, today=None):
    today = today or datetime.now(sources.KST).date()
    folder = root / "attention"
    folder.mkdir(exist_ok=True)
    status = dict(attempt=str(today), cached=0, loaded=0, error="")
    path = root / "attention.json"
    try:
        stocks = read(root / "listed.json").get("items", [])
        if not stocks:
            raise Unavailable("1번에서 상장 목록을 먼저 수집하세요")
        if not key:
            raise Unavailable("2번에서 공공데이터포털 인증키를 등록하세요")
        sessions = {}
        print("거래 관심도 · 최근 25거래일 · 전 종목 일별 수집", flush=True)
        for i in range(1, 54):
            target = today-timedelta(days=i)
            if target.weekday() >= 5:
                continue
            day = target.strftime("%Y%m%d")
            quotes, cached = load_day(folder, key, day, stocks)
            if not quotes:
                if i > 9 and not sessions:
                    raise Unavailable("최근 시세 미확인")
                continue
            sessions[day] = quotes
            status["cached"] += int(cached)
            status["loaded"] = len(sessions)
            if not cached or len(sessions) == DAYS:
                print(f"시세 {len(sessions)}/{DAYS}일 · {day} · 저장본 {status['cached']}일", flush=True)
            if len(sessions) == DAYS:
                break
        result = build(stocks, sessions)
        if not fresh(result["days"][-1], today):
            raise Unavailable("최근 시세 갱신 지연")
        prior = read(path)
        if prior.get("days") and prior["days"][-1] > result["days"][-1]:
            raise Unavailable("이전보다 오래된 시세 · 기존 결과 유지")
        if sum(v["state"] != MISSING for v in result["rows"].values()) < 0.75*len(stocks):
            raise Unavailable("25거래일 종목 대조율 부족")
        put(path, result)
    except Unavailable as exc:
        status["error"] = str(exc)
    except Exception:
        status["error"] = "시세 형식 또는 저장 상태 확인"
    put(folder / "status.json", status)
    if status["error"]:
        print("거래 관심도 ·", status["error"], "· 기존 결과 유지")
        return 2
    return 0


def fresh(day, today):
    return 0 <= (today - datetime.strptime(day, "%Y%m%d").date()).days <= 7
