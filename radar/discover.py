"""Universe-first discovery. Trade links annotate rows but never affect order."""

import json
import re
from collections import Counter, defaultdict
from html import escape
from statistics import median

from . import attention_view
from .business import PROSPECTUS, meaningful, read
from .contracts import summarize
from .financials import DART


def discovery(items, market, dart, details, index, trade):
    financials = {x["code"]: x for x in market.get("rows", [])}
    missing = {x["code"]: x["reason"] for x in market.get("omitted", [])}
    contracts = {}
    for x in summarize(dart, details)["ranked"]:
        contracts.setdefault(x["code"], x)
    investment = {}
    for x in sorted(dart, key=lambda x: x["day"], reverse=True):
        title = re.sub(r"\s+", "", x["title"].split(" · ")[-1])
        if (
            title.startswith("신규시설투자")
            and "정정" not in title
            and "철회" not in title
        ):
            investment.setdefault(x["code"], x)
    records = []
    for stock in items:
        code = stock["code"]
        x = financials.get(code)
        annual = index.get(code, {})
        if annual.get("name") != stock["name"]:
            annual = {}
        tags = []
        refs = []
        if x:
            if x["signal"] == "흑자 전환":
                tags.append("흑자 전환")
            if x["signal"] == "매출·이익률 동반 개선":
                tags.append("동반 개선")
            if x["op"] > 0 and x["growth"] > 0 and x["accel"] >= 10 and x["change"] > 0:
                tags.append("성장 가속")
            refs.append([market["period"], x["rid"]])
        if code in contracts:
            tags.append("공급계약")
            refs.append(["계약", contracts[code]["uid"]])
        if code in investment:
            tags.append("시설투자")
            refs.append(["투자 공시", investment[code]["uid"]])
        if annual.get("rid"):
            refs.append(
                [
                    annual.get("kind", "사업보고서") + " " + annual["rid"][:8],
                    annual["rid"],
                ]
            )
        records.append(
            dict(
                name=stock["name"],
                code=code,
                market=stock["market"],
                industry=stock.get("industry") or "업종 미확인",
                kind=stock.get("products", ""),
                overview=meaningful(annual.get("overview", [])),
                via_history=annual.get("via_history", False),
                products=meaningful(annual.get("products", [])),
                sales=meaningful(annual.get("sales", [])),
                status=annual.get("error", ""),
                document=annual.get("kind", "사업보고서") if annual.get("rid") else "",
                trade=sorted(trade.get(code, [])),
                tags=tags,
                refs=refs,
                broad=bool(
                    x and x["growth"] > 0 and x["change"] > 0 and x["accel"] > 0
                ),
                growth=x["growth"] if x else None,
                delta=x["change"] if x else None,
                prev=x["prior"]["growth"] if x else None,
                risks=x["risks"] if x else [missing.get(code, "실적 자료 없음")],
                subject=contracts.get(code, {}).get("subject", ""),
                gain=x["gain"] if x else 0,
            )
        )

    # Alternate industries at each depth. Neither branch needs any HS metadata.
    def priority(r):
        events = sum(t in ("공급계약", "시설투자") for t in r["tags"])
        earnings = len(r["tags"]) > events
        return (-(earnings + bool(events)), -len(r["tags"]), -r["gain"], r["code"])

    records.sort(key=priority)
    depth = Counter()
    for x in records:
        key = bool(x["tags"]), x["industry"]
        x["depth"] = depth[key]
        depth[key] += 1
    records.sort(key=lambda x: (not x["tags"], x["depth"], priority(x)))
    return records


def sectors(rows):
    groups = defaultdict(list)
    for x in rows:
        if x["growth"] is not None and x["industry"] != "업종 미확인":
            groups[x["industry"]].append(x)
    result = []
    for industry, group in groups.items():
        n = len(group)
        if n < 5:
            continue
        changed = sum(x["broad"] for x in group)
        result.append(
            (
                changed / n,
                changed,
                n,
                industry,
                median(x["growth"] for x in group),
                median(x["delta"] for x in group),
            )
        )
    return sorted(result, reverse=True)


def sector_html(rows):
    stats = sectors(rows)
    if not stats:
        return ""
    return (
        """<details class="breadth"><summary>어느 업종에서 개선이 확산됐나 · 업종별 비교</summary>
<p>비교 가능 기업이 5곳 이상인 KIND 업종을 대상으로 한다. 전년 동기보다 매출과 영업이익률이 모두 높고 매출 증가율도 직전 분기의 전년 동기 대비 증가율을 웃도는 회사의 비율 순이다. 업종을 누르면 해당 기업만 표시한다.</p>
<div class="scroll"><table><thead><tr><th>업종</th><th>해당 / 비교</th><th>비율</th><th>매출 증가율 중앙값</th><th>이익률 변화 중앙값</th></tr></thead><tbody>"""
        + "".join(
            f'<tr><td><button type="button">{escape(name)}</button></td><td>{hits} / {total}</td><td>{rate:.1%}</td><td>{growth:+.1f}%</td><td>{delta:+.2f}%p</td></tr>'
            for rate, hits, total, name, growth, delta in stats
        )
        + "</tbody></table></div></details>"
    )


def panel(root, trade, dart, details, signals=None):
    listed = read(root / "listed.json")
    if not listed.get("items"):
        return '<section id="discover"><h2>전 종목 발굴</h2>1번으로 상장사 목록을 수집하세요.</section>'
    market = read(root / "market.json")
    index = read(root / "business" / "index.json")
    rows = discovery(listed["items"], market, dart, details, index, trade)
    if signals is not None and market.get("rows"):
        signals.update({x["code"]: x["tags"] for x in rows})
    active = [x for x in rows if x["tags"]]
    outside = sum(not r["trade"] for r in active)
    evidence = [x for x in rows if x["products"] or x["sales"] or x["overview"]]
    loaded = len(evidence)
    interim = sum(r["document"] in {"분기보고서", "반기보고서"} for r in evidence)
    offers = sum(r["document"] == PROSPECTUS for r in evidence)
    unseen = sum(not r["document"] and not r["status"] for r in rows)
    errors = sum(bool(x["status"]) for x in rows)
    scope = sum(x["growth"] is not None for x in rows)
    payload = (
        json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return (
        STYLE
        + f"""
<section id="discover">
<h2>전 종목 발굴</h2>
<p>상장 목록 {escape(listed["date"])} · {escape(market.get("period", "실적 수집 전"))} 실적 비교 {scope:,}곳 · 최근 공시는 상단 조회 기간 기준</p>
<div class="d-metrics"><div>전체 상장사<b>{len(rows):,}</b></div><div>실적 또는 공시 단서<b>{len(active):,}</b></div><div>그중 품목 후보 밖<b>{outside:,}</b></div><div>사업 내용 발췌<b>{loaded:,}</b></div></div>
<p>사업보고서 {loaded - interim - offers:,}곳 · 분기·반기 보완 {interim:,}곳 · 투자설명서 {offers:,}곳 · 미조회 {unseen:,}곳 · 최근 조회 오류 {errors:,}곳</p>
<button type="button" class="d-both" hidden>실적과 공시 동시 · 기존 품목 후보 밖</button>
<details><summary>발굴 기준과 자료 범위</summary>
<p>종목코드로 전 상장사를 합쳤다. 분기 실적이 없거나 관세청·EU 품목과 연결되지 않아도 검색할 수 있다. 품목 후보는 아래 ‘품목으로 찾은 회사’의 KIND 문구 일치 기준이다. 이 정보는 순서에 영향을 주지 않는다.</p>
<p>전년 동기 대비 영업적자에서 흑자로 바뀌면 흑자 전환이다. 양쪽 모두 흑자일 때 매출 증가율 10% 이상, 영업이익률 상승 2%p 이상이면 동반 개선이다. 성장 가속은 영업흑자이고 매출과 이익률이 전년 동기보다 상승하며 매출 증가율이 직전 분기의 전년 동기 대비 증가율보다 10%p 이상 높아진 경우다.</p>
<p>공급계약은 아래 계약 분석의 비교 가능 건, 시설투자는 정정·철회 표시가 없는 신규시설투자 공시 제목 기준이다. 변경·해지와 실제 매출은 원문에서 별도 확인한다. 실적과 공시가 겹치는 회사, 조건 수, 영업이익 증가액 순으로 업종 내 정렬 후 업종별로 한 곳씩 번갈아 보여준다. 투자 가치 순위가 아니다.</p>
<p>14번은 처음부터 전 종목을 대상으로 한 번에 60개사씩 사업보고서를 우선 확인하고, 필요하면 분기·반기보고서로 보완한다. 정기보고서가 조회되지 않으면 투자설명서에서 발행인의 사업 내용을 찾는다. 투자설명서의 계획은 실적에 반영하지 않는다. 첫 실행 후 일일 수집도 20곳씩 이어 간다. 주요 제품과 매출 절의 일부 문구를 검색한다. 두 절을 확인하지 못하면 사업 개요로 대체한다. 정기보고서 이력에서 가져온 자료는 이후 정정 여부를 확인해야 한다. 고객사, 적용처, 유통, 과거 제품이 섞일 수 있다. 개별 수출이나 신제품 출시를 뜻하지 않는다.</p></details>
{sector_html(rows)}
<div class="d-fields">
<input type="search" aria-label="전 종목 검색" placeholder="회사·코드·업종·제품·계약 검색">
<select aria-label="발굴 조건"><option>전체 상장사</option><option>단서 있음</option><option>실적과 공시 동시</option><option>성장 가속</option><option>업종 확산 기준 충족</option><option>흑자 전환</option><option>동반 개선</option><option>공급계약</option><option>시설투자</option><option>실적 미비교</option><option>사업 내용 발췌</option><option>정기보고서 발췌</option><option>분기·반기 보완</option><option>투자설명서 보완</option><option>사업 내용 미조회</option><option>사업 내용 조회 오류</option></select>
<select aria-label="품목 범위"><option>품목 무관</option><option>기존 품목 후보 밖</option><option>기존 품목 후보</option></select>
<select aria-label="업종 선택"><option value="">모든 업종</option></select>
{attention_view.SELECT}
<button type="button">초기화</button></div>
<p><output aria-live="polite"></output></p>
<div class="scroll d-results"><table><thead><tr><th>회사 · 업종</th><th>발굴 단서 · 공시</th><th>매출 증가율 · 이익률 변화</th><th>제품과 매출 근거</th></tr></thead><tbody></tbody></table></div>
<div class="d-pages"><button type="button">이전</button><span></span><button type="button">다음</button></div>
<noscript>검색하려면 이 보고서를 브라우저에서 열고 JavaScript를 허용하세요.</noscript>
<script type="application/json" id="universe">{payload}</script></section>"""
        + SCRIPT
    )


STYLE = """<style>
#discover .d-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin:15px 0}
#discover .d-metrics div{padding:12px;background:#edf6f5;border-radius:8px;font-size:14px}
#discover .d-metrics b{display:block;font-size:24px;color:#05645e}
#discover .d-fields,#discover .d-pages{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px}
#discover select,#discover input,#discover button{font:inherit;padding:7px;border:1px solid #bdcfd3;border-radius:6px;background:#fff;max-width:100%}
#discover input{flex:1 0 230px}#discover button{cursor:pointer;background:#12394c;color:#fff;padding:6px 15px}
#discover button:disabled{opacity:.4}#discover .d-pages{justify-content:center}
#discover td,#discover td:has(a){white-space:normal;min-width:175px;overflow-wrap:anywhere}
#discover td:last-child{min-width:270px}#discover td>*{display:block;margin-bottom:4px}
#discover td a{display:inline-block;margin-right:10px}#discover td b{color:#05645e}
#discover .scroll{max-height:600px}#discover .breadth .scroll{max-height:300px}#discover .breadth td{min-width:90px}#discover .breadth button{background:#eef6f5;color:#06554e;text-align:left}#discover small{font-size:13px}
</style>"""

SCRIPT = (
    """<script>
(()=>{
const box=document.querySelector('#discover'),pick=s=>box.querySelector(s);
const data=JSON.parse(pick('#universe').textContent),[signal,trade,sector]=box.querySelectorAll('select');
const input=pick('input'),body=pick('.d-results tbody'),[reset,back,next]=box.querySelectorAll('.d-fields button,.d-pages button');
const norm=s=>s.toLowerCase().replace(/\\s+/g,'');
for(const i of [...new Set(data.map(r=>r.industry))].sort((a,b)=>a.localeCompare(b,'ko'))) sector.add(new Option(i,i));
for(const r of data)r.search=norm([r.name,r.code,r.industry,r.kind,r.subject,...r.products,...r.sales,...r.overview,...r.trade].join('|'));
const both=r=>r.tags.some(s=>['공급계약','시설투자'].includes(s)) && r.tags.some(s=>!['공급계약','시설투자'].includes(s));
const extracted=r=>r.products.length+r.sales.length+r.overview.length>0;
""" + attention_view.SCRIPT + """
function match(r){
 if(!activityMatch(r))return false;
 if(trade.selectedIndex===1 && r.trade.length || trade.selectedIndex===2 && !r.trade.length)return false;
 if(sector.value && sector.value!==r.industry)return false;
 switch(signal.value){
 case '전체 상장사':return true;
 case '단서 있음':return !!r.tags.length;
 case '실적과 공시 동시':return both(r);
 case '업종 확산 기준 충족':return r.broad;
 case '실적 미비교':return r.growth===null;
 case '사업 내용 발췌':return extracted(r);
 case '정기보고서 발췌':return extracted(r) && r.document!=='투자설명서';
 case '분기·반기 보완':return ['분기보고서','반기보고서'].includes(r.document);
 case '투자설명서 보완':return r.document==='투자설명서';
 case '사업 내용 미조회':return !r.document && !r.status;
 case '사업 내용 조회 오류':return !!r.status;
 default:return r.tags.includes(signal.value);
 }}
function add(el,tag,txt){const a=document.createElement(tag);a.textContent=txt;el.append(a);return a}
const fmt=(n,d=1)=>(n>0?'+':'')+n.toFixed(d);
let page=0;
function paint(){
 const q=norm(input.value),list=data.filter(r=>match(r)&&r.search.includes(q));
 const pages=Math.max(1,Math.ceil(list.length/25));
 pick('output').textContent=list.length.toLocaleString('ko-KR')+'개사 · 사업 내용 발췌 '+list.filter(extracted).length.toLocaleString('ko-KR')+'곳 · 업종별 교차 표시';
 pick('.d-pages span').textContent=(page+1)+' / '+pages;
 back.disabled=!page;next.disabled=page+1>=pages;
 body.replaceChildren();pick('.d-results').scrollTop=0;
 for(const r of list.slice(25*page,25*page+25)){
  const row=body.insertRow(),a=row.insertCell(),b=row.insertCell(),c=row.insertCell(),d=row.insertCell();
  add(a,'b',r.name);add(a,'small',r.market+' '+r.code);add(a,'small',r.industry);
  activityLine(a,r,false);
  if(r.trade.length)add(a,'small','품목 '+r.trade.join(' · '));
  add(b,'b',r.tags.join(' · ')||'—');
  if(r.subject)add(b,'span',r.subject);
  for(const [label,id] of r.refs)if(/^[0-9]{14}$/.test(id)){
   const link=add(b,'a',label);link.href='"""
    + DART
    + """'+id;link.target='_blank';link.rel='noopener';
  }
  if(r.growth!==null){
    add(c,'b','매출 '+fmt(r.growth)+'%');add(c,'small','직전 분기 '+fmt(r.prev)+'%');add(c,'span','영업이익률 '+fmt(r.delta,2)+'%p');
  }
  if(r.risks.length)add(c,'small',r.risks.join(' · '));
  if(r.kind)add(d,'span','KIND · '+r.kind);
  if(!r.document && !r.status)add(d,'small','DART 사업 내용 미조회');
  if(r.document && r.document!=='사업보고서')add(d,'small',r.document+'로 보완');
  if(r.via_history)add(d,'small','정기보고서 이력 기준');
  if(r.status)add(d,'small',r.status+(r.products.length+r.sales.length+r.overview.length?' · 이전 발췌':''));
  if(r.products.length+r.sales.length+r.overview.length){
   const lines=[...r.products.map(l=>'주요 제품 · '+l),...r.sales.map(l=>'매출 · '+l),...r.overview.map(l=>'사업 개요 · '+l)];
   const detail=add(d,'details','');
   add(detail,'summary',lines.find(l=>norm(l).includes(q))||lines[0]);
   for(const l of lines)add(detail,'small',l);
  }
 }}
function update(){page=0;paint()}
const quick=pick('.d-both');
quick.textContent+=' '+data.filter(r=>!r.trade.length && both(r)).length+'곳 보기';
quick.hidden=false;
quick.onclick=()=>{
 input.value='';sector.value='';trade.selectedIndex=1;signal.value='실적과 공시 동시';
 update();pick('.d-fields').scrollIntoView({block:'start'});
};
activityFilter.onchange=update;
input.oninput=signal.onchange=sector.onchange=trade.onchange=update;
reset.onclick=()=>{input.value='';activityFilter.value='';signal.selectedIndex=trade.selectedIndex=sector.selectedIndex=0;update()};
for(const btn of box.querySelectorAll('.breadth button'))btn.onclick=()=>{
 input.value='';sector.value=btn.textContent;signal.value='업종 확산 기준 충족';trade.selectedIndex=0;
 pick('.breadth').open=false;update();pick('.d-fields').scrollIntoView({block:'start'});
};
back.onclick=()=>{page--;paint()};next.onclick=()=>{page++;paint()};paint();
})();
</script>"""
)
