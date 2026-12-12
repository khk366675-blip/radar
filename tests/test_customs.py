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


def detailed(url):
    """Two distinct HSK10 subheadings each month. Grand total at either end."""
    p = parse_qs(urlsplit(url).query)
    hs, end = p["hsSgn"][0], p["endYymm"][0]
    country = p.get("cntyCd", [""])[0]
    tag = "hsCd" if country else "hsCode"
    rows = []
    for month in c.months(end):
        for code, usd, weight in [("0001", "2,000,000", 50), ("0002", "1,000,000", 60)]:
            rows.append(
                f"<item><year>{month[:4]}.{month[4:]}</year><statCd>{country}</statCd><{tag}>{hs}{code}</{tag}><expDlr>{usd}</expDlr><expWgt>{weight}</expWgt></item>"
            )
    total = f"<item><year>총계</year><{tag}>-</{tag}><expDlr>18000000</expDlr><expWgt>660</expWgt></item>"
    rows.insert(0 if country else len(rows), total)
    return (
        "<response><header><resultCode>00</resultCode></header><items>"
        + "".join(rows)
        + "</items></response>"
    ).encode()


class HSKTests(unittest.TestCase):
    def test_aggregation_and_country(self):
        for iso in ("", "CN"):
            raw = detailed(
                f"https://example.org/?hsSgn=010619&endYymm=202610&cntyCd={iso}"
            )
            self.assertEqual(
                c.parse(raw, "010619", "202610", iso),
                {m: [3000000, 110] for m in c.months("202610")},
            )
            with self.assertRaises(c.Invalid):
                c.parse(raw, "010619", "202610", "US")

    def test_bad_details(self):
        raw = detailed("https://example.org/?hsSgn=847330&endYymm=202610")
        for bad in [
            b"8473300001",
            b"847330",
            b"8473310002",
            b"84733001",
            b"84733000XY",
        ]:
            with self.subTest(code=bad), self.assertRaises(c.Invalid):
                c.parse(raw.replace(b"8473300002", bad, 1), "847330", "202610")

    @patch("radar.customs.time.sleep")
    def test_bad_products_do_not_open_circuit(self, sleep):
        def some_bad(url):
            if any(hs in url for hs in list(c.LABELS)[:3]):
                return xml("000000", "202610")
            return detailed(url)

        with TemporaryDirectory() as d, redirect_stdout(StringIO()):
            root = Path(d)
            args = (root, "PRIVATE", date(2026, 12, 12))
            with patch("radar.sources.fetch", side_effect=some_bad):
                result = c.run(*args)
            self.assertEqual(len(result["rows"]), 32)
            self.assertEqual((result["skipped"], result["calls"]), (0, 67))
            with patch("radar.sources.fetch", side_effect=detailed):
                fixed = c.run(*args)
            self.assertEqual(
                (len(fixed["rows"]), fixed["calls"], fixed["cached"]), (35, 6, 32)
            )
            self.assertEqual(fixed["errors"], {})
            self.assertEqual(fixed["detail_rows"], 72)
            self.assertEqual(fixed["rows"][0]["usd"], 9000000)
            self.assertEqual(fixed["rows"][0]["kg"], 330)
            report(root, 7)
            self.assertIn(
                "관세청 품목 비교 35/35개",
                (root / "report.html").read_text(encoding="utf8"),
            )

    @patch("radar.customs.time.sleep")
    def test_country_failure_is_isolated(self, sleep):
        def only_world(url):
            if "cntyCd=" in url:
                return b"<error><returnReasonCode>30</returnReasonCode></error>"
            return fake(url)

        with (
            TemporaryDirectory() as d,
            redirect_stdout(StringIO()),
            patch("radar.sources.fetch", side_effect=only_world),
        ):
            result = c.run(Path(d), "PRIVATE/CHECK+", date(2026, 12, 12))
            self.assertEqual(len(result["rows"]), 35)
            self.assertEqual(result["skipped"], 12)
            self.assertEqual(result["calls"], 73)
            self.assertEqual(len(result["errors"]), 15)
            self.assertIn("국가별 누락 15건", c.summary_text(result))

    @patch("radar.customs.time.sleep")
    def test_customs_only(self, sleep):
        from radar import __main__ as cli

        with (
            TemporaryDirectory() as d,
            redirect_stdout(StringIO()),
            patch("radar.sources.fetch", side_effect=detailed) as fetch,
            patch.object(cli.keys, "configure", return_value="PRIVATE"),
            patch.object(cli, "collect") as collect,
            patch.object(cli.financials, "run") as market,
            patch("sys.argv", ["radar", "customs", "--data", d]),
        ):
            self.assertEqual(cli.main(), 0)
            self.assertEqual(fetch.call_count, 70)
            collect.assert_not_called()
            market.assert_not_called()
            self.assertTrue((Path(d) / "report.html").is_file())
            self.assertNotIn(
                "PRIVATE", (Path(d) / "report.html").read_text(encoding="utf8")
            )

    @patch("radar.customs.time.sleep")
    def test_daily_runs_other_sources_during_customs_outage(self, sleep):
        from radar import __main__ as cli

        with (
            TemporaryDirectory() as d,
            redirect_stdout(StringIO()),
            patch("radar.sources.fetch", side_effect=RuntimeError("secret")),
            patch.object(cli.keys, "configure", return_value="PRIVATE"),
            patch.object(
                cli, "collect", return_value={"dart": ["정상", 2565, 0]}
            ) as collect,
            patch.object(cli.financials, "run", return_value=0) as market,
            patch("sys.argv", ["radar", "daily", "--data", d]),
        ):
            self.assertEqual(cli.main(), 2)
            collect.assert_called_once()
            market.assert_called_once()
            doc = (Path(d) / "report.html").read_text(encoding="utf8")
            self.assertIn("미조회 32건", doc)
            self.assertNotIn("secret", doc)
