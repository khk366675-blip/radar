"""Evidence tables. A product keyword is not a verified customs-to-issuer link."""

import json
import re
from datetime import date
from html import escape
from importlib.resources import files

from .customs import COUNTRIES, LABELS, period
from .sources import LIST_URL

WORDS = {
    "847170": r"하드디스크|저장장치|스토리지\(HDD\)",
    "330499": r"스킨\s*케어|기초\s*화장품|베이스\s*메이크업|파운데이션",
    "330420": r"아이섀도|아이라이너|마스카라|아이메이크업",
    "854231": r"프로세서(?!보드)|마이크로컨트롤러|\bMCU\b|SSD\s*컨트롤러",
    "870323": r"가솔린\s*승용차",
    "870460": r"전기\s*화물차",
    "850760": r"리튬\s*이온\s*(?:전지|배터리|축전지)",
    "382600": r"바이오\s*디젤",
    "390130": r"EVA\s*수지|에틸렌비닐아세테이트",
    "190230": r"라면|즉석면",
    "400219": r"스티렌부타디엔|\bSBR\b",
    "400220": r"폴리부타디엔|(?<!스티렌)부타디엔\s*고무",
    "390110": r"저밀도\s*폴리에틸렌|\bLDPE\b",
    "401120": r"(?:트럭|버스|화물차)용\s*타이어",
    "841410": r"진공\s*펌프",
    "842951": r"휠\s*로더|셔블\s*로더",
    "903149": r"광학\s*(?:검사|측정)",
    "854129": r"트랜지스터",
    "340130": r"피부\s*세정|세안제|클렌징폼",
    "870193": r"트랙터|트랙타",
    "291614": r"메타크릴산\s*에스테르|메틸메타크릴레이트",
    "901819": r"심전계|뇌파계|환자감시장치",
}


def match(items, codes):
    for hs in codes:
        if hs not in WORDS:
            continue
        for item in items:
            hit = re.search(WORDS[hs], item["products"], re.IGNORECASE)
            if hit:
                yield hs, item, hit.group()


def pct(a):
    return f"{a:+.1f}%" if a is not None else "—"


def euro(root, today):
    saved = root / "trade.json"
    if saved.exists():
        return json.loads(saved.read_text(encoding="utf-8"))
    # Do not substitute old bundled statistics for future quarters.
    if date(2026, 12, 12) <= today < date(2027, 2, 15):
        obj = json.loads(
            files("radar").joinpath("eu_2026Q3.json").read_text(encoding="utf-8")
        )
        obj["bundled"] = True
        return obj
    return {}


def render(root, today, dart, ir, table, link, trade_links=None):
    def load(name):
        path = root / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    obj = load("customs.json")
    eu = euro(root, today)
    listed = load("listed.json")
    rows = obj.get("rows", [])
    picks = [r for r in rows if r["pick"]]
    # A customs-only retry can be newer than the last daily DART run.
    trade_date = max(today, date.fromisoformat(obj["date"])) if obj else today
    names = {r["hs"] for r in picks} if obj.get("end") == period(trade_date) else set()
    european = {r["hs"] for r in eu.get("candidates", []) if r["status"] == "2차 통과"}

    def basis(hs):
        return " · ".join(
            x
            for x in ["관세청" if hs in names else "", "EU" if hs in european else ""]
            if x
        )

    def evidence(x):
        docs = [d for d in dart if d["code"] == x["code"]]
        materials = [d for d in ir if d["title"] == x["name"]]
        return (
            "<br>".join(
                [
                    link(d, d["day"] + " " + d["title"].split(" · ")[-1])
                    for d in docs[:2]
                ]
                + [link(d, "KIND IR " + d["day"]) for d in materials[:1]]
            )
            or "기간 내 연결 자료 없음"
        )

    tab = '<section id="exports"><h2>한국 수출 변화</h2>'
    if obj:
        tab += f"<p>자료 기준 {escape(obj['end'])} · 실행 {escape(obj['date'])} · {len(rows)} / {obj['scope']}개 비교 · <b>{str(len(picks)) + '개 통과' if rows else '판정 보류'}</b></p>"
        if "detail_rows" in obj:
            tab += f"""<p>이번 API 응답에서 집계한 HS10 세부 행 {int(obj["detail_rows"]):,}개 · HS6 직접 응답 {int(obj["direct_rows"]):,}개 · 저장 자료 재사용 {int(obj["cached"])}건</p>"""
        if obj["end"] != period(trade_date) or obj["date"] < str(today):
            tab += (
                "<strong>이전 수집 결과입니다. 기준월과 실행일을 확인하세요.</strong>"
            )
        tab += "<p>최근 3개월 합계를 전년 동기와 비교했다. 전년 수출액 500만 달러 이상, 수출액 20% 이상 증가, 세 달 모두 전년 동월 대비 증가, 순중량 증가가 조건이다. 가속도는 직전 3개월 대비 성장률 차이다.</p>"

        def entry(r):
            geo = (
                " · ".join(
                    f"{COUNTRIES[c]} {pct(v['growth'])}"
                    for c, v in r["countries"].items()
                )
                or "—"
            )
            return [
                r["hs"] + "　" + escape(LABELS.get(r["hs"], "")),
                f"{r['usd'] / 1e6:,.1f}",
                pct(r["growth"]),
                pct(r["weight"]),
                pct(r["unit"]),
                f"{r['accel']:+.1f}" if r["accel"] is not None else "—",
                geo,
            ]

        head = [
            "HS6　품목",
            "백만 달러",
            "수출액",
            "순중량",
            "달러/kg",
            "가속도(%p)",
            "국가별 수출액 증감률",
        ]
        tab += (
            table(head, [entry(r) for r in picks])
            if picks
            else "<p>"
            + (
                "비교한 품목에서 통과한 항목이 없습니다."
                if rows
                else "비교 가능한 자료가 없습니다. 수집 상태를 확인하세요."
            )
            + "</p>"
        )
        tab += "<small>순중량은 판매 개수와 다르고 달러/kg에는 제품 구성 변화가 섞인다. 국가별 수치는 증가액 상위 통과 품목 5개만 확인한다.</small>"
        tab += (
            "<details><summary>비교한 전체 품목</summary>"
            + table(head, [entry(r) for r in rows])
            + "</details>"
        )
        if obj["errors"]:
            tab += "<p>국가별 미확인 건은 해당 국가의 수치만 보류했다. 13번으로 관세청만 재시도할 수 있다.</p>"
            tab += (
                f"<details{' open' if not rows else ''}><summary>미확인 조회 {len(obj['errors'])}건</summary>"
                + table(
                    ["코드", "사유"],
                    [[escape(k), escape(v)] for k, v in obj["errors"].items()],
                )
                + "</details>"
            )
        tab += '<a href="https://www.data.go.kr/data/15101609/openapi.do">품목별 원자료 ↗</a>　<a href="https://www.data.go.kr/data/15100475/openapi.do">품목별 국가별 원자료 ↗</a>'
    else:
        tab += "<p>관세청 수집 전입니다. 공공데이터포털 키를 등록하고 1번을 실행하세요.</p>"
    tab += "</section>"
    pool = sorted(
        names | european,
        key=lambda hs: (hs not in names or hs not in european, hs not in names, hs),
    )
    signals = list(match(listed.get("items", []), pool))
    if trade_links is not None:
        for hs, x, _ in signals:
            trade_links.setdefault(x["code"], []).append(hs)
    companies = {x["code"] for _, x, _ in signals}
    stock = (
        '<section id="leads"><h2>품목으로 찾은 회사　' + str(len(companies)) + "곳</h2>"
    )
    if not rows:
        stock = stock.replace("품목으로 찾은 회사　0곳", "품목 기반 선별 보류")
        stock += "<strong>관세청 비교 자료 없음 · 한국 수출을 이용한 선별 보류</strong>"
    if eu.get("bundled"):
        stock += "<p>EU는 2026년 3분기 동봉 자료를 사용했다. 실시간 갱신 자료와 구분한다.</p>"
    stock += f"<p>관세청 {escape(obj.get('end', '미수집'))} 통과 또는 EU {escape(eu.get('period', '미수집'))} 2차 통과 → KIND 주요제품 문구 일치 · 상장목록 {escape(listed.get('date', '미수집'))}</p>"
    stock += "<p>해당 HS 코드로 수출하는지, 생산지와 판매 지역이 일치하는지, 이익에 얼마나 기여하는지 확인해야 한다. 유통사와 과거 사업이 포함될 수 있다.</p>"
    if signals:
        stock += table(
            ["근거", "품목", "회사", "주요제품 일치 문구", "조회 기간의 공시·IR"],
            [
                [
                    basis(hs),
                    hs + "<br>" + escape(LABELS.get(hs, "")),
                    f"<b>{escape(x['name'])}</b><br><small>{escape(x['market'])} {escape(x['code'])}</small>",
                    "<details><summary>"
                    + escape(word)
                    + '</summary><div style="max-width:265px;white-space:normal;overflow-wrap:anywhere">'
                    + escape(x["products"])
                    + "</div></details>",
                    evidence(x),
                ]
                for hs, x, word in signals
            ],
        )
    else:
        stock += "<p>현재 연결할 근거가 부족합니다.</p>"
    stock += f'<small>통과 품목 {len(pool)}개 중 검색어 설정 {len(set(pool) & set(WORDS))}개 · 실제 일치 {len({hs for hs, _, _ in signals})}개 · <a href="{escape(LIST_URL)}">KIND 상장법인 목록 ↗</a></small></section>'
    missing = [hs for hs in pool if not any(hs == r[0] for r in signals)]
    if missing:
        extra = (
            "<details><summary>연결 보류 "
            + str(len(missing))
            + "개 품목</summary>"
            + table(
                ["품목", "이유"],
                [
                    [
                        escape(hs + " " + LABELS.get(hs, "")),
                        "상장목록 없음"
                        if not listed
                        else "주요제품 일치 없음"
                        if hs in WORDS
                        else "검색어 미설정",
                    ]
                    for hs in missing
                ],
            )
            + "</details>"
        )
        stock = stock.replace("</section>", extra + "</section>")
    return stock + tab
