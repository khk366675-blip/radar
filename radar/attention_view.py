"""Shared, offline activity filters for both discovery panels."""

import json
from collections import Counter
from datetime import datetime
from html import escape

from . import attention as at
from .business import read
from .sources import KST

SELECT = """<select class="activity-filter" aria-label="거래 관심도" hidden>
<option value="">거래 관심도 전체</option><option>거래 둔화</option>
<option>거래 둔화 · 20일 등락률 0% 이하</option><option>거래 확대</option>
<option>중간 범위</option><option>최근 하루 이상 3배</option><option>저유동성</option>
<option>판정 보류</option><option>미수집</option></select>"""


def panel(root, today=None):
    today = today or datetime.now(KST).date()
    start = '<section id="attention"><h2>시장 관심도 · 거래 기준</h2>'
    help_text = ('18번으로 전 종목 시세를 갱신하세요. '
                 '<a href="https://www.data.go.kr/data/15094808/openapi.do" target="_blank" '
                 'rel="noopener">금융위원회 주식시세정보</a> 활용 권한이 필요합니다.')
    try:
        status = read(root / "attention" / "status.json")
        if status.get("error"):
            start += "<p><b>최근 갱신 실패 · 이전 자료 유지</b> " + escape(str(status["error"])) + "</p>"
        data = read(root / "attention.json")
        if not data:
            return start + help_text + "</section>"
        if data["version"] != 1 or data["source"] not in (at.FSC, at.SAMPLE):
            raise ValueError
        days = data["days"]
        if len(days) != at.DAYS or days != sorted(set(days)):
            raise ValueError
        stamps = [datetime.strptime(d, "%Y%m%d").date() for d in days]
        if not at.fresh(days[-1], today):
            return start + f"<p>기준일 {stamps[-1]} · 7일 초과 또는 미래 시세라 판정을 보류합니다.</p>" + help_text + "</section>"
        listed = read(root / "listed.json")["items"]
        rows = {}
        for stock in listed:
            code = stock["code"]
            item = data["rows"].get(code)
            if item and item["name"] == stock["name"] and item["market"] == stock["market"]:
                rows[code] = item
        if not rows:
            raise ValueError
    except (KeyError, OSError, AttributeError, TypeError, ValueError):
        return start + "시세 저장본 또는 상장 목록 확인 필요 · " + help_text + "</section>"
    counts = Counter(x["state"] for x in rows.values())
    counts["미수집"] = len(listed)-len(rows)
    payload = json.dumps(dict(days=days, rows=rows), ensure_ascii=False, separators=(",", ":"),
                         allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    cards = "".join(f'<div>{name}<b>{counts[name]:,}곳</b></div>' for name in
                    (at.QUIET, at.NORMAL, at.ACTIVE, at.THIN, at.MISSING, "미수집"))
    scope = "연간 품목 매출 검증 기업 표본" if data["source"] == at.SAMPLE else "전 종목 수집"
    return start + f"""
<style>
#attention .activity-stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(124px,1fr));gap:8px}}
#attention .activity-stats div{{background:#edf3f7;padding:10px 14px;border-radius:8px}}
#attention .activity-stats b{{display:block;font-size:20px}}
#attention .activity-stats div:first-child,.activity-note.quiet{{background:#e3f5ee;color:#125744}}
.activity-note{{display:block;overflow-wrap:anywhere;background:#f0f4f7;padding:7px 10px;margin:6px 0;border-radius:6px;font-size:13px}}
.activity-note summary{{cursor:pointer}}.activity-note small{{display:block;white-space:normal;font-variant-numeric:tabular-nums}}
.activity-filter[hidden],.quiet-pick[hidden]{{display:none!important}}
#changes .quiet-pick{{margin:5px 6px 5px 0;white-space:normal}}
</style>
<p><b>{stamps[-1]} 기준</b> · {scope} {len(rows):,}곳 / 상장 {len(listed):,}곳 · {data["source"]}</p>
<div class="activity-stats">{cards}</div>
<p>최근 5거래일의 시가총액 대비 거래대금을 직전 20거래일과 비교합니다. <a href="#discover">전 종목 발굴</a>과
<a href="#changes">품목 변화</a>의 검색 조건에 함께 적용할 수 있습니다. 거래 둔화만으로 저평가나 시장 미반영을 판단할 수 없습니다.</p>
<details><summary>기간과 분류 기준 · 시세 출처</summary>
<p>최근 {stamps[20]} ~ {stamps[-1]} / 직전 {stamps[0]} ~ {stamps[19]}. 일별 거래대금 ÷ 당일 시가총액의 중앙값을 기간별로 구합니다.
최근 중앙값이 직전의 0.7배 이하이면 둔화, 2배 이상이면 확대입니다. 최근 하루라도 3배 이상이면 둔화에서 제외합니다.
최근 거래대금 중앙값이 1억 원 미만이면 저유동성으로 먼저 구분합니다. 무거래일·결측·종목 불일치는 보류합니다.</p>
<p>가격 변화는 공표된 일별 등락률을 복리로 연결한 근삿값입니다. 배당을 포함한 수익률이 아닙니다.
최근 거래의 상대적 변화이며 뉴스·증권사 보고서나 공시 직후의 반응을 직접 측정하지 않습니다. 순위에는 반영하지 않습니다.
<a href="https://data.krx.co.kr/" target="_blank" rel="noopener">한국거래소</a> · 개인 리서치용. {help_text}</p></details>
<script type="application/json" id="activity-data">{payload}</script></section>"""


SCRIPT = """
const activityNode=document.querySelector('#activity-data');
const activity=activityNode?.textContent?JSON.parse(activityNode.textContent):null;
const activityFilter=box.querySelector('.activity-filter');
if(activityFilter)activityFilter.hidden=!activity;
function quote(r){
 const q=activity?.rows[r.code];
 return q&&q.name===r.name?q:null;
}
function activityMatch(r){
 const f=activityFilter?.value,q=quote(r);
 if(!activity||!f)return true;
 if(!q)return f==='미수집';
 if(f==='최근 하루 이상 3배')return !!q.spike;
 if(f==='거래 둔화 · 20일 등락률 0% 이하')return q.state==='거래 둔화'&&q.move20<=0;
 return f===q.state;
}
function activityLine(parent,r,details){
 if(!activity)return;
 const q=quote(r);
 if(!q||q.reason){add(parent,'small',q?'거래 판정 보류 · '+q.reason:'거래 관심도 미수집');return}
 const note=add(parent,'details','');note.className='activity-note'+(q.state==='거래 둔화'?' quiet':'');
 const signed=n=>(n>0?'+':'')+n.toFixed(2)+'%';
 add(note,'summary',q.state+' · '+q.ratio.toFixed(2)+'배 · 20일 '+signed(q.move20)+(q.spike?' · 일시 급증 포함':''));
 add(note,'small','시총 대비 일 거래대금 중앙값 '+q.normal.toFixed(4)+'% → '+q.recent.toFixed(4)+'% · 최근 최고 '+q.peak.toFixed(2)+'배');
 add(note,'small','최근 거래대금 중앙값 '+q.cash.toLocaleString('ko-KR')+'원 · 5일 등락률 '+signed(q.move5));
 if(details){
  const raw=add(note,'details','');add(raw,'summary','25거래일 근거 · 거래대금 / 시가총액 / 등락률');
  q.daily.forEach(([cash,cap,pct],i)=>add(raw,'small',activity.days[i]+'　'+cash.toLocaleString('ko-KR')+'원 / '+cap.toLocaleString('ko-KR')+'원 / '+signed(pct)));
 }
}
"""
