import json
import re
import statistics
from datetime import datetime, timedelta
from html import escape
from importlib.resources import files

from .research import euro, render
from .sources import KST, TW
from .store import connect, latest

SOURCES = {
    "list": "KIND 상장목록",
    "kind": "KIND IR",
    "twse": "대만 TWSE",
    "fed": "미국 연방관보",
    "eu": "EU 통상위",
    "pr_health": "PR · 헬스케어",
    "pr_industry": "PR · 제조",
    "pr_retail": "PR · 소비재",
    "dart": "OpenDART",
    "pdf": "KIND PDF",
}
RULES = [
    ("일정·연기", r"postponement|extension of time|연기"),
    (
        "공급 변화",
        r"close[sd]? (?:its |the )?(?:plant|mill|facility)|shut.?down|closur[e]|permanently cease|production capacity|capacity expansion|production cut|생산중단|신규시설투자",
    ),
    ("가격", r"price (?:increase|adjustment|cut)|raises? prices|increases? prices"),
    (
        "통상·규제",
        r"anti.?dumping|countervailing|import quotas|imposes duties|safeguard investigation|unfairly subsidised|tariff",
    ),
    (
        "유통·계약",
        r"distribution agreement|supply agreement|retail rollout|nationwide rollout|공급계약|판매계약",
    ),
    (
        "심사·급여",
        r"FDA (?:approv|complete response|clearance)|reimbursement|임상시험|품목허가",
    ),
    ("기업 실적", r"잠정|영업실적|손익구조|가이던스|영업전망"),
    ("자본 변화", r"유상증자|전환사채|자기주식|교환사채"),
]


def classify(title):
    return next((k for k, r in RULES if re.search(r, title, re.IGNORECASE)), None)


def e(x):
    return escape(str(x), quote=True)


def a(row, label=None):
    return (
        '<a href="'
        + e(row["link"])
        + '" target="_blank" rel="noopener">'
        + e(label or row["title"])
        + " ↗</a>"
    )


def table(headers, rows):
    return (
        '<div class="scroll"><table><thead><tr>'
        + "".join("<th>" + e(x) + "</th>" for x in headers)
        + "</tr></thead><tbody>"
        + (
            "".join(
                "<tr>" + "".join("<td>" + str(x) + "</td>" for x in r) + "</tr>"
                for r in rows
            )
            or '<tr><td colspan="9">해당 범위에 표시할 자료가 없습니다.</td></tr>'
        )
        + "</tbody></table></div>"
    )


def contract_view(dart, kind, codes):
    deals = [x for x in dart if re.search("공급계약|판매계약", x["title"])]
    counts = {"체결": 0, "정정": 0, "해지·철회": 0, "기타": 0}
    linked = []
    docs = {}
    for ir in kind:
        code = codes.get(ir["title"])
        if code:
            docs.setdefault(code, []).append(ir)
    for x in deals:
        title = x["title"].split(" · ", 1)[-1]
        tag = (
            "해지·철회"
            if re.search("해지|철회|해제", title)
            else "정정"
            if "정정" in title
            else "체결"
            if "체결" in title
            else "기타"
        )
        counts[tag] += 1
        if x["code"] in docs:
            linked.append(
                [
                    e(x["day"]),
                    e(x["code"]),
                    e(tag),
                    a(x),
                    "<br>".join(
                        a(d, d["day"] + " · " + d["filename"]) for d in docs[x["code"]]
                    ),
                ]
            )
    body = '<section id="contracts"><h2>공급계약과 IR이 함께 나온 회사</h2>'
    if not dart:
        return (
            body
            + "<p>조회 기간의 공시가 없습니다. 수집 상태를 확인하세요.</p></section>"
        )
    body += (
        "<p>공시 제목 기준 "
        + str(len(deals))
        + "건　"
        + " · ".join(k + " " + str(v) + "건" for k, v in counts.items())
        + "</p>"
    )
    body += "<p>동일 종목코드와 조회 기간만 대조했다. IR이 계약 내용을 다루는지는 본문에서 확인해야 한다. 정정과 해지·철회는 체결 건수에서 제외했다.</p>"
    return (
        body
        + table(["공시일", "코드", "구분", "DART", "KIND IR"], linked)
        + "</section>"
    )


def report(root, days, sample=False):
    db = connect(root)
    latest_run = db.execute("select max(started) from runs").fetchone()[0]
    today = (
        datetime.fromisoformat(latest_run).astimezone(KST).date()
        if latest_run
        else datetime.now(KST).date()
    )
    start = today - timedelta(days - 1)

    def recent(k):
        return [x for x in latest(db, k) if str(start) <= x["day"] <= str(today)]

    log = db.execute(
        "select source,status,received,added from runs where started=?", (latest_run,)
    ).fetchall()

    def lognote(k, state):
        return e(state) if state == "정상" else "<strong>" + e(state) + "</strong>"

    failures = [SOURCES[k] for k, state, _, _ in log if state != "정상"]
    foreign = sorted(
        [
            (x["day"], k, x)
            for k in ("fed", "eu", "pr_industry", "pr_retail", "pr_health")
            for x in recent(k)
            if classify(x["title"])
        ],
        key=lambda t: t[0],
        reverse=True,
    )
    kind = recent("kind")
    dart = recent("dart")
    tw = latest(db, "twse")
    month = max([t["month"] for t in tw], default="—")
    tw = [x for x in tw if x["month"] == month]
    sectors = {}
    for t in tw:
        if t["yoy"] is not None:
            sectors.setdefault(t["sector"], []).append(t["yoy"])
    stats = sorted(
        [
            (statistics.median(v), k, len(v), sum(x > 0 for x in v) / len(v) * 100)
            for k, v in sectors.items()
            if len(v) >= 5
        ],
        reverse=True,
    )
    pdf = {url: (h, n) for url, h, n in db.execute("SELECT * FROM pdf")}
    stocks = root / "stocks.json"
    codes = json.loads(stocks.read_text(encoding="utf-8")) if stocks.exists() else {}
    distinct = set()
    ir = []
    for row in sorted(kind, key=lambda x: (x["day"], x["ir_id"])):
        h, n = pdf.get(row["link"], (None, None))
        tag = "링크만" if not h else "기간 내 중복" if h in distinct else "PDF 확인"
        if h:
            distinct.add(h)
        ir.append(
            [
                row["day"],
                e(row["title"])
                + " <small>"
                + e(codes.get(row["title"], "코드 미확인"))
                + "</small>",
                a(row, row["filename"]),
                tag,
                "—" if n is None else f"{n:,}자" + (" · 판독 필요" if n < 1000 else ""),
            ]
        )
    news = table(
        ["자료일", "출처", "단서", "원문 제목"],
        [[d, SOURCES[k], classify(x["title"]), a(x)] for d, k, x in foreign],
    )
    tradetext = "분기 분석 미실행"
    obj = euro(root, today)
    if obj:
        rows = obj["candidates"]
        labels = json.loads(
            files("radar").joinpath("products.json").read_text(encoding="utf-8")
        )
        tradetext = f"<p>{e(obj['period'])} · 비교 {obj['compared']:,}개 → 1차 {len(rows)}개 → 2차 {sum(r['status'] == '2차 통과' for r in rows)}개</p>"
        if obj.get("bundled"):
            tradetext += "<p>기본 제공 자료 · 2026년 12월 12일 계산</p>"
        tradetext += "<p>EU 역외 수입 기준. 전년 동기보다 3개월 연속 증가한 품목의 금액 성장률과 중량 점유율을 비교했다. 기업별 매출 귀속은 미확인이다.</p>"
        tradetext += table(
            ["HS6", "품목", "한국산 금액 YoY", "역외 금액 YoY", "중량 비중", "결과"],
            [
                [
                    e(r["hs"]),
                    e(labels.get(r["hs"], "품목명 확인 필요")),
                    f"{r['kr_growth']:+.1f}%",
                    f"{r['ext_growth']:+.1f}%",
                    f"{r['shares_pct'][-1]:.2f}%" if r["shares_pct"] else "—",
                    e(r["status"]),
                ]
                for r in sorted(rows, key=lambda r: r["status"] != "2차 통과")
            ],
        )
    db.close()
    s = """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Radar · 산업 탐색</title>
<style>*{box-sizing:border-box}body{background:#f3f6f8;color:#193244;margin:0;font:15px/1.65 system-ui,'Malgun Gothic',sans-serif;word-break:keep-all}main{max-width:1140px;margin:auto;padding:24px 15px}header{background:#112e40;color:white;border-radius:14px;padding:25px}header b{color:#76dfc6;letter-spacing:2px}h1,h2{letter-spacing:-.04em;line-height:1.4;margin:10px 0}h2{font-size:21px}p{margin:8px 0}section{padding:19px 18px;background:white;border:1px solid #d9e4e9;border-radius:14px;margin:16px 0}a,summary{color:#00675f}summary{cursor:pointer;font-weight:bold}details{margin:10px 0}table{width:100%;border-collapse:collapse;font:14px/1.55 system-ui,sans-serif;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:10px 9px;vertical-align:top;border-bottom:1px solid #dde7eb;white-space:nowrap}td:has(a){white-space:normal;min-width:240px;word-break:normal;overflow-wrap:anywhere}th{background:#e7f3f2;position:sticky;top:0}strong{color:#ab481c}.scroll{max-height:440px;overflow:auto}nav{display:flex;flex-wrap:wrap;gap:16px;padding:12px 0 0}nav a{font-weight:650}small{color:#496275}</style><main>"""
    dart_summary = (
        "DART 미수집"
        if "OpenDART" in failures
        else f"국내 공시 {len(dart)}건"
        if log
        else "공시 수집 전"
    )
    s += f"<header><b>RADAR　 /　 0.3.1</b><h1>산업 변화와 기업 공시</h1>{start} ~ {today}　·　제목 기반 해외 단서 {len(foreign)}건　·　KIND 첨부 {len(kind)}개　·　{dart_summary}</header>"
    if sample:
        s += "<section><b>2026년 12월 12일 고정 예시</b><p>Eurostat 2026년 3분기 자료와 KIND 상장사 주요제품을 연결한 결과입니다. OpenDART와 관세청을 제외했습니다. PC에서 1번을 실행하면 별도의 보고서가 생성됩니다.</p></section>"
    s += (
        "<nav>"
        + "".join(
            f'<a href="#{k}">{name}</a>'
            for k, name in [
                ("state", "수집 상태"),
                ("contracts", "공급계약과 IR"),
                ("leads", "확인할 회사"),
                ("exports", "한국 수출"),
                ("foreign", "해외 사건"),
                ("local", "국내 공시"),
                ("kind", "기업 IR"),
                ("trade", "EU 무역"),
                ("tw", "대만 월매출"),
            ]
        )
        + "</nav>"
    )
    s += '<section id="state"><h2>수집 상태</h2>'
    cp = root / "customs.json"
    cx = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {}
    if not cx.get("rows"):
        failures.append("관세청 비교 불가")
    elif cx.get("date") != str(today):
        failures.append("관세청 이전 실행")
    elif cx.get("errors"):
        failures.append("관세청 일부 누락")
    if not obj:
        failures.append("EU 분기 분석 미실행")
    if failures:
        s += "<strong>미수집 또는 부분 실패 · " + ", ".join(failures) + "</strong>"
    s += "<p>첫 실행의 신규 건수는 최초 저장량이다. 이전 저장 자료도 조회 기간에 포함하며 실패한 출처는 이전 값이 남을 수 있다.</p>"
    s += (
        "<details><summary>출처별 실행 내역</summary>"
        + table(
            ["출처", "상태", "수신", "신규·변경"],
            [[SOURCES[k], lognote(k, t), n, d] for k, t, n, d in log],
        )
        + "</details></section>"
    )
    s += contract_view(dart, kind, codes)
    s += render(root, today, dart, kind, table, a)
    s += (
        '<section id="foreign"><h2>해외 사건 후보</h2><p>제목에 사건 유형을 나타내는 단어가 있는 자료다. 대상 제품, 시행일, 국내 기업 노출은 원문 확인이 필요하다.</p>'
        + news
        + "</section>"
    )
    s += (
        '<section id="local"><h2>국내 공시</h2>'
        + (
            "DART_API_KEY가 설정되지 않았다. 공시 유무를 판정할 수 없다."
            if any(k == "dart" and t == "키 미설정" for k, t, _, _ in log) and not dart
            else table(
                ["접수일", "종목코드", "분류", "원문"],
                [
                    [x["day"], e(x["code"]), classify(x["title"]) or "기타", a(x)]
                    for x in dart
                ],
            )
        )
        + "</section>"
    )
    s += (
        f'<section id="kind"><h2>기업 IR</h2><p>첨부 {len(ir)}개 중 저장된 고유 PDF {len(distinct)}개. 원본 해시가 같은 파일만 중복으로 표시한다.</p>'
        + table(["자료일", "회사", "원문 PDF", "상태", "텍스트"], list(reversed(ir)))
        + "</section>"
    )
    s += '<section id="trade"><h2>EU 수입 품목 탐색</h2>' + tradetext + "</section>"
    s += f'<section id="tw"><h2>대만 상장사 월매출　{e(month)}</h2><p>기업 {len(tw):,}곳 · 전년 동월 매출이 양수인 기업이 5곳 이상인 산업의 중앙값. 한국 기업의 실적 방향은 별도로 검증한다.</p>'
    s += table(
        ["업종 원문", "비교 업체", "매출 YoY 중앙값", "성장 기업 비율"],
        [[e(k), n, f"{v:+.1f}%", f"{p:.0f}%"] for v, k, n, p in stats],
    )
    s += (
        '<a href="'
        + TW
        + '">TWSE 월매출 원문 ↗</a></section><small>개인 리서치용 · 1차 선별 단계 · 수급 및 매크로 제외</small></main></html>'
    )
    (root / "report.html").write_text(s, encoding="utf-8")
