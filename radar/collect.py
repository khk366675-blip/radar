import hashlib
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone

from . import contracts
from . import sources as s
from .store import connect, latest, save


def safe_error(e):
    # Never record request URLs or query strings containing credentials.
    msg = str(e) if type(e) in (RuntimeError, ValueError) else type(e).__name__
    return msg.split("?")[0][:80].replace(
        os.environ.get("DART_API_KEY") or "_no_key_", "***"
    )


def collect(root, days, pdf=False):
    today = datetime.now(s.KST).date()
    start = today - timedelta(days - 1)
    now = datetime.now(timezone.utc).isoformat()
    db = connect(root)
    status = {}

    def record(name, state, total=0, new=0):
        status[name] = [state, total, new]
        with db:
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?)", (now, name, state, total, new)
            )
        print(name, state, total, new, flush=True)

    jobs = {
        "kind": lambda: s.kind(start, today),
        "twse": lambda: s.twse(s.fetch(s.TW)),
        **{k: lambda link=url: s.rss(s.fetch(link)) for k, url in s.RSS.items()},
    }

    def notices():
        for j in range(days):
            day = start + timedelta(j)
            if day.weekday() < 5:
                yield from s.federal(day)

    jobs["fed"] = notices
    key = os.environ.get("DART_API_KEY", "").strip()
    if key:
        jobs["dart"] = lambda: s.dart(start, today, key)
    else:
        record("dart", "키 미설정")
    try:
        import json

        listings = s.listings(s.fetch(s.LIST_URL))
        (root / "listed.json").write_text(
            json.dumps({"date": str(today), "items": listings}, ensure_ascii=False),
            encoding="utf-8",
        )
        mapping = {x["name"]: x["code"] for x in listings}
        (root / "stocks.json").write_text(
            json.dumps(mapping, ensure_ascii=False), encoding="utf-8"
        )
        record("list", "정상", len(mapping))
    except Exception as ex:
        record("list", "오류 · " + safe_error(ex))
    for k, fn in jobs.items():
        try:
            rows = list(fn())
            if k == "kind":
                rows = [x for x in rows if str(start) <= x["day"] <= str(today)]
            added = save(db, k, rows, now)
            record(k, "정상", len(rows), added)
        except Exception as ex:
            record(k, "오류 · " + safe_error(ex))
    if status["dart"][0] == "정상":
        try:
            failed, total, added = contracts.collect(db, root, start, today, now)
            record(
                "contracts",
                "정상" if not failed else f"오류 · {failed}건 실패",
                total,
                added,
            )
        except Exception as ex:
            record("contracts", "오류 · " + safe_error(ex))
    if pdf:
        tasks, failed, pending = download_pdfs(db, root, start, today)
        record(
            "pdf",
            "정상" if failed == 0 else f"오류 · {failed}개 실패",
            len(tasks),
            pending,
        )
    db.close()
    return status


def download_pdfs(db, root, start, today):
    tasks = [x for x in latest(db, "kind") if str(start) <= x["day"] <= str(today)]
    folder = root / "pdf"
    folder.mkdir(exist_ok=True)
    pending = failed = 0
    for x in tasks:
        url = x["link"]
        prev = db.execute(
            "SELECT digest,characters FROM pdf WHERE url=?", (url,)
        ).fetchone()
        if (
            prev
            and (folder / (prev[0] + ".pdf")).exists()
            and (prev[1] is not None or not shutil.which("pdftotext"))
        ):
            continue
        try:
            time.sleep(0.35)
            data = s.pdf_bytes(url)
            h = hashlib.sha256(data).hexdigest()
            path = folder / (h + ".pdf")
            if not path.exists():
                path.write_bytes(data)
            n = None
            if shutil.which("pdftotext"):
                try:
                    parsed = subprocess.run(
                        ["pdftotext", "-layout", str(path), "-"],
                        capture_output=True,
                        timeout=25,
                        check=True,
                    )
                    text = parsed.stdout.decode("utf-8", "replace")
                    n = len("".join(text.split()))
                    (folder / (h + ".txt")).write_text(text, encoding="utf-8")
                except subprocess.SubprocessError:
                    pass
            with db:
                db.execute("INSERT OR REPLACE INTO pdf VALUES(?,?,?)", (url, h, n))
            pending += 1
        except Exception as e:
            failed += 1
            print("PDF", x["ir_id"], safe_error(e))
    return tasks, failed, pending
