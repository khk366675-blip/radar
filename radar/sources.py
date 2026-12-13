"""Public source adapters. Keys stay in process memory, never in SQLite."""

from __future__ import annotations

import gzip
import html
import json
import re
import time
import socket
import ssl
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib import error, parse, request

KST = timezone(timedelta(hours=9))
TW = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
KIND = "https://kind.krx.co.kr"
EU = "https://policy.trade.ec.europa.eu/node/2/rss_en"
PR = "https://www.prnewswire.com/rss/"
RSS = {
    "eu": EU,
    **{
        "pr_" + name: PR + slug + "-latest-news/" + slug + "-latest-news-list.rss"
        for name, slug in [
            ("industry", "heavy-industry-manufacturing"),
            ("health", "health"),
            ("retail", "consumer-products-retail"),
        ]
    },
}


class NetworkFailure(RuntimeError):
    """Expose a safe category, without retaining a URL or exception text."""

    def __init__(self, failure):
        cause = getattr(failure, "reason", failure)
        if isinstance(cause, socket.gaierror):
            self.category = "DNS 오류"
        elif isinstance(cause, TimeoutError):
            self.category = "시간 초과"
        elif isinstance(cause, ssl.SSLError):
            self.category = "TLS 오류"
        elif isinstance(cause, ConnectionError):
            self.category = "연결 끊김"
        else:
            self.category = "네트워크 오류"
        super().__init__("연결 실패 또는 시간 초과")


def fetch(url, limit=45000000):
    for attempt in range(2):
        try:
            with request.urlopen(
                request.Request(
                    url, headers={"User-Agent": "RadarResearch/0.3 personal research"}
                ),
                timeout=45,
            ) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("용량 제한 초과")
            return gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data
        except error.HTTPError as ex:
            if ex.code < 500 or attempt:
                raise RuntimeError(f"HTTP {ex.code}") from None
        except (OSError, TimeoutError) as exc:
            if attempt:
                raise NetworkFailure(exc) from None
        time.sleep(1)


def event(uid, day, title, link, **details):
    if parse.urlsplit(link).scheme not in ("https", "http"):
        raise ValueError("주소 형식 오류")
    return dict(
        uid=str(uid), day=str(day), title=" ".join(title.split()), link=link, **details
    )


def rss(data):
    items = ET.fromstring(data).findall(".//item")
    if not items:
        raise ValueError("RSS 항목 미확인")
    for it in items:
        when = parsedate_to_datetime(it.findtext("pubDate"))
        url = it.findtext("link").strip()
        yield event(
            url,
            when.astimezone(KST).date(),
            it.findtext("title"),
            url,
            published=when.isoformat(),
        )


def federal(day):
    for p in range(1, 51):
        q = {"conditions[publication_date][is]": day.isoformat(), "per_page": 200}
        if p > 1:
            q["page"] = p
        val = json.loads(
            fetch(
                "https://www.federalregister.gov/api/v1/documents.json?"
                + parse.urlencode(q)
            )
        )
        for x in val["results"]:
            yield event(
                x["document_number"],
                x["publication_date"],
                x["title"],
                x["html_url"],
                kind=x["type"],
            )
        if p >= val["total_pages"]:
            return
    raise ValueError("연방관보 페이지 상한")


def dart(start, end, key):
    for p in range(1, 1001):
        q = {
            "crtfc_key": key,
            "bgn_de": start.strftime("%Y%m%d"),
            "end_de": end.strftime("%Y%m%d"),
            "last_reprt_at": "N",
            "page_no": p,
            "page_count": 100,
        }
        r = json.loads(
            fetch("https://opendart.fss.or.kr/api/list.json?" + parse.urlencode(q))
        )
        if r["status"] == "013":
            return
        if r["status"] != "000":
            raise ValueError("DART 응답 코드 " + str(r["status"]))
        for x in r["list"]:
            if x["corp_cls"] not in ("Y", "K"):
                continue
            rid = x["rcept_no"]
            yield event(
                rid,
                datetime.strptime(x["rcept_dt"], "%Y%m%d").date(),
                x["corp_name"] + " · " + x["report_nm"],
                "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + rid,
                code=x["stock_code"],
                corp=x["corp_code"],
            )
        if p >= int(r["total_page"]):
            return
        time.sleep(0.25)
    raise ValueError("DART 페이지 상한")


def twse(data):
    rows = json.loads(data.decode("utf-8-sig"))
    if not rows:
        raise ValueError("대만 월매출 누락")
    for x in rows:
        ym = str(x["資料年月"])
        dt = str(x["出表日期"])
        month = f"{int(ym[:-2]) + 1911}-{ym[-2:]}"
        day = date(int(dt[:-4]) + 1911, int(dt[-4:-2]), int(dt[-2:]))
        prev = float(x["營業收入-去年當月營收"] or 0)
        amount = float(x["營業收入-當月營收"])
        yield event(
            month + "-" + x["公司代號"],
            day,
            x["公司代號"] + " " + x["公司名稱"],
            TW,
            month=month,
            sector=x["產業別"],
            amount=amount,
            prior=prev,
            yoy=round((amount / prev - 1) * 100, 2) if prev > 0 else None,
        )


def kind_list(data):
    try:
        body = data.decode("utf-8")
    except UnicodeDecodeError:
        body = data.decode("cp949", "replace")
    if "companysummary_open" not in body and not re.search(
        "없습니다|없습니|없음|조회된 데이터가 없|총.{0,15}0건", body
    ):
        raise ValueError("KIND 응답 구조 확인 필요")
    for row in re.findall("<tr.*?</tr>", body, re.DOTALL):
        if "companysummary_open" not in row:
            continue
        if "alt='코넥스'" in row:
            continue
        name = html.unescape(
            re.search('title="([^"]+)" onclick="companysummary', row)[1]
        )
        day = re.search(r"20\d\d-\d\d-\d\d", row)[0]
        rid = re.search(r"fnDetailView\('(\d+)'", row)[1]
        for link in dict.fromkeys(
            html.unescape(x) for x in re.findall('href="([^"]+)"', row)
        ):
            if not link.startswith("/external/") or not link.lower().endswith(".pdf"):
                continue
            url = KIND + parse.quote(link, safe="/:%&=?+")
            yield event(
                url,
                day,
                name,
                KIND + parse.quote(link, safe="/:%&=?+"),
                ir_id=rid,
                filename=link.split("/")[-1],
            )


def kind(start, end):
    q = {
        "method": "searchIRMaterialsSub",
        "forward": "searchirmaterials_sub",
        "currentPageSize": "3000",
        "pageIndex": "1",
        "fromDate": str(start),
        "toDate": str(end),
        "marketType": "",
        "repIsuSrtCd": "",
        "searchCorpName": "",
        "title": "",
    }
    data = fetch(KIND + "/corpgeneral/irschedule.do?" + parse.urlencode(q))
    if data.count(b"companysummary_open") >= 3000:
        raise ValueError("KIND 조회기간 단축 필요")
    yield from kind_list(data)


def pdf_bytes(url):
    if parse.urlsplit(url).hostname != "kind.krx.co.kr":
        raise ValueError("KIND 호스트 확인 필요")
    data = fetch(url)
    if not data.startswith(b"%PDF") or b"%%EOF" not in data[-4096:]:
        raise ValueError("PDF 형식 오류")
    return data


LIST_URL = KIND + "/corpgeneral/corpList.do?method=download&searchType=13"


def listings(raw):
    try:
        page = raw.decode("utf-8")
    except UnicodeDecodeError:
        page = raw.decode("cp949", "replace")
    found = {}
    records = {}
    for row in re.findall("<tr[^>]*>(.*?)</tr>", page, re.DOTALL | re.IGNORECASE):
        fields = [
            html.unescape(re.sub("<[^>]*>", "", v)).strip()
            for v in re.findall("<td[^>]*>(.*?)</td>", row, re.DOTALL | re.IGNORECASE)
        ]
        if len(fields) < 3:
            continue
        name, mkt, code = fields[:3]
        if mkt not in ("코스닥", "유가", "유가증권") or not re.fullmatch(
            "[A-Z0-9]{6}", code
        ):
            continue
        found.setdefault(name, set()).add(code)
        records[code] = {
            "name": name,
            "market": "코스닥" if mkt == "코스닥" else "코스피",
            "code": code,
            "industry": " ".join(fields[3].split()) if len(fields) > 3 else "",
            "products": " ".join(fields[4].split()) if len(fields) > 4 else "",
        }
    if not found:
        raise ValueError("KIND 상장목록 확인 필요")
    return [records[next(iter(cs))] for cs in found.values() if len(cs) == 1]


def companies(raw):
    return {x["name"]: x["code"] for x in listings(raw)}
