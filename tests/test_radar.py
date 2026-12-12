import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from radar.collect import safe_error
from radar.report import classify, report
from radar.sources import companies, dart, event, kind_list, rss, twse
from radar.store import connect, latest, save
from radar.trade import PARTNERS, V, W, parse_tsv, screen


class RadarTests(unittest.TestCase):
    def test_version(self):
        with tempfile.TemporaryDirectory() as root:
            db = connect(root)
            x = event("A", "2026-12-07", "처음", "https://example.com")
            self.assertEqual(save(db, "test", [x, x], "1"), 1)
            self.assertEqual(save(db, "test", [x], "2"), 0)
            self.assertEqual(save(db, "test", [{**x, "title": "정정"}], "3"), 1)
            self.assertEqual(latest(db, "test")[0]["title"], "정정")
            self.assertEqual(
                db.execute("select count(*) from observations").fetchone()[0], 2
            )
            db.close()

    def test_kind(self):
        row = """<tr><td><img alt='코스닥'><a title="가나다" onclick="companysummary_open('99999')">가나다</a></td>
        <td>2026-12-07</td><td onclick="fnDetailView('123','2')"><a href="/external/가 나.pdf"></a></td></tr>"""
        for codec in ("utf8", "cp949"):
            items = list(kind_list(row.encode(codec)))
            self.assertEqual(len(items), 1)
            self.assertIn("%20", items[0]["link"])
        self.assertEqual(list(kind_list(row.replace("코스닥", "코넥스").encode())), [])

    def test_codes(self):
        def row(code):
            return f"<tr><td>회사</td><td>코스닥</td><td>{code}</td></tr>"

        self.assertEqual(companies(row("0091L0").encode()), {"회사": "0091L0"})
        self.assertFalse(companies((row("001200") + row("0091L0")).encode()))

    def test_tw(self):
        x = {
            "資料年月": "11511",
            "出表日期": "1151211",
            "公司代號": "1212",
            "公司名稱": "X",
            "產業別": "Y",
            "營業收入-當月營收": "111",
            "營業收入-去年當月營收": "0",
        }
        t = next(twse(json.dumps([x]).encode()))
        self.assertEqual(t["month"], "2026-11")
        self.assertIsNone(t["yoy"])

    def test_rss(self):
        data = b"<rss><channel><item><title>Plant closure</title><link>https://example.com/x</link><pubDate>Fri, 11 Dec 2026 19:00:00 +0000</pubDate></item></channel></rss>"
        self.assertEqual(next(rss(data))["day"], "2026-12-12")
        self.assertEqual(
            classify("Postponement of antidumping determination"), "일정·연기"
        )

    @patch("radar.sources.fetch")
    def test_dart_pages(self, m):
        def row(market):
            return {
                "corp_cls": market,
                "corp_name": "회사",
                "stock_code": "123456",
                "corp_code": "99999999",
                "rcept_no": "20261211000001",
                "report_nm": "기재정정",
                "rcept_dt": "20261211",
            }

        m.side_effect = [
            json.dumps({"status": "000", "list": [row(c)], "total_page": 2}).encode()
            for c in ["Y", "N"]
        ]
        items = list(dart(date.today(), date.today(), "dummy"))
        self.assertEqual(len(items), 1)
        self.assertIn("last_reprt_at=N", m.call_args.args[0])
        self.assertNotIn("dummy", str(items))
        m.side_effect = [b'{"status":"013"}']
        self.assertFalse(list(dart(date.today(), date.today(), "dummy")))

    def test_no_secret(self):
        with patch.dict("os.environ", DART_API_KEY="sensitive"):
            self.assertNotIn(
                "sensitive", safe_error(ValueError("sensitive?key=sensitive"))
            )

    def test_trade(self):
        d = {}
        for p in PARTNERS:
            for y in range(2023, 2027):
                d[W, y, p] = (
                    {"123456": [200 if y == 2026 else 100] * 3}
                    if p == "KR"
                    else {"123456": [1000] * 3}
                )
                if y >= 2025:
                    d[V, y, p] = (
                        {"123456": [5e6 if y == 2026 else 3e6] * 3}
                        if p == "KR"
                        else {"123456": [1e8] * 3}
                    )
        self.assertEqual(screen(d, 2026)["candidates"][0]["status"], "2차 통과")
        d[W, 2024, "KR"].clear()
        self.assertEqual(screen(d, 2026)["candidates"][0]["status"], "중량 자료 부족")
        d[V, 2026, "KR"]["123456"][0] = 2.9e6
        self.assertFalse(screen(d, 2026)["candidates"])

    def test_missing(self):
        src = b"h\t2026-07\t2026-08\t2026-09\nM,EU27_2020,KR,400220,1,VALUE_IN_EUROS\t5\t: \t8"
        self.assertFalse(parse_tsv(src, 2026, 3, "KR", V))
        with self.assertRaises(ValueError):
            parse_tsv(src, 2026, 2, "KR", V)

    def test_html(self):
        with tempfile.TemporaryDirectory() as path:
            db = connect(path)
            save(
                db,
                "eu",
                [
                    event(
                        "a",
                        str(date.today()),
                        "plant closure <script>",
                        "https://example.com",
                    )
                ],
                "a",
            )
            db.close()
            report(Path(path), 7)
            self.assertNotIn(
                "<script>", (Path(path) / "report.html").read_text(encoding="utf8")
            )
