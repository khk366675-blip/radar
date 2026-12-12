import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from radar import financial_view as view
from radar import financials as f
from radar import statements as st


def rows(q):
    result = []
    third = q == "2026Q3"
    period = "09.30" if third else "06.30"
    for i, k in enumerate(["매출액", "영업이익(손실)"]):
        v = (
            [[120, 310, 100, 290], [10, 7, -4, -3]]
            if third
            else [[100, 190, 90, 190], [-1, -3, -2, 1]]
        )
        val, y, old, old_y = [str(n * 10**8) for n in v[i]]
        result.append(
            dict(
                reprt_code=f.REPORT[q[-1]],
                bsns_year="2026",
                stock_code="000001",
                sj_div="IS",
                account_nm=k,
                fs_div="CFS",
                rcept_no="20261113000001" if third else "20260813000001",
                currency="KRW",
                thstrm_dt="2026.01.01 ~ 2026." + period,
                frmtrm_dt="2025.01.01 ~ 2025." + period,
                thstrm_amount=val,
                thstrm_add_amount=y,
                frmtrm_amount=old,
                frmtrm_add_amount=old_y,
            )
        )
    return result


def table(cash=False):
    lines = [
        ["연결 현금흐름표" if cash else "연결 포괄손익계산서"],
        ["2026.01.01 부터 2026.09.30 까지"],
        ["2025.01.01 부터 2025.09.30 까지"],
        ["(단위 : 천원)" if cash else "(단위 : 백만원)"],
        ["", "당기", "전기"],
    ]
    if cash:
        lines.append(["영업활동현금흐름", "(40,000)", "1,000"])
    else:
        lines.extend(
            [
                ["3개월", "누적"] * 2,
                ["Ⅰ. 수익 (주4,7)", "12,000", "31,000", "10,000", "29,000"],
                ["영업이익(손실)", "1,000", "700", "(400)", "(300)"],
            ]
        )
    return "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in lines
    )


class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.q = "2026Q3"
        self.cur = f.parse_api(rows(self.q), self.q)
        self.prior = f.parse_api(rows("2026Q2"), "2026Q2")

    def test_public_and_api(self):
        doc = st.parse_table(table() + table(True), self.q, "CFS", self.cur["rid"])
        self.assertEqual(doc, {**self.cur, "cf": -40_000_000})
        x = f.evaluate([doc, self.prior], {})
        self.assertEqual(x["signal"], "흑자 전환")
        self.assertIn("both", view.tags(x))
        self.assertIn("cash", view.tags(x))
        self.assertEqual(x["growth"], 20)
        self.assertFalse(view.mismatch(x, x))

    def test_invalid_period_units(self):
        for source in [
            table().replace("백만원", "USD"),
            table().replace("09.30", "03.31"),
            table().replace("3개월", "분기"),
        ]:
            with self.assertRaises(f.Unavailable):
                st.parse_table(source, self.q, "CFS", "1" * 14)
        for values in [
            dict(currency="USD"),
            dict(frmtrm_dt="2025.12.31"),
            dict(thstrm_add_amount=None),
        ]:
            data = rows(self.q)
            data[0].update(values)
            with self.assertRaises(f.Unavailable):
                f.parse_api(data, self.q)

    def test_mixed(self):
        data = rows(self.q)
        data[0]["fs_div"] = "OFS"
        with self.assertRaises(f.Unavailable):
            f.parse_api(data, self.q)
        for change in [dict(basis="OFS"), dict(y_rev=1), dict(y_op=0)]:
            with self.assertRaises(f.Unavailable):
                f.single(self.cur, {**self.prior, **change})

    def test_quarter_boundaries(self):
        self.assertEqual(f.target(date(2027, 3, 31)), "2026Q3")
        self.assertEqual(f.target(date(2027, 4, 1)), "2026Q4")
        self.assertEqual(f.periods("2027Q1"), ["2027Q1", "2026Q4", "2026Q3"])
        annual = dict(self.cur, q="2026Q4", rid="2" * 14)
        for k in f.FIELDS:
            annual[k] = annual["y_" + k] = self.cur["y_" + k] + 500
        q4 = f.single(annual, self.cur)
        self.assertEqual([q4[k] for k in f.FIELDS], [500] * 4)
        self.assertEqual(q4["subtract"], self.cur["rid"])
        with self.assertRaises(f.Unavailable):
            f.single(annual, None)

    def test_zero_base(self):
        with self.assertRaises(f.Unavailable):
            f.single(dict(self.cur, prev_rev=0), None)
        x = f.evaluate(
            [dict(self.cur, prev_op=0, y_prev_op=self.prior["y_prev_op"]), self.prior],
            {},
        )
        self.assertEqual(x["signal"], "흑자 진입")
        self.assertNotIn("turn", view.tags(x))

    def test_market_cache_and_limits(self):
        today = date(2026, 12, 12)
        archive = io.BytesIO()
        items = [
            dict(name=f"<script>{i}", code=f"{i:06}", market="코스닥")
            for i in range(1, 102)
        ]
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(
                "CORPCODE.xml",
                "<result>"
                + "".join(
                    f"<list><corp_code>00{x['code']}</corp_code><stock_code>{x['code']}</stock_code></list>"
                    for x in items
                )
                + "</result>",
            )
        sizes = []

        def fetch(url):
            if "corpCode.xml" in url:
                return archive.getvalue()
            args = parse_qs(urlsplit(url).query)
            sizes.append(len(args["corp_code"][0].split(",")))
            if sizes[-1] == 1:
                return b'{"status":"013"}'
            data = rows("2026Q3" if args["reprt_code"] == ["11014"] else "2026Q2")
            return json.dumps(dict(status="000", list=data)).encode()

        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(f.sources, "fetch", side_effect=fetch),
            patch("time.sleep"),
            redirect_stdout(io.StringIO()),
        ):
            root = Path(d)
            f.put(root / "listed.json", dict(date=str(today), items=items))
            result = f.market(root, "SECRET", self.q, today)
            self.assertEqual(result["counts"], {"흑자 전환": 1})
            self.assertEqual(len(result["omitted"]), 100)
            self.assertEqual(result, f.market(root, "SECRET", self.q, today))
            self.assertEqual(sizes, [100, 1, 100, 1])
            self.assertIn("&lt;script&gt;1", view.render_finance(root))
            with (
                patch.dict(os.environ, {"DART_API_KEY": "SECRET"}),
                patch.object(
                    f.sources, "fetch", side_effect=RuntimeError("?crtfc_key=SECRET")
                ),
            ):
                self.assertEqual(f.run(root, "market", 7, self.q, refresh=True), 2)
            self.assertIn("이전 결과 표시", view.render_finance(root))
            self.assertNotIn(
                "SECRET",
                "".join(p.read_text(encoding="utf8") for p in root.rglob("*.json")),
            )

    def test_expansion(self):
        x = f.evaluate(
            [
                dict(
                    self.cur,
                    prev_op=100000000,
                    y_prev_op=self.prior["y_prev_op"] + 100000000,
                ),
                self.prior,
            ],
            {},
        )
        self.assertIn("expand", view.tags(x))

    def test_no_data_or_unexpected_page(self):
        with patch.object(
            f.sources, "fetch", return_value="해당하는 내용이 없습니다.".encode()
        ):
            self.assertIsNone(st.document("00000001", self.q, 0))
        with patch.object(f.sources, "fetch", return_value=b"<html>error</html>"):
            with self.assertRaises(f.Unavailable):
                st.document("00000001", self.q, 0)
