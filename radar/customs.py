"""Korea Customs Service. Each query covers six consecutive months."""

import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from importlib.resources import files
from urllib.parse import unquote, urlencode

from . import sources

COUNTRIES = {"US": "미국", "JP": "일본", "CN": "중국"}
LABELS = json.loads(
    files("radar").joinpath("products.json").read_text(encoding="utf-8")
)


def shift(yyyymm, n):
    y, m = divmod(int(yyyymm[:4]) * 12 + int(yyyymm[4:]) - 1 + n, 12)
    return f"{y:04d}{m + 1:02d}"


def period(today):
    return shift(today.strftime("%Y%m"), -1 if today.day >= 15 else -2)


def months(end):
    return [shift(end, i) for i in range(-5, 1)]


class Invalid(ValueError):
    pass


class ServiceError(Invalid):
    """Errors affecting the endpoint, rather than just the requested HS group."""


def parse(data, hs, end, country="", *, stats=None):
    """Return monthly HS6 totals from exact HS6 rows or disjoint HSK10 rows."""
    if not re.fullmatch(r"[0-9]{6}", hs):
        raise Invalid("요청 HS6 형식 확인")
    root = ET.fromstring(data)
    result = (root.findtext(".//{*}resultCode") or "").strip()
    if result not in {"0", "00", "0000"}:
        code = result or (root.findtext(".//{*}returnReasonCode") or "").strip()
        raise ServiceError(
            "API " + code if re.fullmatch("[0-9]{1,4}", code) else "API 응답 오류"
        )
    output = {}
    seen = set()
    widths = {}
    allowed = set(months(end))
    for row in root.findall(".//{*}item"):

        def field(name, row=row):
            return (row.findtext("{*}" + name) or "").strip()

        raw = field("year")
        if "합계" in raw or "총계" in raw or raw.upper() in {"TOTAL", "SUM"}:
            continue
        date = re.sub(r"[-./\s]", "", raw)
        if date not in allowed:
            raise Invalid("기간 형식 확인")
        # Both endpoints can expand one HS6 into several HSK10 rows per month.
        codes = {
            re.sub(r"[.\s-]", "", field(k)) for k in ("hsCode", "hsCd") if field(k)
        }
        if not codes:
            raise Invalid("HS 코드 필드 누락")
        if len(codes) != 1:
            raise Invalid("응답 HS 코드 필드 충돌")
        code = codes.pop()
        if not re.fullmatch(r"[0-9]{6}(?:[0-9]{4})?", code):
            raise Invalid("응답 HS 코드 형식 확인")
        if code[:6] != hs:
            raise Invalid(f"요청 품목과 응답 HS 코드 불일치 · {date} 응답 {code}")
        if field("statCd").upper() != country:
            raise Invalid("국가 확인")
        if (date, code) in seen:
            raise Invalid(f"월·품목 중복 · {date} {code}")
        if widths.setdefault(date, len(code)) != len(code):
            raise Invalid(f"월별 HS6·HS10 혼재 · {date}")
        seen.add((date, code))
        vals = [field(k) for k in ("expDlr", "expWgt")]
        if not all(
            re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.0+)?", v)
            for v in vals
        ):
            raise Invalid("금액 또는 중량 결측")
        total = output.setdefault(date, [0, 0])
        for i, v in enumerate(vals):
            total[i] += int(v.replace(",", "").split(".")[0])
    if not output:
        raise Invalid("자료 없음")
    if stats is not None:
        stats["detail_rows"] += sum(len(code) == 10 for _, code in seen)
        stats["direct_rows"] += sum(len(code) == 6 for _, code in seen)
    return output


def query(key, hs, end, country, *, stats=None):
    params = {
        "serviceKey": unquote(key),
        "strtYymm": shift(end, -5),
        "endYymm": end,
        "hsSgn": hs,
    }
    route = "Itemtrade/getItemtradeList"
    if country:
        route = "nitemtrade/getNitemtradeList"
        params["cntyCd"] = country
    url = "https://apis.data.go.kr/1220000/" + route + "?" + urlencode(params)
    return parse(sources.fetch(url), hs, end, country, stats=stats)


def measure(vals, end):
    def window(t):
        return [vals.get(m) for m in months(t)[-3:]]

    def sums(xs):
        return [sum(a) for a in zip(*xs)]

    a, b = window(shift(end, -12)), window(end)
    if None in a + b:
        raise Invalid("최근 또는 전년 3개월 누락")
    v, w = sums(a)
    x, y = sums(b)
    if not v or not w or not y:
        raise Invalid("금액 또는 중량 기준 부족")
    prev, now = window(shift(end, -15)), window(shift(end, -3))
    growth = 100 * (x - v) / v
    accel = None
    if None not in prev + now and sums(prev)[0]:
        accel = growth - 100 * (sums(now)[0] - sums(prev)[0]) / sums(prev)[0]
    streak = all(i[0] > j[0] for i, j in zip(b, a))
    pick = v >= 5_000_000 and growth >= 20 and y > w and streak
    return {
        "usd": x,
        "delta": x - v,
        "kg": y,
        "growth": growth,
        "weight": 100 * (y - w) / w,
        "unit": 100 * ((x * w) / (y * v) - 1),
        "accel": accel,
        "streak": streak,
        "pick": pick,
        "months": vals,
    }


def put(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False),
        encoding="utf-8",
    )
    tmp.replace(path)


def summary_text(data):
    geo = sum(" " in name for name in data["errors"])
    pending = len(data["errors"]) - data["skipped"]
    return (
        f"관세청 품목 비교 {len(data['rows'])}/{data['scope']}개 · 국가별 누락 {geo}건"
        f" · API 요청 {data['calls']}회 · 저장 자료 재사용 {data['cached']}건"
        f" · 요청 후 미확인 {pending}건 · 미조회 {data['skipped']}건"
    )


def run(folder, key, today=None, refresh=False, products=None):
    today = today or datetime.now(sources.KST).date()
    end = period(today)
    products = products or LABELS
    cache = folder / "customs" / end
    cache.mkdir(parents=True, exist_ok=True)
    out = {
        "date": str(today),
        "end": end,
        "scope": len(products),
        "rows": [],
        "errors": {},
        "calls": 0,
        "cached": 0,
        "skipped": 0,
        "detail_rows": 0,
        "direct_rows": 0,
    }
    blocked = set()

    def read(hs, country):
        path = cache / (hs + "_" + (country or "WORLD") + ".json")
        source = "country" if country else "world"
        if path.exists() and not refresh:
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                if item["date"] == str(today) or (
                    item["date"] >= shift(end, 1)[:4] + "-" + shift(end, 1)[4:] + "-17"
                    and len(item["months"]) == 12
                ):
                    # A damaged cache entry must not stop other products.
                    result = {"date": item["date"], **measure(item["months"], end)}
                    out["cached"] += 1
                    return result
            except (ValueError, KeyError, TypeError, IndexError):
                pass
        if source in blocked:
            out["skipped"] += 1
            raise Invalid("연속 통신·API 오류로 미조회")
        vals = {}
        for t in (end, shift(end, -12)):
            out["calls"] += 1
            time.sleep(0.16)
            vals.update(query(key, hs, t, country, stats=out))
        item = {"date": str(today), **measure(vals, end)}
        put(path, item)
        return item

    failures = {"world": 0, "country": 0}

    def attempt(hs, country=""):
        group = "country" if country else "world"
        try:
            before = out["calls"]
            result = read(hs, country)
            if out["calls"] > before:
                failures[group] = 0
            return result
        except Exception as exc:
            # External exceptions may include a URL containing serviceKey.
            message = (
                str(exc)
                if type(exc) in (Invalid, ServiceError)
                else "통신 또는 형식 오류"
            )
            if type(exc) is RuntimeError and re.fullmatch(r"HTTP [0-9]{3}", str(exc)):
                message = str(exc)
            out["errors"][hs + (" " + country if country else "")] = message
            if group not in blocked:
                if isinstance(exc, Invalid) and not isinstance(exc, ServiceError):
                    failures[group] = 0
                else:
                    failures[group] += 1
                if failures[group] >= 3:
                    blocked.add(group)
            return None

    for i, hs in enumerate(products, 1):
        print(f"관세청 {end} · {i}/{len(products)} · {hs}", flush=True)
        item = attempt(hs)
        if item:
            out["rows"].append({"hs": hs, **item, "countries": {}})
    out["rows"].sort(key=lambda x: (x["pick"], x["delta"]), reverse=True)
    for row in [r for r in out["rows"] if r["pick"]][:5]:
        for iso in COUNTRIES:
            item = attempt(row["hs"], iso)
            if item:
                row["countries"][iso] = item
    put(folder / "customs.json", out)
    return out
