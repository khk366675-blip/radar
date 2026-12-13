"""One finite pass over the saved listing universe, without ranking by signals."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from threading import Event
from urllib.parse import urlencode

from . import annual, business as b, changes, continuity
from .customs import put

BLOCKED = re.compile(r"응답 01[012]|응답 020|HTTP 429")
WIDTH = 5


def updates(root, today):
    """Use the daily local disclosure feed as a trigger, never as the evidence."""
    path = root / "radar.db"
    if not path.is_file():
        return {}
    latest = {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT body FROM observations WHERE source='dart' AND day BETWEEN ? AND ? "
                "AND body LIKE '%사업보고서%'",
                (str(today - timedelta(days=30)), str(today)),
            )
            for body, in rows:
                row = json.loads(body)
                rid = row.get("uid", "")
                if re.fullmatch(r"\d{14}", rid) and re.search(
                        r"사업보고서\(\d{4}\.\d{2}\)", re.sub(r"\s+", "", row["title"])):
                    corp = row.get("corp")
                    latest[corp] = max(latest.get(corp, ""), rid)
    except (sqlite3.Error, KeyError, ValueError, TypeError):
        print("일일 공시 확인 불가 · 저장일 기준으로 진행합니다.")
    return latest


def due(row, today):
    if not row:
        return True
    if row.get("error"):
        # Give the new XML route one chance at pre-automation viewer failures.
        return not row.get("auto_attempt") or row["attempt"] < str(today)
    return row.get("attempt", "") <= str(today - timedelta(days=30))


def plan(items, ids, index, active, notices, today):
    work = []
    for code, name in items.items():
        doc, row = index.get(code, {}), active.get(code, {})
        corp = ids.get(code) or doc.get("corp", "")
        if doc.get("name") != name or doc.get("corp") not in (None, "", corp):
            doc = {}
        notice = notices.get(corp, "")
        seen = max(doc.get("notice", ""), doc.get("listed_rid", doc.get("rid", "")),
                   row.get("rid", ""), row.get("notice", ""))
        changed = bool(doc and notice > seen and notice[:8] >= doc.get("attempt", "").replace("-", ""))
        refresh = changed or due(doc, today)
        upgrade = row and not row.get("error") and (
            (not row.get("skip") and changes.needs_sales_review(row))
            or (row.get("skip") and row.get("retry_version") != changes.RETRY_VERSION)
        )
        compare = bool(doc.get("rid") and not doc.get("error") and (due(row, today) or upgrade))
        if not (refresh or compare):
            continue
        priority = 0 if changed else 1 if doc and not row else 2
        work.append((priority, hashlib.sha256(code.encode()).digest(), code,
                     corp, doc, row, refresh, notice))
    return sorted(work)


def periodic(code, corp, key, today):
    """Share a complete issuer list between the excerpt and comparison stages."""
    if not re.fullmatch(r"\d{8}", corp):
        raise b.Missing("법인코드 미확인")
    params = dict(crtfc_key=key, corp_code=corp, pblntf_ty="A", last_reprt_at="Y",
                  bgn_de=(today - timedelta(days=1100)).strftime("%Y%m%d"),
                  end_de=today.strftime("%Y%m%d"), page_count=100)
    payload = json.loads(b.sources.fetch(b.API + "list.json?" + urlencode(params)))
    b.check_status(payload)
    rows = payload.get("list") or []
    if (payload.get("status") not in ("000", "013")
            or str(payload.get("total_page", 1)) not in {"0", "1"}
            or str(payload.get("total_count", len(rows))) != str(len(rows))
            or (payload.get("status") == "000") != bool(rows)
            or any(r.get("corp_code") != corp or (r.get("stock_code") or "").strip() not in {"", code}
                   or not re.fullmatch(r"\d{14}", r.get("rcept_no", ""))
                   or not params["bgn_de"] <= r["rcept_no"][:8] <= params["end_de"]
                   or "철" in (r.get("rm") or "") for r in rows)):
        raise b.Missing("정기공시 목록 재확인")
    return payload


def process(task, root, name, financial, key, today, prefer, paused):
    _, _, code, corp, old, prior, refresh, notice = task
    doc, row = old, None
    try:
        payload = changes.request_stage("목록", periodic, code, corp, key, today)

        def reader(rid):
            item = next(x for x in payload["list"] if x["rcept_no"] == rid)
            title = re.sub(r"\s+", "", item["report_nm"])
            period = re.search(r"사업보고서\((20\d\d\.(?:0[1-9]|1[0-2]))\)$", title)
            if not period:
                raise b.Missing("결산월 확인 필요")
            if title.startswith(("[첨부정정]", "[첨부추가]")):
                # Never interpret an attachment as the annual body.
                return changes.load_report(rid, corp, period[1])
            return annual.acquire(root, key, rid, corp, period[1], changes.load_report,
                                  True, {}, paused)

        if refresh:
            doc = b.fetch_company(code, corp, key, financial, today, old,
                                  periodic=payload, reader=reader)
            doc = dict(doc, name=name, corp=corp, attempt=str(today), error="",
                       notice=notice, auto_attempt=True)
        if not paused.is_set():
            identity = dict(name=name, corp=corp, anchor=doc["rid"], schema=changes.SCHEMA)
            row = changes.compare_company(root, code, identity,
                                          prior if prior.get("anchor") == doc["rid"] else {},
                                          key, today, prefer, paused, payload)
            row.update(auto_attempt=True, notice=notice)
        error = (row or {}).get("error", "")
    except Exception as exc:
        error = "조회 오류 · " + type(exc).__name__
        if isinstance(exc, b.Missing) or str(exc) == "HTTP 429":
            error = str(exc)
        failure = dict(attempt=str(today), error=error, notice=notice, auto_attempt=True)
        if refresh:
            doc = dict(old, name=name, corp=corp, parser=b.PARSER_VERSION, **failure)
        else:
            row = dict(prior or dict(name=name, corp=corp, anchor=old["rid"],
                                     schema=changes.SCHEMA), **failure)
    if BLOCKED.search(error):
        paused.set()
    return code, doc if refresh else None, row, error


def run(root, limit=None, today=None):
    today = today or datetime.now(b.sources.KST).date()
    key = os.getenv("DART_API_KEY", "").strip()
    items = {x["code"]: x["name"] for x in b.read(root / "listed.json").get("items", [])}
    ids = b.read(root / "finance" / "codes.json").get("mapping", {})
    if not key or not items or not ids:
        print("17번은 2번의 DART 키와 1번의 상장 목록·법인코드가 필요합니다.")
        return 1
    folder = root / "business"
    folder.mkdir(exist_ok=True)
    index = b.read(folder / "index.json")
    _, stored, active = changes.snapshot(root)
    revised = changes.review_cached(root, active)
    if revised:
        stored.update(revised)
        active.update(revised)
        put(folder / "changes.json", stored)
    snapshot = b.read(root / "market.json")
    market = {x["code"]: x for x in snapshot.get("rows", [])}
    quarterly = bool(market and snapshot.get("asof") and snapshot.get("period"))
    queue = plan(items, ids, index, active, updates(root, today), today)
    work = queue[:limit]
    print(f"17 자동 수집 · 상장 {len(items):,}곳 · 사업·연간 대기 {len(queue):,}곳 "
          f"· 이번 대상 {len(work):,}곳 · 저장 원문 재검산 {len(revised)}곳", flush=True)
    prefer, paused = Event(), Event()
    prefer.set()
    clock = time.monotonic()
    stats = dict(started=datetime.now(b.sources.KST).strftime("%Y-%m-%d %H:%M:%S"),
                 planned=len(work), pending=len(queue), attempted=0, errors=0,
                 excerpts=0, comparisons=0, cached=0, state="진행 중")
    path = folder / "auto.json"

    def save():
        stats["elapsed"] = round(time.monotonic() - clock, 1)
        put(path, stats)

    def worker(task):
        time.sleep(0.35)
        code = task[2]
        return process(task, root, items[code], market.get(code, {}), key, today, prefer, paused)

    def checkpoint(results):
        changed = compared = False
        for code, doc, row, error in results:
            if paused.is_set() and (error or row is None):
                # Leave blocked requests eligible for immediate resume.
                continue
            if doc is not None:
                index[code] = doc
                changed = True
                stats["excerpts"] += int(not doc.get("error"))
            if row is not None:
                stored[code] = row
                compared = True
                stats["comparisons"] += int(not error and not row.get("skip"))
                if row.get("annual_routes") is not active.get(code, {}).get("annual_routes"):
                    stats["cached"] += sum("저장본" in v for v in row.get("annual_routes", {}).values())
            stats["attempted"] += 1
            stats["errors"] += int(bool(error))
        if changed:
            put(folder / "index.json", index)
        if compared:
            put(folder / "changes.json", stored)
        save()
        n = stats["attempted"]
        eta = round(stats["elapsed"] * (len(work)-n) / n) if n else 0
        print(f"자동 {n:,}/{len(work):,} · 사업 확인 {stats['excerpts']} · 연간 비교 {stats['comparisons']}"
              f" · 오류 {stats['errors']} · {stats['elapsed']:.0f}초 경과"
              + (f" · 사업·연간 예상 잔여 {eta//60}분 {eta%60}초" if eta and not paused.is_set() else ""),
              flush=True)

    save()
    rc = 0
    try:
        # Drain outstanding quarterly checks even when the full annual pass is long.
        quota = limit or len(items)
        if quarterly:
            rc = continuity.run(root, key, today, quota, paused=paused)
        else:
            print("분기 대조 보류 · 11번의 전 종목 실적이 필요합니다.")
            rc = 2
        with ThreadPoolExecutor(max_workers=WIDTH) as pool:
            for start in range(0, len(work), WIDTH):
                if paused.is_set():
                    break
                batch = work[start:start + WIDTH]
                results = list(pool.map(worker, batch))
                if not paused.is_set() and all(annual.is_transport(r[-1]) for r in results):
                    print("연결 실패 · 3초 후 한 번 재시도합니다.", flush=True)
                    time.sleep(3)
                    results = list(pool.map(worker, batch))
                    if all(annual.is_transport(r[-1]) for r in results):
                        paused.set()
                checkpoint(results)
                # Long passes should expose new quarterly checks before the last issuer.
                end = start + len(batch)
                if quarterly and not paused.is_set() and (end == len(work) or end % 100 == 0):
                    rc = max(rc, continuity.run(root, key, today, quota, paused=paused))
        stats["state"] = ("일시 중단" if paused.is_set() else
                          "일부 미확인" if rc or stats["errors"] else "실행 완료")
    except KeyboardInterrupt:
        stats["state"] = "사용자 중단"
        rc = 2
    except Exception:
        stats["state"] = "실행 오류"
        raise
    finally:
        save()
    if paused.is_set():
        print("통신·인증·요청 제한 · 추가 요청을 멈췄습니다.")
    print(f"17번 {stats['state']} · 사업·연간 미시도 {len(queue)-stats['attempted']:,}곳 "
          "· 17번을 다시 선택하면 저장 기록에서 이어갑니다.")
    return 2 if rc or paused.is_set() or stats["errors"] else 0
