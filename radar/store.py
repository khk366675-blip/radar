import json
import sqlite3
from pathlib import Path


def connect(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "radar.db")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS observations(
        source TEXT, uid TEXT, version INTEGER, day TEXT, first_seen TEXT, body TEXT,
        PRIMARY KEY(source,uid,version));
    CREATE TABLE IF NOT EXISTS pdf(url TEXT PRIMARY KEY, digest TEXT, characters INTEGER);
    CREATE TABLE IF NOT EXISTS runs(started TEXT, source TEXT, status TEXT, received INTEGER, added INTEGER);
    """)
    return db


def latest(db, src):
    sql = """SELECT a.body FROM observations a WHERE a.source=? AND a.version=(
           SELECT max(b.version) FROM observations b WHERE b.source=a.source AND b.uid=a.uid)
           ORDER BY day DESC, uid"""
    return [json.loads(x[0]) for x in db.execute(sql, (src,))]


def save(db, src, rows, now):
    added = 0
    with db:
        for item in rows:
            body = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)
            old = db.execute(
                "SELECT version,body FROM observations WHERE source=? AND uid=? ORDER BY version DESC LIMIT 1",
                (src, item["uid"]),
            ).fetchone()
            if old and old[1] == body:
                continue
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?,?,?)",
                (src, item["uid"], old[0] + 1 if old else 1, item["day"], now, body),
            )
            added += 1
    return added
