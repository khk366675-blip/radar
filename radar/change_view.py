"""Self-contained report panel for DART product comparisons."""

import json
import re

from .business import read
from . import attention_view, amounts, continuity
from .changes import THRESHOLD, needs_sales_review, review_cached, snapshot
from .financials import DART


def last_run(root):
    try:
        run = read(root / "business" / "changes_last.json")
    except (ValueError, OSError):
        return ""
    fields = ("planned", "attempted", "unseen", "retried", "upgraded",
              "compared", "skipped", "errors", "xml", "cached")
    if not isinstance(run, dict) or not all(type(run.get(k)) is int for k in fields):
        return ""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", str(run.get("started"))):
        return ""
    left = run["planned"] - run["attempted"]
    duration = f' · 연간 {run["elapsed"]:.1f}초' if type(run.get("elapsed")) in (int, float) else ""
    note = ""
    if left:
        why = "5곳 연속 통신 오류로 중단" if run.get("stopped") else "마지막 저장 기준"
        note = f"<strong>{why} · {left}곳 미시도</strong>"
    if type(run.get("reviewed")) is int and run["reviewed"] > 0:
        note += f'<small>기존 저장 원문 {run["reviewed"]}곳 별도 재검산 · 시도 수에서 제외</small>'
    return (
        f'<div class="mixrun"><b>최근 15번 방식 연간 처리 · {run["started"]} KST{duration}</b> {note}'
        f'<p>대상 {run["planned"]}곳 중 {run["attempted"]}곳 시도 · 신규 {run["unseen"]}곳'
        f' · 오류 재시도 {run["retried"]}곳 · 금액 재검토 {run["upgraded"]}곳</p>'
        f'<small>비교 {run["compared"]}곳 · 보류 {run["skipped"]}곳 · 오류 {run["errors"]}곳'
        f'　|　OpenDART XML 수신 {run["xml"]}건 · 원문 저장본 재사용 {run["cached"]}건</small></div>'
    )


def auto_summary(root):
    try:
        run = read(root / "business" / "auto.json")
    except (OSError, ValueError):
        return ""
    fields = ("planned", "pending", "attempted", "excerpts", "comparisons", "cached", "errors")
    if (not isinstance(run, dict) or any(type(run.get(k)) is not int or run[k] < 0 for k in fields)
            or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", str(run.get("started")))
            or not run["attempted"] <= run["planned"] <= run["pending"]
            or run.get("state") not in ("진행 중", "실행 완료", "일부 미확인", "일시 중단", "사용자 중단", "실행 오류")):
        return ""
    left = run["pending"] - run["attempted"]
    state = "마지막 저장 지점" if run["state"] == "진행 중" else run["state"]
    progress = ""
    if run["planned"]:
        progress = (f'<progress aria-label="이번 자동 수집 시도" style="width:100%;accent-color:#157161" '
                    f'value="{run["attempted"]}" max="{run["planned"]}"></progress>')
    return (
        '<div class="mixrun"><b>최근 자동 수집 · ' + state + '</b>'
        f'　{run["started"]} KST{progress}'
        f'<p>사업·연간 {run["attempted"]:,} / {run["planned"]:,}곳 시도 · 미시도 {left:,}곳'
        f' · 오류 {run["errors"]:,}곳</p>'
        f'<small>사업 내용 확인 {run["excerpts"]:,}곳 · 연간 비교 {run["comparisons"]:,}곳'
        f' · 연간 저장본 재사용 {run["cached"]:,}건 · 17번으로 이어서 실행</small></div>'
    )


def panel(root, signals=None):
    ready, _, rows = snapshot(root)
    rows.update(review_cached(root, rows))
    out = '<section id="changes"><h2>사업보고서 품목 변화</h2>'
    automatic = auto_summary(root)
    out += automatic
    if not rows:
        return (
            out
            + f"<p>14번 자료 중 {len(ready):,}곳이 비교 대기 중입니다. 15번을 실행하면 기업별로 결산월이 같은 두 해의 사업보고서를 대조합니다.</p></section>"
        )
    market = read(root / "market.json")
    try:
        history = read(root / "business" / "continuity.json")
    except (ValueError, OSError):
        history = {}
    if not isinstance(history, dict):
        history = {}
    earnings = {r["code"]: r for r in market.get("rows", [])}
    omitted = {r["code"]: r for r in market.get("omitted", [])}
    results = []
    for code, x in rows.items():
        if x.get("sales_version") and needs_sales_review(x):
            # Do not expose stale positive filters while fresh evidence is pending.
            x = dict(x, sales_version=None, sales=[],
                     sales_note="검산 기준 변경 · 15번에서 원문 재검토 예정")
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
                comparable=code in earnings and not q.get("reason"),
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
        follow = None
        if quarter and quarter["comparable"]:
            quarter["pair"] = continuity.company_pair(q, quarter["period"], market.get("asof", ""))
            if continuity.eligible(x, q, market):
                follow = history.get(code)
                if (not isinstance(follow, dict) or follow.get("id") != continuity.identity(x, q)
                        or follow.get("asof") != market.get("asof")):
                    follow = {"pending": True}
                else:
                    follow = continuity.review_cached(root, x, q, follow, market["asof"])
        contrasts = {a["label"]: label for a in x.get("sales", [])
                     if (label := amounts.divergence(x, a))}
        results.append(
            dict(
                x,
                code=code,
                state=state,
                signals=(signals or {}).get(code),
                quarter=quarter, follow=follow, contrasts=contrasts,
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
    compared = [r for r in results if r["state"] in {"변화 포착", "기준 미충족"}]
    pending = sum(not r.get("sales_version") for r in compared)
    latest = max((r.get("attempt", "") for r in results), default="")
    recent = [r for r in results if r.get("attempt") == latest]
    failed = sum(bool(r.get("error")) for r in recent)
    summary = ""
    if len(latest) == 10 and latest.replace("-", "").isdigit():
        summary = (
            f"<p>마지막 시도일 {latest} · 이날 시도한 {len(recent):,}곳 중 오류 {failed:,}곳"
            f" · 이전 날짜에 남은 오류 {errors - failed:,}곳</p>"
        )
    previous = last_run(root)
    if previous and automatic:
        previous = "<details><summary>이전 15번 실행 내역</summary>" + previous + "</details>"
    summary += previous
    revised = sum(bool(r.get("cached_review")) for r in compared)
    if revised:
        summary += f"<p>기존 원문 재검산 결과 {revised}곳 포함 · 접수번호와 최종 조회일 유지</p>"
    checked = [r for r in compared if any("delta" in a for a in r.get("sales", []))]
    count = sum("delta" in a for r in checked for a in r["sales"])
    tracking = [r["follow"] for r in compared if r["follow"]]
    tracked = sum(bool(t.get("items")) for t in tracking)
    covered = sum(len(t.get("items", {})) for t in tracking)
    held = sum(bool(t.get("hold")) for t in tracking)
    failed = sum(bool(t.get("error")) for t in tracking)
    waiting = len(tracking)-tracked-held-failed
    followup = ""
    if tracking:
        rechecked = sum(bool(t.get("cached_review")) for t in tracking)
        action = " · 16번으로 이어서 확인" if waiting or failed else ""
        review = f" · 저장 원문 재검산 {rechecked}곳 포함" if rechecked else ""
        followup = (f'<div class="mixrun"><b>품목별 분기 대조　{tracked}곳 · {covered}품목{action}</b>'
                    f'<small>대상 {len(tracking)}곳 · 보류 {held}곳 · 오류 {failed}곳 · 대기 {waiting}곳{review}</small>'
                    '<p>직전 누적과 최근 단일 분기를 각각 전년 동기와 비교한다. '
                    '전사 두 분기 개선은 두 분기 모두 전년 동기 대비 매출·영업이익률이 상승하고 영업흑자인 경우다.</p></div>')
        if tracked:
            followup += ('<div class="turns quarter-turns" role="group" aria-label="전년 동기 대비 품목 매출 방향"></div>'
                         '<small>직전 누적 → 최근 단일 분기 · 각각 전년 동기 대비 · 전체 검증 품목 기준. '
                         '표시 단위의 오차 범위 안에 있는 증감은 방향 분류에서 제외합니다.</small>')
    payload = (
        json.dumps(results, ensure_ascii=False, separators=(",", ":"))
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    return (
        out
        + f"""
<p>14번 수집 기업 중 {len(ready):,}곳 대상 · 비교 대기 {len(ready) - len(rows):,}곳 · 보류 {len(rows) - done - errors:,}곳 · 조회 오류 {errors:,}곳</p>{summary}
<div class="mixstats"><span>품목 비교 <b>{done:,}곳</b></span><span>그중 비중 비교 <b>{measured:,}곳</b></span><span>변화 포착 <b>{hits:,}곳</b></span></div>
<div class="mixstats"><span>품목 매출액 확인 <b>{len(checked):,}곳 · {count:,}품목</b></span><span>전 품목 금액 미확인 <b>{done - len(checked) - pending:,}곳</b></span><span>금액 재검토 대기 <b>{pending:,}곳</b></span></div>
<div class="mixrun"><b>연간 품목과 표 합계가 반대로 움직인 경우</b>
<div class="turns split-sales" role="group" aria-label="연간 품목과 표 합계 비교"></div>
<small>양년 원표 금액과 합계를 검증한 품목만 표시합니다. 표 합계는 해당 표의 범위이며 전사 매출과 다를 수 있습니다. 표시 정밀도 이내의 증감은 제외합니다.</small></div>
{followup}{extra}<p>추가 표기는 전년 ‘사업의 내용’에서 같은 문구를 찾지 못한 경우다. 명칭 변경이나 분류 조정도 포함될 수 있다. 비중은 해당 표 안에서 {THRESHOLD}%p 이상 변한 항목을 표시한다.</p>
<details><summary>비교 범위와 해석</summary><p>같은 법인의 결산월이 같은 두 사업보고서에서 주요 제품·서비스 표 한 쌍을 대조한다. 공통 품목이 양쪽에서 각각 절반 이상일 때 비교한다. 표 번호는 해당 절의 단위 표시용 표도 포함한다. 최근 분기 수치는 저장한 전사 실적의 전년 동기 대비 변화이며 특정 제품의 성과로 해석할 수 없다. 양쪽 비중 합계가 각각 99.5~100.5%에 들어와야 비중 변화를 표시한다. 추가 표기의 전년 비중은 0으로 추정하지 않는다.</p><p>품목 금액은 연간 표의 원화 매출액을 직접 대조한 결과다. 표 기준은 전년 원문과 당기 표의 전년 합계·품목 금액을 대조했으나 연결·별도 구분이 명시되지 않은 경우다. 분기 전사 실적은 별도 조건으로만 사용한다. 금액 재검토 대기는 15번에서 순차 처리한다. 동반 상승 필터는 같은 품목의 비중 3%p 이상 상승과 금액 증가를 요구한다. 기준 미충족은 비교한 표에서 표시 조건을 충족한 변화가 없다는 뜻이다. 금액 검증 필터는 비중 변화가 기준에 못 미친 품목까지 포함한다. 기수만 있는 표는 같은 사업 내용의 연도별 매출액 열과 세부 행·합계가 모두 일치할 때만 연결한다. 결과는 기존 발굴 순서에 반영하지 않는다.</p></details>
<div class="mixfind"><input type="search" aria-label="품목 변화 검색" placeholder="회사·종목코드·품목 검색"><select aria-label="품목 변화 조건"><option>전체 조회</option><option>변화 포착</option><option>품목 분기 · 검증 전체</option><option>품목 분기 · 감소 후 증가</option><option>품목 분기 · 증가 후 감소</option><option>품목 분기 · 두 기간 증가</option><option>품목 분기 · 두 기간 감소</option><option>품목 분기 · 연간 증가 후 지속</option><option>품목 분기 · 연간 증가 후 최근 감소</option><option>품목 분기 · 지속 및 전사 두 분기 개선</option><option>금액 검증 전체</option><option>금액 검증 · 품목 증가·합계 감소</option><option>금액 검증 · 품목 감소·합계 증가</option><option>금액 검증 · 매출 실적 표 대조</option><option>금액 검증 · 매출 증가</option><option>금액 검증 · 매출 정체 또는 감소</option><option>비중 상승 · 매출 증가</option><option>비중 상승 · 매출 정체 또는 감소</option><option>비중 하락 · 매출 증가</option><option>비중 하락 · 매출 정체 또는 감소</option><option>동반 상승 · 전사 매출·이익률 상승 및 흑자</option><option value="금액 미확인">변화 포착 · 금액 미확인</option><option>금액 재검토 대기</option>{option}<option>추가 표기</option><option>비중 상승</option><option>비중 하락</option><option>기준 미충족</option><option>비교 보류</option><option>조회 오류</option></select>{attention_view.SELECT}<label><input type="checkbox" class="outside"> 기존 단서 밖만</label><output aria-live="polite"></output></div>
<div class="quiet-options"></div>
<div class="mixlist"></div>
<div class="mixpages"><button>이전</button><span></span><button>다음</button></div>
<script id="mixdata" type="application/json">{payload}</script></section>"""
        + STYLE
        + SCRIPT
    )


STYLE = """<style>
#changes .mixfollow{width:100%;padding:9px 12px;border-radius:6px;background:#fff;border:1px solid #d0e2e2;box-sizing:border-box;overflow-wrap:anywhere}
#changes .mixrun{background:#f1f5f8;padding:12px 14px;border-radius:9px;overflow-wrap:anywhere}
#changes .mixrun strong{display:block}
#changes .mixstats,#changes .mixfind,#changes .mixpages{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:14px 0}
#changes .mixstats span{flex:1 1 170px;background:#eef6f5;padding:12px 16px;border-radius:8px;color:#21555a}
#changes .mixstats b{float:right;color:#036157}
#changes :is(button,input,select){font:inherit;padding:6px 11px;border-radius:7px;border:1px solid #c4d5df;max-width:100%}
#changes button{background:#143e50;color:white;cursor:pointer}#changes button:disabled{opacity:.4}
#changes .mixpages{justify-content:center}
#changes .turns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,164px),1fr));gap:8px;margin:12px 0 5px}
#changes .turns button{text-align:left;background:#eaf3f6;color:#153e52;border:1px solid #c4d8df;padding:12px;border-radius:9px;white-space:normal}
#changes .turns button:first-child{background:#e4f5ed;color:#095a42;border-color:#9bceba}
#changes .turns button[aria-pressed=true]{background:#133b50;color:#fff;border-color:#133b50}
#changes .turns button:hover{box-shadow:inset 0 0 0 1px currentColor}
#changes .turns b{display:block;margin:4px 0;font-size:17px}
#changes article{border-top:1px solid #dce4e9;padding:14px 4px;overflow-wrap:anywhere}
#changes article>div{display:flex;align-items:baseline;flex-wrap:wrap;gap:5px 12px}
#changes article>div b{font-size:17px}#changes article a{font-size:14px}
#changes .mixquarter{background:#edf3f8;padding:6px 10px;border-radius:6px;margin:7px 0;font-size:14px}#changes .mixrow{padding:5px 0}#changes .mixrow b{font-size:14px;color:#005f58}
#changes .mixrow span{font-weight:650}#changes .mixrow em{font-style:normal;color:#694118;font-variant-numeric:tabular-nums}
#changes details p{font-size:14px}#changes small{display:block}
#changes .mixrow{margin:9px 0;background:#f6f9fa;border-left:3px solid #9bb0bf;padding:10px 12px;border-radius:4px;font-variant-numeric:tabular-nums}
#changes .mixrow.both{background:#ebf8f3;border-color:#087967}
#changes .mixrow.focus{outline:1px solid #7cb3b2}
#changes .mixrow :is(p,details){width:100%;margin:2px 0;min-width:0}
#changes .mixrow p{font-size:14px;color:#193244}#changes .mixrow summary{font-size:13px}
#changes .mixfind label{font-size:14px}#changes .mixfind input[type=checkbox]{accent-color:#036157}
#changes .mixfind output{font-weight:bold}
@media(max-width:600px){#changes .mixfind :is(select,input[type=search]){width:100%;font-size:14px}#changes article>div>*{max-width:100%;min-width:0}#changes .mixstats{gap:5px}#changes .mixstats span{padding:7px 10px}#changes .mixrow em{font-size:14px}}
</style>"""
SCRIPT = (
    """<script>
(()=>{
const box=document.querySelector('#changes'),get=q=>box.querySelector(q);
const data=JSON.parse(get('#mixdata').textContent),field=get('input'),filter=get('select'),list=get('.mixlist');
const [back,next]=box.querySelectorAll('button');
const add=(parent,tag,txt='')=>{const a=document.createElement(tag);a.textContent=txt;parent.append(a);return a};
const norm=x=>x.toLowerCase().replace(/\\s+/g,'');
""" + attention_view.SCRIPT + """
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
const outside=get('.outside');
if(!data.some(r=>r.signals))outside.parentElement.hidden=true;
const won=x=>(x>0?'+':'')+x.toLocaleString('ko-KR')+'원';
const money=x=>Math.abs(x)>=1e8?percent(x/1e8)+'억 원':x.toLocaleString('ko-KR')+'원';
const amount=(r,x)=>r.sales?.find(a=>a.label===x.label);
const turns=new Map([['감소/증가','감소 후 증가'],['증가/감소','증가 후 감소'],['증가/증가','두 기간 증가'],['감소/감소','두 기간 감소']]);
const turn=t=>turns.get(t.earlier.direction+'/'+t.last.direction);
const shortcuts=[];
function rowMatch(r,x,f){
 const a=amount(r,x);
 if(f.startsWith('품목 분기')){
  const t=r.follow?.items?.[x.label];
  if(!t||a?.delta==null)return false;
  if(f==='품목 분기 · 검증 전체')return true;
  if(f==='품목 분기 · '+turn(t))return true;
  if(f==='품목 분기 · 연간 증가 후 최근 감소')return a.delta>0&&t.last.direction==='감소';
  return t.sustained&&(f==='품목 분기 · 연간 증가 후 지속'||(f==='품목 분기 · 지속 및 전사 두 분기 개선'&&r.quarter?.pair?.sustained));
 }
 if(f==='금액 검증 · 매출 실적 표 대조')return a?.delta!=null&&a.current?.reference_row!=null;
 if(f==='금액 검증 · 품목 증가·합계 감소'||f==='금액 검증 · 품목 감소·합계 증가')return f==='금액 검증 · '+r.contrasts?.[x.label];
 if(f.startsWith('금액 검증'))return a?.delta!=null&&(f==='금액 검증 전체'||f===(a.delta>0?'금액 검증 · 매출 증가':'금액 검증 · 매출 정체 또는 감소'));
 if(f==='금액 미확인')return !!r.sales_version&&a?.delta==null;
 if(f==='동반 상승 · 전사 매출·이익률 상승 및 흑자'){
  const q=r.quarter;
  return x.kind==='비중 상승'&&a?.delta>0&&q?.comparable&&q.growth>0&&q.delta>0&&q.profit>0;
 }
 return x.kind===f||(a?.delta!=null&&f===x.kind+' · 매출 '+(a.delta>0?'증가':'정체 또는 감소'));
}
function salesLine(parent,r,x,focus=false){
 const a=amount(r,x),line=add(parent,'div');
 line.className='mixrow'+(focus?' focus':'')+(x.kind==='비중 상승'&&a?.delta>0?' both':'');
 add(line,'span',x.label);
 const status=!r.sales_version?'금액 재검토 대기':a?.delta==null?'금액 미확인':'매출 '+a.direction;
 add(line,'b',x.kind+' · '+status);
 if(x.delta!=null)add(line,'em',percent(x.before)+'% → '+percent(x.after)+'%　'+(x.delta>0?'+':'')+percent(x.delta)+'%p');
 else if(x.after!=null)add(line,'em','당기 표 내 '+percent(x.after)+'%');
 if(a?.delta!=null){
  const rate=a.growth==null?'증가율 미산출 · 전년 0원 이하':(a.growth>0?'+':'')+percent(a.growth)+'%';
  add(line,'p',r.prev_period+' → '+r.period+'　'+money(a.before)+' → '+money(a.after)+'　'+won(a.delta)+' ('+rate+')');
  if(r.contrasts?.[x.label]){
   const left=r.source.sales.current.total.won,right=r.target.sales.current.total.won;
   add(line,'b',r.contrasts[x.label]);
   add(line,'p','표 합계 '+money(left)+' → '+money(right)+' · 해당 품목 제외 증감 '+won(a.total_delta-a.delta));
  }
  add(line,'small',a.basis+(a.total_delta==null?'':' · 표 합계 증감 '+won(a.total_delta)));
 }else add(line,'small',a?.reason||r.sales_note||(r.sales_version?'전년 동일 품목 미확인':'15번에서 순차 재검토'));
 if(!a)return;
 const follow=r.follow?.items?.[x.label];
 if(follow){
  const part=add(line,'div');part.className='mixfollow';
  const num=r.quarter.period.slice(-1), prior=num==='3'?'상반기':'1분기';
  const name=r.quarter.period.slice(0,4)+'년 ';
  add(part,'b',follow.sustained?'연간 증가 후 두 기간 모두 증가':'품목 매출 전년 동기 대조');
  if(turn(follow))add(part,'small',prior+' → '+num+'분기 단독 · 전년 동기 대비 '+turn(follow));
  for(const [period,v] of [[prior,follow.earlier],[num+'분기 단독',follow.last]]){
   const rate=v.growth==null?'전년 0원 · 증가율 미산출':v.direction==='차이 미확정'?'표시 정밀도 이내':(v.growth>0?'+':'')+percent(v.growth)+'%';
   add(part,'p',name+period+'　'+money(v.before)+' → '+money(v.after)+'　'+rate);
  }
  const d=add(part,'details');add(d,'summary','누적 원표 4건과 단일 분기 계산');
  add(d,'small','각 연도 최근 누적액에서 직전 누적액을 차감 · 전년 동기 → 당기');
  Object.entries(r.follow.links).forEach(([period,rid],i)=>{
   const t=r.follow.tables[i],cell=follow.cells[i];
   const entry=add(d,'small',period+' · 표 '+t.table+' · '+cell.row+'행 '+t.column+'열 · '+t.header+'　'+cell.raw+' '+t.unit+' ');
   if(/^[0-9]{14}$/.test(rid)){
    const link=add(entry,'a','원문 ↗');link.href='https://dart.fss.or.kr/dsaf001/main.do?rcpNo='+rid;link.target='_blank';link.rel='noopener';
   }
   if(t.proof)add(d,'small',t.proof+' · 원표 앞 문구 '+(t.caption||'없음'));
   add(d,'small','표 합계 '+money(t.total)+' · 전사 누적 '+money(t.statement)+' · 차이 '+won(t.total-t.statement));
  });
  add(d,'small','단독 분기 증감 '+won(follow.last.delta)+' · 표시 정밀도 허용 범위 ±'+follow.last.tolerance.toLocaleString('ko-KR')+'원');
 }
 const proof=add(line,'details');add(proof,'summary','원표 금액과 검산 근거');
 for(const [t,p] of [[r.source,a.previous],[r.target,a.current]]){
  if(!p?.path)continue;
  const s=t.sales,c=s.current;
  add(proof,'small',s.year+'년 표 '+t.number+' · '+p.row+'행 · '+p.path.join(' / ')+' · '+(s.scope||'범위 미확인'));
  add(proof,'small',(c?.header||'열 미확인')+'　'+(p.current?.raw||'미기재')+' '+(s.unit||'단위 미확인'));
  const ref=t.term_reference;
  if(ref)add(proof,'small','사업의 내용 표 '+ref.table+' · '+ref.columns.map(v=>v.term+' = '+v.year+'년 '+v.column+'열').join(' / ')+' · 세부 '+ref.details+'행 및 합계 일치');
  if(c?.omitted)add(proof,'small',c.omitted.join(', ')+'행은 금액과 비율 모두 대시 · 나머지 기재액 합계 일치');
  if(c?.total)add(proof,'small','합계 '+c.total.raw+' '+s.unit+' · 세부 합산 오차 '+won(c.gap)+' / 허용 '+won(c.tolerance));
  if(c?.detail_share_sum!=null)add(proof,'small','합계 비율 미기재 · 세부 비중 합 '+percent(c.detail_share_sum)+'%');
  if(s.note)add(proof,'small',s.note);
 }
 const ref4=r.target?.sales?.reference;
 if(ref4&&a.current?.reference_row){
  add(proof,'b','당기 4. 매출 실적 표 '+ref4.table+' · '+a.current.reference_row+'행');
  const cells=[a.current.prior,a.current.reference_current];
  cells.forEach((cell,i)=>add(proof,'small',ref4.headers[i]+' · '+ref4.columns[i]+'열 '+cell.raw+' '+ref4.unit+' · 합계 '+ref4.total_row+'행 '+ref4.totals[i].raw+' '+ref4.unit));
  add(proof,'small',ref4.caption);
  if(ref4.note)add(proof,'small',ref4.note);
 }
 if(!ref4&&a.current?.prior)add(proof,'small','당기 표 전년 열 '+(a.current.prior.raw||'미기재')+' '+r.target.sales.unit);
 if(a.check)add(proof,'small','전년 원문과 차이 '+won(a.check.difference)+' / 허용 '+won(a.check.tolerance));
}
function annualRow(r,a){
 const ok=a.share_before!=null&&a.share_after!=null;
 return r.changes.find(x=>x.label===a.label)||{label:a.label,kind:'연간 비교',before:a.share_before,after:a.share_after,delta:ok?+(a.share_after-a.share_before).toFixed(4):null};
}
let page=0;
function render(){
 const q=norm(field.value),f=filter.value;
 for(const [btn,tag] of shortcuts)btn.setAttribute('aria-pressed',String(f===tag));
 const allSales=f.startsWith('금액 검증')||f.startsWith('품목 분기');
 const candidates=r=>allSales?(r.sales||[]).map(a=>annualRow(r,a)):r.changes;
 const rowFilter=allSales||['비중 상승','비중 하락','추가 표기','금액 미확인'].includes(f)||f.startsWith('비중 ')||f.startsWith('동반 상승');
 const company=r=>norm(r.name+'|'+r.code).includes(q);
 const selected=(r,x)=>rowMatch(r,x,f)&&(company(r)||norm(x.label).includes(q));
 const matches=data.filter(r=>{
  if(!activityMatch(r))return false;
  if(outside.checked&&((!allSales&&r.state!=='변화 포착')||r.signals?.length!==0))return false;
  if(rowFilter)return !r.error&&!r.skip&&candidates(r)?.some(x=>selected(r,x));
  if(!(company(r)||[...(r.current||[]),...(r.prior||[])].some(s=>norm(s).includes(q))))return false;
  return f==='전체 조회'||f===r.state||quarterMatch(r,f)||(f==='기존 단서 밖'&&r.state==='변화 포착'&&r.signals?.length===0)||(f==='금액 재검토 대기'&&!r.error&&!r.skip&&!r.sales_version);
 });
 const pages=Math.max(1,Math.ceil(matches.length/12));
 get('output').textContent=matches.length.toLocaleString('ko-KR')+'개사'+(rowFilter?' · '+matches.reduce((n,r)=>n+candidates(r).filter(x=>selected(r,x)).length,0)+'품목':'');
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
  if(r.quarter?.pair&&(r.state==='변화 포착'||r.follow))links.push([r.quarter.pair.parts[0].rid,r.quarter.pair.parts[0].q+' 실적']);
  if(r.quarter?.rid&&(r.state==='변화 포착'||r.follow))links.push([r.quarter.rid,r.quarter.period+' 실적']);
  for(const [id,period] of links){
   if(!/^[0-9]{14}$/.test(id))continue;
   const link=add(head,'a',period+' 원문 ↗');link.href='"""
    + DART
    + """'+id;link.target='_blank';link.rel='noopener';
  }
  activityLine(item,r,true);
  if(r.signals)add(item,'small','전 종목 발굴 · '+(r.signals.join(' · ')||'실적·공시 단서 없음'));
  if((r.state==='변화 포착'||r.follow)&&r.quarter){
   const y=r.quarter,signed=n=>(n>0?'+':'')+n.toFixed(2);
   const label=y.growth==null||y.delta==null?'실적 미비교 · '+(y.reason||'자료 부족'):'전년 동기 대비 매출 '+signed(y.growth)+'% · 영업이익률 '+signed(y.delta)+'%p';
   const amounts=y.revenue==null||y.profit==null?'':'매출 '+(y.revenue/1e8).toFixed(2)+'억 원 · '+(y.profit<0?'영업손실 ':'영업이익 ')+(Math.abs(y.profit)/1e8).toFixed(2)+'억 원';
   const block=add(item,'div','전사 '+y.period+' '+y.basis+' · '+(amounts||label));block.className='mixquarter';
   if(amounts)add(block,'small',label);
   if(y.pair){
    const prev=y.pair.parts[0];
    add(block,'small','직전 '+prev.q+' 전년 동기 대비 매출 '+signed(prev.growth)+'% · 영업이익률 '+signed(prev.change)+'%p · 영업'+(prev.op>0?'흑자':prev.op<0?'적자':'손익분기'));
    if(y.pair.sustained)add(block,'b','전사 두 분기 연속 개선·흑자');
   }
   if(y.risks?.length)add(item,'small','확인할 점 · '+y.risks.join(' · '));
  }
  if(r.follow&&!r.follow.items)add(item,'small','품목 분기 대조 · '+(r.follow.hold||r.follow.error||'15번 또는 16번에서 순차 확인'));
  const routes=r.error?r.failed_routes:r.annual_routes;
  if(routes&&Object.keys(routes).length)add(item,'small','원문 경로　'+Object.entries(routes).map(([d,v])=>d+' '+v).join(' / '));
  if(r.error)add(item,'small',r.error+(r.checked?' · 이전 확인 '+r.checked:''));
  if(r.skip)add(item,'small',r.skip);
  if(r.skip)continue;
  if(r.error){
   if(r.checked&&r.changes?.length){
    const saved=add(item,'details');add(saved,'summary','이전 결과 · 이번 집계 제외');
    for(const [id,date] of [[r.prev_body_rid||r.prev_rid,r.prev_period],[r.body_rid||r.rid,r.period]]){
     if(!/^[0-9]{14}$/.test(id))continue;
     const link=add(saved,'a',date+' 이전 원문 ↗　');link.href='https://dart.fss.or.kr/dsaf001/main.do?rcpNo='+id;
     link.target='_blank';link.rel='noopener';
    }
    for(const x of r.changes)salesLine(saved,r,x);
   }
   continue;
  }
  add(item,'small',r.measured?'품목·표 내 비중 비교':'양쪽 비중 검증 불가');
  if(r.cached_review)add(item,'small','기존 원문 재검산 · 최종 조회 '+r.checked);
  if(r.changes.some(x=>x.kind==='추가 표기')){
   const gone=r.prior.filter(p=>!r.current.some(t=>norm(t)===norm(p)));
   if(gone.length)add(item,'small','전년 표에만 있는 명칭　'+gone.join(' / ')+' · 명칭 변경 또는 재분류 가능성 확인');
  }
  if(r.sales_note)add(item,'small',r.sales_note);
  if(r.target?.context)add(item,'small','당기 표 앞 문구　'+r.target.context);
  for(const x of candidates(r)){
   if(!rowFilter||selected(r,x))salesLine(item,r,x,rowFilter);
  }
  const more=add(item,'details');add(more,'summary','두 해의 비교 품목 보기');
  for(const [date,t,labels] of [[r.prev_period,r.source,r.prior],[r.period,r.target,r.current]]){
   add(more,'b',date+' · 주요 제품 절 표 '+t.number);add(more,'small',t.context);
   add(more,'p',labels.join(' / '));
  }
  for(const a of r.sales||[]){
   const x=annualRow(r,a);
   if(rowFilter?selected(r,x):r.changes.includes(x))continue;
   salesLine(more,r,x);
  }
 }
}
function buttons(panel,prefix,labels){
 if(!panel)return;
 for(const label of labels){
  const tag=prefix+label;
  let count=0,issuers=0;
  for(const r of data){
   const n=(r.sales||[]).filter(x=>rowMatch(r,x,tag)).length;
   count+=n;if(n)issuers++;
  }
  const b=add(panel,'button',label);
  b.type='button';add(b,'b',issuers+'곳 · '+count+'품목');
  b.onclick=()=>{field.value='';outside.checked=false;filter.value=tag;page=0;render()};
  shortcuts.push([b,tag]);
 }
}
buttons(get('.quarter-turns'),'품목 분기 · ',turns.values());
buttons(get('.split-sales'),'금액 검증 · ',['품목 증가·합계 감소','품목 감소·합계 증가']);
if(activity){
 const target=get('.quiet-options');
 for(const [f,label] of [['금액 검증 · 매출 증가','연간 품목 매출 증가'],['품목 분기 · 감소 후 증가','분기 매출 증가 전환']]){
  const n=data.filter(r=>!r.error&&!r.skip&&quote(r)?.state==='거래 둔화'&&r.sales?.some(a=>rowMatch(r,a,f))).length;
  const btn=add(target,'button',label+' × 거래 둔화 '+n+'곳');
  btn.type='button';btn.className='quiet-pick';
  btn.onclick=()=>{filter.value=f;activityFilter.value='거래 둔화';field.value='';outside.checked=false;page=0;render()};
 }
}
activityFilter.onchange=field.oninput=outside.onchange=filter.onchange=()=>{page=0;render()};
for(const [btn,step] of [[back,-1],[next,1]])btn.onclick=()=>{page+=step;render();field.scrollIntoView({block:'start'})};
render();
})();
</script>"""
)
