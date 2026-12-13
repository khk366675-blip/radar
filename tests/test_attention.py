import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from radar import attention as at, attention_view as view
from radar.customs import put


TODAY = date(2026, 12, 13)
STOCK = dict(code="0012A0", name="예시", market="코스닥")
DAYS = [(TODAY-timedelta(days=i)).strftime("%Y%m%d") for i in range(34, 0, -1)
        if (TODAY-timedelta(days=i)).weekday() < 5]


def quote(value=300_000_000, cap=100_000_000_000, rate=1):
    return ["예시", "코스닥", value, cap, rate, "ABC"]


def response(day, page=1, code="0012A0", count=1, **fields):
    item = dict(basDt=day, itmsNm="예시", srtnCd=code, mrktCtg="KOSDAQ", trPrc="300000000",
                trqu="200", mrktTotAmt="100000000000", fltRt="-.29", isinCd="ABC")
    item.update(fields)
    body = dict(totalCount=count, pageNo=page, items={"item":[item]} if count else "")
    return json.dumps(dict(response=dict(header=dict(resultCode="00"), body=body))).encode()


class Attention(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        put(self.root / "listed.json", dict(items=[STOCK]))
        self.sessions = {day: {STOCK["code"]: quote()} for day in DAYS}
        self.base = [quote() for _ in range(20)]
        self.recent = [quote(150_000_000) for _ in range(5)]

    def test_nonoverlap_median_and_price(self):
        self.base[-1] = quote(4_000_000_000)
        a = at.metrics(STOCK, self.base+self.recent)
        self.assertEqual((a["ratio"], a["state"]), (0.5, at.QUIET))
        self.assertEqual(a["move20"], round((1.01**20-1)*100, 3))
        self.assertEqual(a["normal"], .3)
        self.assertEqual(a["recent"], .15)
        self.assertEqual(at.metrics(STOCK, self.base+[quote(cap=50_000_000_000)]*5)["state"], at.ACTIVE)

    def test_spike_and_thin_are_not_quiet(self):
        self.recent[0] = quote(900_000_000)
        a = at.metrics(STOCK, self.base+self.recent)
        self.assertTrue(a["spike"])
        self.assertEqual(a["state"], at.NORMAL)
        self.assertEqual(at.metrics(STOCK, self.base+[quote(20_000_000)]*5)["state"], at.THIN)

    def test_changed_identity_zero_and_missing(self):
        for bad in [None, quote(0), ["다른기업", *quote()[1:]],
                    ["예시", "코스피", *quote()[2:]], [*quote()[:-1], "DEF"]]:
            a = at.metrics(STOCK, self.base+self.recent[:4]+[bad])
            self.assertEqual(a["state"], at.MISSING)
            self.assertNotIn("ratio", a)
        self.sessions[DAYS[0]] = {}
        self.assertEqual(at.build([STOCK], self.sessions)["rows"][STOCK["code"]]["state"], at.MISSING)
        del self.sessions[DAYS[0]]
        with self.assertRaises(at.Unavailable):
            at.build([STOCK], self.sessions)

    def test_api_pagination_and_duplicate_guard(self):
        day = DAYS[-1]
        with patch.object(at.sources, "fetch", side_effect=[response(day, count=2),
                           response(day, 2, "000001", 2)]), patch.object(at.time, "sleep"):
            rows = at.fetch_day("SECRET", day)
            self.assertEqual(rows["0012A0"][4], -.29)
            self.assertEqual(len(rows), 2)
        for other in (response(day, 2, count=2), response(day, 2, "000002", 3),
                      response(DAYS[-2], 2, "000002", 2)):
            with patch.object(at.sources, "fetch", side_effect=[response(day, count=2), other]), \
                    patch.object(at.time, "sleep"), self.assertRaises(at.Unavailable):
                at.fetch_day("SECRET", day)

    def test_invalid_market_and_zeros(self):
        for field in [dict(fltRt="NaN"), dict(mrktTotAmt=0), dict(trPrc="-2"), dict(trqu=0)]:
            with patch.object(at.sources, "fetch", return_value=response(DAYS[0], **field)):
                self.assertIsNone(at.fetch_day("key", DAYS[0])[STOCK["code"]])
        with patch.object(at.sources, "fetch", return_value=response(DAYS[0], count=0)):
            self.assertFalse(at.fetch_day("key", DAYS[0]))

    def test_resume_no_secret_in_errors_and_no_partial_publish(self):
        calls = []
        def fetch(url):
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["serviceKey"], ["SECRET+"])
            calls.append(params["basDt"][0])
            if len(calls) == 4:
                raise RuntimeError(url)
            return response(calls[-1])
        log = io.StringIO()
        with patch.object(at.sources, "fetch", side_effect=fetch), redirect_stdout(log):
            self.assertEqual(at.run(self.root, "SECRET%2B", TODAY), 2)
            path = self.root / "attention.json"
            self.assertFalse(path.exists())
            self.assertEqual(at.run(self.root, "SECRET%2B", TODAY), 0)
            self.assertEqual(len(calls), 26)
            before = path.read_bytes()
            self.assertEqual(at.run(self.root, "SECRET%2B", TODAY), 0)
            self.assertEqual(len(calls), 26)
            with patch.object(at.sources, "fetch", return_value=b"<xml>SECRET</xml>"):
                self.assertEqual(at.run(self.root, "SECRET", TODAY+timedelta(days=2)), 2)
            self.assertEqual(before, path.read_bytes())
        self.assertNotIn("SECRET", log.getvalue())
        for p in self.root.rglob("*.json"):
            self.assertNotIn("SECRET", p.read_text("utf8"))

    def test_stale_and_unlisted_excluded(self):
        put(self.root / "attention.json", at.build([STOCK], self.sessions))
        self.assertIn('id="activity-data"', view.panel(self.root, TODAY))
        self.assertNotIn('id="activity-data"', view.panel(self.root, TODAY+timedelta(days=10)))
        self.assertNotIn('id="activity-data"', view.panel(self.root, TODAY-timedelta(days=10)))
        put(self.root / "listed.json", dict(items=[dict(STOCK, name="다른기업")]))
        self.assertNotIn('id="activity-data"', view.panel(self.root, TODAY))
