"""Offline research table with links back to the source filings."""

import json
import re
from html import escape as e

from .financials import DART, FIELDS

UP = ("흑자 전환", "매출·이익률 동반 개선")
STYLE = """<style>
.fin .scroll{max-height:680px}.fin td,.fin th{font-variant-numeric:tabular-nums;text-align:right;padding:11px 8px}
.fin td:first-child,.fin th:first-child,.fin td:last-child,.fin th:last-child{text-align:left}
.fin td:has(a){min-width:150px;white-space:nowrap}.fin td:last-child{min-width:175px;white-space:normal}
.fin tr:hover{background:#f3f9f8}.fin .up{color:#00675f;font-weight:bold}
.fin input,.fin select{font:inherit;border-radius:6px;background:white;border:1px solid #bdcfd3;padding:6px 10px;max-width:100%}
.fin .filters{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:14px 0}
.fin .cards{display:flex;gap:9px;flex-wrap:wrap;margin:16px 0}
.fin .cards div{background:#eef6f6;border-radius:8px;padding:10px 14px;flex:1 0 120px}
.fin .cards b{display:block;font-size:23px;color:#00675f}
.fin tr[hidden]{display:none}
</style>"""
SCRIPT = """<script>
for (const box of document.querySelectorAll('.fin .filters')){
 const section=box.parentElement, search=box.querySelector('input'), select=box.querySelector('select');
 function filter(){
  let n=0;
  for(const r of section.querySelectorAll('tbody tr')){
   r.hidden=!(r.dataset.tags.split(' ').includes(select.value) && r.dataset.stock.toLowerCase().includes(search.value.trim().toLowerCase()));
   if(!r.hidden)n++;
  }
  box.querySelector('output').textContent=n+'개사 표시';
 }
 search.addEventListener('input',filter); select.addEventListener('change',filter);
}
</script>"""


def link(rid, label):
    return (
        f'<a href="{DART}{rid}" target="_blank" rel="noopener">{e(label)}</a>'
        if re.fullmatch(r"[0-9]{14}", rid)
        else "원문 확인 필요"
    )


def won(x):
    return f"{x / 1e8:,.2f}" if x is not None else "미확인"


def mismatch(x, other):
    if not other:
        return False
    return any(
        a["basis"] != b["basis"]
        or a["rid"] != b["rid"]
        or any(abs(a[k] - b[k]) > 1_000_000 for k in FIELDS)
        for a, b in [(x, other), (x["prior"], other["prior"])]
    )


def tags(x):
    out = ["all"]
    if x["signal"] in UP:
        out.append("up")
    if x["signal"] == UP[0]:
        out.append("turn")
        if x["prior"]["op"] < 0:
            out.append("both")
    if x["signal"] == UP[1]:
        out.append("expand")
    if x["sustained"]:
        out.append("repeat")
    if x.get("cf") is not None and x["cf"] < 0:
        out.append("cash")
    if x["signal"] == "적자 전환":
        out.append("loss")
    return out


def record(x, focus, other):
    p = x["prior"]
    tag = tags(x)
    name = e(x["name"])
    code = e(x["code"])
    basis = "연결" if x["basis"] == "CFS" else "별도"
    refs = {x["rid"]: x["q"], p["rid"]: p["q"]}
    for r in (x, p):
        if r.get("subtract"):
            refs.setdefault(r["subtract"], "차감 근거")
    links = " · ".join(link(rid, q) for rid, q in refs.items())
    style = "up" if "up" in tag else ""
    notes = list(x["risks"])
    if "both" in tag:
        notes.insert(0, "직전 분기 대비로도 흑자 전환")
    if "repeat" in tag:
        notes.append("두 분기 연속 개선")
    if mismatch(x, other):
        notes.insert(0, "API·원문 차이 확인")
    if focus and x.get("cf") is None:
        notes.append("현금흐름 미확인")
    note = "<br>".join(map(e, notes)) or "—"
    more = ""
    if focus:
        more = f"""<td>{link(x["contract"], format(x["scale"], ".2f") + "%")}<br><small>기간 반영</small></td>
        <td>{won(x.get("cf"))}</td>"""
    return f"""<tr data-stock="{name} {code}" data-tags="{" ".join(tag)}">
    <td><b>{name}</b><br><small>{code} · {basis} {e(x.get("market", ""))}</small><br>{links}</td>
    <td><span class="{style}">{e(x["signal"])}</span><br><small>{p["q"]} 영업익 {won(p["op"])}</small></td>
    <td>{won(x["rev"])}<br><small>전년 {won(x["prev_rev"])}</small></td>
    <td><b>{x["growth"]:+.1f}%</b><br><small>직전 {p["growth"]:+.1f}%</small></td>
    <td>{won(x["op"])}<br><small>전년 {won(x["prev_op"])}<br>누적 {won(x.get("y_op"))}</small></td>
    <td>{x["margin"]:.2f}%<br><small>전년 {x["old_margin"]:.2f}%</small></td>
    <td><b>{x["change"]:+.2f}</b><br><small>직전 {p["change"]:+.2f}</small></td>
    {more}<td><small>{note}</small></td></tr>"""


def panel(d, focus, others):
    rows = d["rows"]
    header = f"<h2>{e(d['period'])}　{e(d['source'])}</h2><small>자료 확인 {e(d['asof'])} · 대상 {d['total']:,}개사"
    if focus:
        header += f" · 공시 목록 {e(d['ref'])}까지 {int(d['days'])}일"
    header += "</small>"
    sizes = [
        ("비교 가능", len(rows)),
        ("흑자 전환", d["counts"].get(UP[0], 0)),
        ("매출·이익률 동반 개선", d["counts"].get(UP[1], 0)),
        ("비교 제외", len(d["omitted"])),
    ]
    cards = (
        '<div class="cards">'
        + "".join(f"<div>{k}<b>{v:,}</b></div>" for k, v in sizes)
        + "</div>"
    )
    options = {
        "all": "모든 회사",
        "up": "흑자 전환 또는 동반 개선",
        "turn": "전년 동기 대비 흑자 전환",
        "both": "전년 동기와 직전 분기 모두 적자 → 흑자",
        "expand": "매출·이익률 동반 개선",
        "repeat": "두 분기 연속 개선",
        "loss": "적자 전환",
    }
    if focus:
        options["cash"] = "누적 영업현금흐름 음수"
    filters = (
        '<div class="filters"><input type="search" placeholder="회사명 또는 종목코드" aria-label="회사 검색"><select aria-label="실적 조건">'
        + "".join(
            f'<option value="{key}">{label}</option>' for key, label in options.items()
        )
        + f"</select><output>{len(rows)}개사 표시</output></div>"
    )
    titles = [
        "회사 · 공시 원문",
        "판정",
        "매출",
        "매출 증가율",
        "영업이익",
        "영업이익률",
        "변화(%p)",
    ]
    if focus:
        titles += ["계약 원문", "누적 영업CF"]
    titles += ["점검 사항"]
    table = (
        '<div class="scroll"><table><thead><tr>'
        + "".join(f"<th>{k}</th>" for k in titles)
        + "</tr></thead><tbody>"
        + "".join(record(x, focus, others.get(x["code"])) for x in rows)
        + "</tbody></table></div>"
    )
    omitted = ""
    if d["omitted"]:
        omitted = (
            f"<details><summary>제외 사유 {len(d['omitted'])}개사</summary>"
            + "".join(
                f"<p>{e(x['name'])} ({e(x['code'])}) · {e(x['reason'])}</p>"
                for x in d["omitted"]
            )
            + "</details>"
        )
    method = """<details><summary>판정과 읽는 법</summary>
    <p>전년 동기 영업적자에서 당기 흑자가 되면 흑자 전환이다. 양쪽 모두 흑자면서 매출이 10% 이상 늘고 영업이익률이 2%p 이상 상승하면 동반 개선이다. 두 분기 연속 개선은 두 분기 각각 전년 동기보다 매출과 영업이익률이 모두 상승한 경우다.</p>
    <p>직전은 직전 분기의 전년 동기 대비 변화다. 12월 결산 원화 재무제표가 대상이다. 연결 우선, 별도 보완이며 분기 간 기준이 다르면 제외한다. 4분기는 연간에서 3분기 누적을 뺀다. 두 주요 판정, 두 분기 연속 개선, 영업이익 증가액 순으로 정렬했다. 가격과 일회성 손익은 평가하지 않았다.</p>"""
    if focus:
        method += "<p>계약은 비교 가능 공시 중 기간을 반영한 규모가 큰 순으로 회사당 한 건씩 최대 40곳이다. 1년 초과 계약은 최근 매출 대비 비율에 365일을 계약 일수로 나눈 값을 곱한다. 현금흐름은 해당 연도 누적이다. 계약 공시 시점과 실적 기간이 다르므로 실적 변화를 신규 계약의 효과로 해석할 수 없다.</p>"
    return (
        header
        + cards
        + "<p>금액은 억 원, 증가율과 이익률 변화는 전년 동기 대비</p>"
        + method
        + "</details>"
        + filters
        + table
        + omitted
    )


def render_finance(root):
    def read(name):
        path = root / (name + ".json")
        return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}

    market = read("market")
    focus = read("focus")
    others = {
        x["code"]: x
        for x in market.get("rows", [])
        if market["period"] == focus.get("period")
    }
    out = (
        STYLE
        + '<section id="financials" class="fin"><h2>분기 실적 탐색</h2><p>11번은 코스피·코스닥 전체, 12번은 공급계약 기업의 실적과 누적 영업현금흐름을 조회한다.</p></section>'
    )
    for mode, data in (("focus", focus), ("market", market)):
        status = read(mode + "_status")
        if not data and not status:
            continue
        out += f'<section class="fin" id="{mode}">'
        if status:
            label = "12번" if mode == "focus" else "전 종목"
            out += f"<small>{label} · 최근 실행 {e(status['attempt'][:16].replace('T', ' '))} KST</small>"
            if status["error"]:
                out += f"<p><strong>{e(status['error'])}{' · 이전 결과 표시' if data else ''}</strong></p>"
        if data:
            out += panel(data, mode == "focus", others if mode == "focus" else {})
        out += "</section>"
    return out + (SCRIPT if market or focus else "")
