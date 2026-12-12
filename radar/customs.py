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


def parse(data, hs, end, country=""):
    root = ET.fromstring(data)
    result = (root.findtext(".//{*}resultCode") or "").strip()
    if result not in {"0", "00", "0000"}:
        code = result or (root.findtext(".//{*}returnReasonCode") or "").strip()
        raise Invalid(
            "API " + code if re.fullmatch("[0-9]{1,4}", code) else "API 응답 오류"
        )
    output = {}
    for row in root.findall(".//{*}item"):

        def field(name, row=row):
            return (row.findtext("{*}" + name) or "").strip()

        raw = field("year")
        if "합계" in raw or "총계" in raw or raw.upper() in {"TOTAL", "SUM"}:
            continue
        date = re.sub(r"[-./\s]", "", raw)
        if date not in months(end):
            raise Invalid("기간 형식 확인")
        # Itemtrade uses hsCode, nitemtrade uses hsCd. Never coerce
        # to int or accept arbitrary prefixes and subtotals.
        codes = {
            re.sub(r"[.\s-]", "", field(k)) for k in ("hsCode", "hsCd") if field(k)
        }
        if not codes:
            raise Invalid("HS 코드 필드 누락")
        if codes != {hs}:
            raise Invalid("요청 품목과 응답 HS 코드 불일치")
        if country and field("statCd") and field("statCd").upper() != country:
            raise Invalid("국가 확인")
        if date in output:
            raise Invalid("월 중복")
        vals = [field(k).replace(",", "") for k in ("expDlr", "expWgt")]
        if not all(re.fullmatch(r"[0-9]+(?:\.0+)?", v) for v in vals):
            raise Invalid("금액 또는 중량 결측")
        output[date] = [int(v.split(".")[0]) for v in vals]
    if not output:
        raise Invalid("자료 없음")
    return output


def query(key, hs, end, country):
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
    return parse(sources.fetch(url), hs, end, country)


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
    }
    blocked = set()

    def read(hs, country=""):
        path = cache / (hs + "_" + (country or "WORLD") + ".json")
        source = "country" if country else "world"
        if path.exists() and not refresh:
            item = json.loads(path.read_text(encoding="utf-8"))
            if item["date"] == str(today) or (
                item["date"] >= shift(end, 1)[:4] + "-" + shift(end, 1)[4:] + "-17"
                and len(item["months"]) == 12
            ):
                return item
        if source in blocked:
            raise Invalid("연속 오류로 중단")
        vals = {}
        for t in (end, shift(end, -12)):
            out["calls"] += 1
            time.sleep(0.16)
            vals.update(query(key, hs, t, country))
        item = {"date": str(today), **measure(vals, end)}
        put(path, item)
        return item

    failures = {"world": 0, "country": 0}

    def attempt(hs, country=""):
        group = "country" if country else "world"
        try:
            result = read(hs, country)
            failures[group] = 0
            return result
        except Exception as exc:
            # External exceptions may contain the API key. Only our own messages are safe.
            message = str(exc) if type(exc) is Invalid else "통신 또는 형식 오류"
            if type(exc) is RuntimeError and re.fullmatch(r"HTTP [0-9]{3}", str(exc)):
                message = str(exc)
            out["errors"][hs + (" " + country if country else "")] = message
            if message not in {
                "자료 없음",
                "최근 또는 전년 3개월 누락",
                "금액 또는 중량 기준 부족",
            }:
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
