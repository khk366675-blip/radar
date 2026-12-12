import json
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from radar import customs as c
from radar import research, sources
from radar.report import report


def xml(hs, end, iso="", duplicate=False):
    parts = []
    for m in c.months(end):
        new = m >= "202605"
        parts.append(
            f"<item><year>{m[:4]}.{m[4:]}</year><statCd>{iso}</statCd><hsCd>{hs}</hsCd><expDlr>{2500000 if new else 2000000}</expDlr><expWgt>{110 if new else 100}</expWgt></item>"
        )
    if duplicate:
        parts.append(parts[0])
    return (
        "<response><header><resultCode>00</resultCode></header><items>"
        + "".join(parts)
        + "<item><year>총계</year></item></items></response>"
    ).encode()


def fake(url):
    p = parse_qs(urlsplit(url).query)
    assert p["serviceKey"] == ["PRIVATE/CHECK+"]
    return xml(p["hsSgn"][0], p["endYymm"][0], p.get("cntyCd", [""])[0])


class Tests(unittest.TestCase):
    def test_calendar(self):
        self.assertEqual(c.period(date(2026, 1, 14)), "202511")
        self.assertEqual(c.period(date(2026, 1, 15)), "202512")
        self.assertEqual(c.shift("202601", -1), "202512")

    def test_screen(self):
        data = {}
        for t in ("202610", "202510"):
            data.update(c.parse(xml("330499", t), "330499", t))
        r = c.measure(data, "202610")
        self.assertTrue(r["pick"])
        self.assertAlmostEqual(r["growth"], 25)
        self.assertAlmostEqual(r["weight"], 10)
        self.assertAlmostEqual(r["unit"], 100 * (1.25 / 1.1 - 1))
        self.assertAlmostEqual(r["accel"], 0)
        data["202608"][0] = 1999999
        data["202609"][0] = 3900000
        self.assertFalse(c.measure(data, "202610")["pick"])
        del data["202508"]
        with self.assertRaises(c.Invalid):
            c.measure(data, "202610")

    def test_scope(self):
        for raw in [
            xml("330420", "202610"),
            xml("330499", "202610", "CN"),
            xml("330499", "202610", "US", True),
            b"<error><returnReasonCode>30</returnReasonCode></error>",
        ]:
            with self.assertRaises(c.Invalid):
                c.parse(raw, "330499", "202610", "US")

    @patch("radar.customs.time.sleep")
    @patch("radar.sources.fetch", side_effect=fake)
    def test_run_and_report(self, fetch, sleep):
        with TemporaryDirectory() as d, redirect_stdout(StringIO()):
            root = Path(d)
            args = {
                "folder": root,
                "key": "PRIVATE%2FCHECK%2B",
                "today": date(2026, 12, 12),
                "products": ["330499"],
            }
            r = c.run(**args)
            self.assertEqual(len(r["rows"][0]["countries"]), 3)
            self.assertEqual(r["calls"], 8)
            self.assertEqual(c.run(**args)["calls"], 0)
            self.assertEqual(c.run(**{**args, "today": date(2026, 12, 13)})["calls"], 0)
            self.assertEqual(c.run(**args, refresh=True)["calls"], 8)
            c.put(
                root / "listed.json",
                {
                    "date": "2026-12-12",
                    "items": [
                        {
                            "name": "<script>",
                            "products": "기초 화장품",
                            "code": "000001",
                            "market": "코스피",
                        }
                    ],
                },
            )
            report(root, 7)
            html = (root / "report.html").read_text(encoding="utf-8")
            self.assertIn("미국 +25.0%", html)
            self.assertIn("&lt;script&gt;", html)
            self.assertFalse(
                any(
                    b"PRIVATE" in f.read_bytes() for f in root.rglob("*") if f.is_file()
                )
            )

    @patch("radar.customs.time.sleep")
    @patch("radar.sources.fetch", side_effect=RuntimeError("bad url PRIVATE"))
    def test_stop(self, fetch, sleep):
        with TemporaryDirectory() as d, redirect_stdout(StringIO()):
            r = c.run(Path(d), "PRIVATE")
            self.assertEqual(len(r["errors"]), 35)
            self.assertNotIn("PRIVATE", json.dumps(r))
            self.assertEqual(fetch.call_count, 3)

    def test_links(self):
        raw = "<tr><td>가</td><td>유가</td><td>000111</td><td>업종</td><td>폴리부타디엔</td></tr>"
        items = sources.listings(raw.encode("cp949"))
        self.assertEqual(
            [x[0] for x in research.match(items, ["400219", "400220"])], ["400220"]
        )
        self.assertIn("광학", c.LABELS["903149"])
        self.assertIn("트랜지스터", c.LABELS["854129"])
