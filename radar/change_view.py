"""Self-contained report panel for DART product comparisons."""

import json

from .business import read
from .changes import THRESHOLD, snapshot
from .financials import DART


def panel(root, signals=None):
    ready, _, rows = snapshot(root)
    out = '<section id="changes"><h2>사업보고서 품목 변화</h2>'
    if not rows:
        return (
            out
            + f"<p>14번 자료 중 {len(ready):,}곳이 비교 대기 중입니다. 15번을 실행하면 기업별로 결산월이 같은 두 해의 사업보고서를 대조합니다.</p></section>"
        )
    market = read(root / "market.json")
    earnings = {r["code"]: r for r in market.get("rows", [])}
    omitted = {r["code"]: r for r in market.get("omitted", [])}
    results = []
    for code, x in rows.items():
        state = (
            "조회 오류"
            if x.get("error")
            else "비교 보류"
            if x.get("skip")
            else "변화 포착"
            if x["changes"]
            else "기준 미충족"
        )
        q = earnings.get(code) or omitted.get(code)
        quarter = None
        if (
            q
            and q.get("name") == x["name"]
            and (not q.get("corp") or q["corp"] == x["corp"])
        ):
            quarter = dict(
                period=market.get("period", ""),
                basis={"CFS": "연결", "OFS": "별도"}.get(q.get("basis"), "전사"),
                revenue=q.get("rev"),
                profit=q.get("op"),
                growth=q.get("growth"),
                delta=q.get("change"),
                risks=q.get("risks", []),
                reason=q.get("reason", ""),
                rid=q.get("rid", ""),
            )
        results.append(
            dict(
                x,
                code=code,
                state=state,
                signals=(signals or {}).get(code),
                quarter=quarter,
            )
        )
    results.sort(key=lambda x: (x["state"] != "변화 포착", x["name"], x["code"]))
    done = sum(x["state"] in {"변화 포착", "기준 미충족"} for x in results)
    hits = sum(x["state"] == "변화 포착" for x in results)
    measured = sum(x.get("measured", False) and not x.get("error") for x in results)
    outside = sum(x["state"] == "변화 포착" and x["signals"] == [] for x in results)
    extra = (
        f"<p>변화 포착 기업 중 <b>{outside}곳</b>은 전 종목 발굴의 실적·공시 단서가 없다. 자료 부족으로 실적을 비교하지 못한 경우도 포함된다.</p>"
        if signals
        else ""
    )
    option = "<option>기존 단서 밖</option>" if signals else ""
    if earnings and signals:
        option += "<option>기존 단서 밖 · 매출과 이익률 상승</option>"
    if earnings:
        option += "<option>변화 포착 · 매출과 이익률 상승</option><option>변화 포착 · 매출 감소</option><option>변화 포착 · 실적 미비교</option>"
    errors = sum(bool(x.get("error")) for x in results)
    payload = (
        json.dumps(results, ensure_ascii=False, separators=(",", ":"))
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    return (
        out
        + f"""
<p>14번 수집 기업 중 {len(ready):,}곳 대상 · 비교 대기 {len(ready) - len(rows):,}곳 · 보류 {len(rows) - done - errors:,}곳 · 조회 오류 {errors:,}곳</p>
<div class="mixstats"><span>품목 비교 <b>{done:,}곳</b></span><span>그중 비중 비교 <b>{measured:,}곳</b></span><span>변화 포착 <b>{hits:,}곳</b></span></div>
{extra}<p>추가 표기는 전년 ‘사업의 내용’에서 같은 문구를 찾지 못한 경우다. 명칭 변경이나 분류 조정도 포함될 수 있다. 비중은 해당 표 안에서 {THRESHOLD}%p 이상 변한 항목을 표시한다.</p>
<details><summary>비교 범위와 해석</summary><p>같은 법인의 결산월이 같은 두 사업보고서에서 주요 제품·서비스 표 한 쌍을 대조한다. 공통 품목이 양쪽에서 각각 절반 이상일 때 비교한다. 표 번호는 해당 절의 단위 표시용 표도 포함한다. 최근 분기 수치는 저장한 전사 실적의 전년 동기 대비 변화이며 특정 제품의 성과로 해석할 수 없다. 양쪽 비중 합계가 각각 99.5~100.5%에 들어와야 비중 변화를 표시한다. 추가 표기의 전년 비중은 0으로 추정하지 않는다.</p><p>일부 표는 특정 부문이나 자회사 기준이다. 신제품 출시, 매출액 증가와 연결 매출 기여는 원문에서 확인해야 한다. 기준 미충족은 비교한 표에서 표시 조건을 충족한 변화가 없다는 뜻이다. 결과는 기존 발굴 순서에 반영하지 않는다.</p></details>
<div class="mixfind"><input type="search" aria-label="품목 변화 검색" placeholder="회사·종목코드·품목 검색"><select aria-label="품목 변화 조건"><option>전체 조회</option><option>변화 포착</option>{option}<option>추가 표기</option><option>비중 상승</option><option>비중 하락</option><option>기준 미충족</option><option>비교 보류</option><option>조회 오류</option></select><output aria-live="polite"></output></div>
<div class="mixlist"></div>
<div class="mixpages"><button>이전</button><span></span><button>다음</button></div>
<script id="mixdata" type="application/json">{payload}</script></section>"""
        + STYLE
        + SCRIPT
    )


STYLE = """<style>
#changes .mixstats,#changes .mixfind,#changes .mixpages{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:14px 0}
#changes .mixstats span{flex:1 1 170px;background:#eef6f5;padding:12px 16px;border-radius:8px;color:#21555a}
#changes .mixstats b{float:right;color:#036157}
#changes :is(button,input,select){font:inherit;padding:6px 11px;border-radius:7px;border:1px solid #c4d5df;max-width:100%}
#changes button{background:#143e50;color:white;cursor:pointer}#changes button:disabled{opacity:.4}
#changes .mixpages{justify-content:center}
#changes article{border-top:1px solid #dce4e9;padding:14px 4px;overflow-wrap:anywhere}
#changes article>div{display:flex;align-items:baseline;flex-wrap:wrap;gap:5px 12px}
#changes article>div b{font-size:17px}#changes article a{font-size:14px}
#changes .mixquarter{background:#edf3f8;padding:6px 10px;border-radius:6px;margin:7px 0;font-size:14px}#changes .mixrow{padding:5px 0}#changes .mixrow b{font-size:14px;color:#005f58}
#changes .mixrow span{font-weight:650}#changes .mixrow em{font-style:normal;color:#694118;font-variant-numeric:tabular-nums}
#changes details p{font-size:14px}#changes small{display:block}
</style>"""
SCRIPT = (
    """<script>
(()=>{
const box=document.querySelector('#changes'),get=q=>box.querySelector(q);
const data=JSON.parse(get('#mixdata').textContent),field=get('input'),filter=get('select'),list=get('.mixlist');
const [back,next]=box.querySelectorAll('button');
const add=(parent,tag,txt='')=>{const a=document.createElement(tag);a.textContent=txt;parent.append(a);return a};
const norm=x=>x.toLowerCase().replace(/\\s+/g,'');
function quarterMatch(r,f){
 if(r.state!=='변화 포착')return false;
 const q=r.quarter;
 if(f==='변화 포착 · 실적 미비교')return q?.growth==null||q.delta==null;
 if(!q)return false;
 if(f==='기존 단서 밖 · 매출과 이익률 상승')return r.signals?.length===0&&q.growth>0&&q.delta>0;
 if(f==='변화 포착 · 매출과 이익률 상승')return q.growth>0&&q.delta>0;
 return f==='변화 포착 · 매출 감소'&&q.growth<0;
}
const percent=x=>x.toLocaleString('ko-KR',{maximumFractionDigits:4});
let page=0;
function render(){
 const q=norm(field.value),f=filter.value;
 const matches=data.filter(r=>(f==='전체 조회'||f===r.state||quarterMatch(r,f)||(f==='기존 단서 밖'&&r.state==='변화 포착'&&r.signals?.length===0)||(!r.error&&r.changes?.some(x=>x.kind===f)))&&norm([r.name,r.code,...(r.current||[]),...(r.prior||[])].join('|')).includes(q));
 const pages=Math.max(1,Math.ceil(matches.length/12));
 get('output').textContent=matches.length.toLocaleString('ko-KR')+'개사';
 back.disabled=!page;next.disabled=page+1>=pages;
 get('.mixpages span').textContent=(page+1)+' / '+pages;
 list.replaceChildren();
 for(const r of matches.slice(page*12,page*12+12)){
  const item=add(list,'article'),head=add(item,'div');
  add(head,'b',r.name);add(head,'small',r.code+' · '+r.state);
  const doc=r.error&&r.failed?.rid?r.failed:r;
  const links=[[doc.prev_body_rid||doc.prev_rid,doc.prev_period],[doc.body_rid||doc.rid,doc.period]];
  if(doc.prev_body_rid&&doc.prev_body_rid!==doc.prev_rid)links.push([doc.prev_rid,doc.prev_period+' 첨부정정']);
  if(doc.body_rid&&doc.body_rid!==doc.rid)links.push([doc.rid,doc.period+' 첨부정정']);
  if(r.quarter?.rid&&r.state==='변화 포착')links.push([r.quarter.rid,r.quarter.period+' 실적']);
  for(const [id,period] of links){
   if(!/^[0-9]{14}$/.test(id))continue;
   const link=add(head,'a',period+' 원문 ↗');link.href='"""
    + DART
    + """'+id;link.target='_blank';link.rel='noopener';
  }
  if(r.signals)add(item,'small','전 종목 발굴 · '+(r.signals.join(' · ')||'실적·공시 단서 없음'));
  if(r.state==='변화 포착'&&r.quarter){
   const y=r.quarter,signed=n=>(n>0?'+':'')+n.toFixed(2);
   const label=y.growth==null||y.delta==null?'실적 미비교 · '+(y.reason||'자료 부족'):'전년 동기 대비 매출 '+signed(y.growth)+'% · 영업이익률 '+signed(y.delta)+'%p';
   const amounts=y.revenue==null||y.profit==null?'':'매출 '+(y.revenue/1e8).toFixed(2)+'억 원 · '+(y.profit<0?'영업손실 ':'영업이익 ')+(Math.abs(y.profit)/1e8).toFixed(2)+'억 원';
   const block=add(item,'div',y.period+' '+y.basis+' · '+(amounts||label));block.className='mixquarter';
   if(amounts)add(block,'small',label);
   if(y.risks.length)add(item,'small','확인할 점 · '+y.risks.join(' · '));
  }
  if(r.error)add(item,'small',r.error+(r.checked?' · 이전 확인 '+r.checked:''));
  if(r.skip)add(item,'small',r.skip);
  if(r.skip||r.error)continue;
  add(item,'small',r.measured?'품목·표 내 비중 비교':'품목명만 비교 · 양쪽 비중 검증 불가');
  if(r.target.context)add(item,'small','당기 표 앞 문구　'+r.target.context);
  for(const x of r.changes){
   const line=add(item,'div');line.className='mixrow';add(line,'b',x.kind);add(line,'span',x.label);
   if(x.delta!=null)add(line,'em',percent(x.before)+'% → '+percent(x.after)+'%　'+(x.delta>0?'+':'')+percent(x.delta)+'%p');
   else if(x.after!=null)add(line,'em','당기 표 내 '+percent(x.after)+'%');
  }
  const more=add(item,'details');add(more,'summary','두 해의 비교 품목 보기');
  for(const [date,t,labels] of [[r.prev_period,r.source,r.prior],[r.period,r.target,r.current]]){
   add(more,'b',date+' · 주요 제품 절 표 '+t.number);add(more,'small',t.context);
   add(more,'p',labels.join(' / '));
  }
 }
}
field.oninput=filter.onchange=()=>{page=0;render()};
for(const [btn,step] of [[back,-1],[next,1]])btn.onclick=()=>{page+=step;render();field.scrollIntoView({block:'start'})};
render();
})();
</script>"""
)
