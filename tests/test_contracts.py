import io
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from radar import contracts as c
from radar.report import contract_dashboard
from radar.store import connect, latest, save

RID = "20261201000001"
DOCUMENT = f'<select id="family"><option value="rcpNo={RID}"><option value="rcpNo=20250101000001"></select>viewDoc("{RID}", "111", "0", "0", "0", "HTML", "");'.encode()


def event(title="단일판매ㆍ공급계약체결", rid=RID):
    return {
        "uid": rid,
        "link": c.BASE + "/dsaf001/main.do?rcpNo=" + rid,
        "title": "시험회사 · " + title,
        "day": "2026-12-01",
        "code": "123456",
    }


def fixture(extra=(), prefix=(), end="2027-12-31", amount="3,000", cancel=False):
    rows = [
        *prefix,
        ["1. 판매ㆍ공급계약 내용", "제품 &lt;abc&gt;"],
        ["2. 계약내역", "해지금액(원)" if cancel else "계약금액 총액(원)", amount],
        ["최근 매출액(원)", "10,000"],
        ["매출액 대비(%)", "30"],
        ["3. 계약상대방", "수요처"],
        ["- 최근 매출액(원)", "987,654"],
        ["5. 계약기간", "시작일", "2026-01-01"],
        ["종료일", end],
        *extra,
    ]
    return "".join(
        "<tr><td>" + "</td><td>".join(row) + "</td></tr>" for row in rows
    ).encode("cp949")


class ContractTests(unittest.TestCase):
    def test_duration(self):
        x = c.parse(fixture(), event())
        self.assertEqual(x["sales"], 10000)
        self.assertEqual(x["days"], 730)
        self.assertEqual(x["scale"], 15)
        self.assertEqual(c.parse(fixture(end="2026-01-10"), event())["scale"], 30)
        self.assertIsNone(
            c.parse(fixture(end="2026-01-10"), event(), date(2026, 12, 1))["scale"]
        )

    def test_kospi(self):
        d = (
            fixture()
            .decode("cp949")
            .replace("계약금액 총액", "계약금액")
            .replace("계약상대방", "계약상대")
            .replace("계약 내용", "계약 구분")
        )
        d += "<tr><td>- 체결계약명</td><td>검사 장비</td></tr>"
        x = c.parse(d.encode(), event())
        self.assertEqual(
            (x["subject"], x["party"], x["amount"]), ("검사 장비", "수요처", 3000)
        )

    def test_conservative(self):
        for f in [
            fixture(amount="-"),
            fixture(end="-"),
            fixture(amount="4,000"),
            fixture([["조건부 계약여부", "해당"]]),
            fixture([["확정 계약금액", "3,001"]]),
        ]:
            self.assertIsNone(c.parse(f, event())["scale"])
        x = c.parse(
            fixture([["확정 계약금액", "2,000"], ["조건부 계약금액", "1,000"]]), event()
        )
        self.assertEqual(x["scale"], 10)

    def test_amend(self):
        x = c.parse(
            fixture(
                prefix=[
                    ["3. 정정사유", "계약변경"],
                    ["계약금액 매출액대비", "2,400 (24%)", "3,000 (30%)"],
                    ["5. 계약기간", "2027.12.01", "2027.12.31"],
                ]
            ),
            event(),
        )
        self.assertEqual((x["tag"], x["delta"], x["moved_days"]), ("정정", 600, 30))
        self.assertIsNone(x["scale"])
        y = c.parse(
            fixture(prefix=[["계약금액", "2,400", "5,000"]]),
            event("[기재정정]공급계약체결"),
        )
        self.assertNotIn("delta", y)
        self.assertTrue(y["conflict"])

    def test_links(self):
        a, b = event(), event("[정정]단일판매ㆍ공급계약해지", "20261201000002")
        docs = [
            dict(a, **c.parse(fixture(), a), family=[]),
            dict(b, **c.parse(fixture(cancel=True), b), family=[RID]),
        ]
        groups = c.summarize([a, b], docs)
        self.assertEqual(len(groups["ranked"]), 0)
        self.assertEqual(len(groups["review"]), 1)
        self.assertEqual(groups["changes"][0]["tag"], "해지·철회")
        text = contract_dashboard([a, b], docs)
        self.assertIn("&lt;abc&gt;", text)
        self.assertNotIn("<abc>", text)

    def test_viewer(self):
        url, fam = c.viewer(DOCUMENT, RID)
        self.assertIn("dcmNo=111", url)
        self.assertEqual(fam, ["20250101000001"])
        with self.assertRaises(ValueError):
            c.viewer(DOCUMENT, "20240101000001")

    def test_cache_and_partial_failure(self):
        with (
            TemporaryDirectory() as d,
            redirect_stdout(io.StringIO()),
            patch("radar.contracts.time.sleep"),
            patch("radar.sources.fetch", side_effect=[DOCUMENT, fixture()]) as f,
        ):
            root = Path(d)
            con = connect(root)
            save(con, "dart", [event()], "first")
            args = (con, root, date(2026, 12, 1), date(2026, 12, 1), "test")
            self.assertEqual(c.collect(*args), (0, 1, 1))
            self.assertEqual(c.collect(*args), (0, 1, 0))
            self.assertEqual(f.call_count, 2)
            save(con, "dart", [event(rid="20261201000003")], "next")
            self.assertEqual(c.collect(*args), (1, 1, 0))
            self.assertEqual(len(latest(con, "contracts")), 1)
            con.close()
