import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from radar import change_view
from radar import changes as c
from radar.report import report

TODAY = date(2026, 12, 12)
CORP = "12345678"
CODE = "0013Z0"
OLD = "20250321000123"
RID = "20260331000123"


def filing(rid, period):
    return dict(
        corp_code=CORP,
        stock_code=CODE,
        rcept_no=rid,
        report_nm=f"사업보고서 ({period})",
    )


def data(*rows):
    return json.dumps(dict(status="000", list=rows)).encode()


def page(body):
    return (
        '<p class="section-2">2. (제조) 주요 제품 및 서비스</p><table>'
        + body
        + '</table><p class="section-2">3. 원재료</p>'
    )


def table(*rows):
    return page(
        "<tr><th>품목</th><th>매출액</th><th>비중</th></tr>"
        + "".join(
            f"<tr><td>{label}</td><td>1,234</td><td>{value}</td></tr>"
            for label, value in rows
        )
    )


def main(rid):
    return (
        f"<title>기업/사업보고서/2025.03.21</title>openCorpInfoNew('{CORP}', ...)"
        + "".join(
            f'node1["{k}"] = "{v}";'
            for k, v in dict(
                text="II. 사업의 내용",
                rcpNo=rid,
                dcmNo="123",
                eleId="10",
                offset="3",
                length="220",
                dtd="dart4.xsd",
            ).items()
        )
    ).encode()


def multiyear(year, a, b, prev_a, prev_b):
    return page(f"""
    <tr><th rowspan='2'>제품명</th><th colspan="2">{year - 1}년</th><th colspan=2>{year}년</th></tr>
    <tr><td>매출액</td><td>비율</td><td>매출액</td><td>비율</td></tr>
    <tr><td>수출제품</td><td>100</td><td>{prev_a}%</td><td>100</td><td>{a}%</td></tr>
    <tr><td>생활용품</td><td>100</td><td>{prev_b}%</td><td>100</td><td>{b}%</td></tr>""")


class TestChanges(unittest.TestCase):
    def test_same_month_corrections_and_issuer(self):
        recent = filing(RID, "2025.12")
        rows = [
            filing(OLD, "2024.12"),
            filing("20260311000555", "2025.12"),
            dict(recent, report_nm="[기재정정]사업보고서 (2025.12)"),
            dict(filing("20260701000000", "2025.12"), corp_code="00000000"),
            dict(filing("20260601000000", "2025.12"), stock_code="000000"),
            filing("20260401000000", "2023.12"),
            filing("20270101000000", "2026.12"),
        ]
        with patch.object(c.b.sources, "fetch", return_value=data(*rows)) as fetch:
            pair = c.pair(CODE, CORP, "X", TODAY)
            self.assertIn("pblntf_detail_ty=A001", fetch.call_args.args[0])
            self.assertEqual((pair["rid"], pair["prev_rid"]), (RID, OLD))
        with patch.object(
            c.b.sources, "fetch", return_value=data(recent, filing(OLD, "2024.09"))
        ):
            with self.assertRaises(c.Skip):
                c.pair(CODE, CORP, "X", TODAY)

    def test_rowspan_and_year_order(self):
        old = multiyear(2024, 40, 60, 50, 50)
        new = multiyear(2025, 43, 57, 40, 60)
        out = c.compare(old, new, 2025)
        self.assertEqual([x["delta"] for x in out["changes"]], [3, -3])
        with self.assertRaisesRegex(c.Skip, "불일치"):
            c.compare(old, multiyear(2025, 43, 57, 35, 65), 2025)
        self.assertEqual(c.grid('<tr><td colspan="999999999">X</td></tr>'), [])

    def test_non_numeric_and_reordered(self):
        old = table(("A-A", "45.1%"), ("양산 장비", "54.9%"))
        for val in ("54.8%", "17.0%", "-", "120%"):
            change = c.compare(old, table(("양산장비", val), ("a a", "45.2%")), 2025)
            self.assertFalse(change["changes"])
            self.assertEqual(change["measured"], val == "54.8%")
        amount = page(
            "<tr><td>품목</td><td>매출액</td></tr><tr><td>지능형장비</td><td>100</td></tr>"
        )
        self.assertFalse(c.compare(amount, amount, 2025)["measured"])

    def test_prior_full_text_and_no_price_table(self):
        old = table(("기존모델", "100%"))
        new = table(("기존모델", "90%"), ("추가모델", "10%"))
        r = c.compare(old, new, 2025)
        self.assertEqual(
            r["changes"][-1], dict(kind="추가 표기", label="추가모델", after=10)
        )
        self.assertEqual(
            len(c.compare(old + "<p>추가 모델을 검토</p>", new, 2025)["changes"]), 1
        )
        with self.assertRaises(c.Skip):
            c.compare(old, new.replace("매출액", "단가"), 2025)
        with self.assertRaises(c.Skip):
            c.compare(old, new.replace("기존모델", "대체품목"), 2025)

    def test_beyond_excerpt_limit(self):
        products = [("표준품" + str(i), "5%") for i in range(20)]
        old = table(*products)
        newer = table(*products[:-1], ("포장솔루션", "5%"))
        self.assertEqual(
            c.compare(old, newer, 2025)["changes"][0]["label"], "포장솔루션"
        )

    def test_no_mutation_resume_refresh_and_error(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, {"DART_API_KEY": "PRIVATE"}),
            patch.object(c.time, "sleep"),
            redirect_stdout(StringIO()),
        ):
            root = Path(folder)
            (root / "business").mkdir()
            index = root / "business" / "index.json"
            name = "업체</script><script>broken"
            c.put(
                root / "listed.json",
                dict(
                    date=str(TODAY),
                    items=[
                        dict(
                            code=CODE,
                            name=name,
                            market="코스닥",
                            industry="업종",
                            products="",
                        )
                    ],
                ),
            )
            c.put(index, {CODE: dict(name=name, corp=CORP, rid=RID)})
            before = index.read_bytes()
            listing = data(filing(OLD, "2024.12"), filing(RID, "2025.12"))
            responses = [
                listing,
                main(OLD),
                table(("기존형", "100%")).encode(),
                main(RID),
                table(("기존형", "60%"), ("센서장비", "40%")).encode(),
                listing,
                RuntimeError("PRIVATE"),
            ]
            with patch.object(c.b.sources, "fetch", side_effect=responses) as get:
                self.assertEqual(c.run(root, 60, TODAY), 0)
                self.assertEqual(c.run(root, 60, TODAY), 0)
                self.assertEqual(get.call_count, 5)
                self.assertEqual(c.run(root, 60, TODAY + timedelta(days=30)), 0)
                self.assertEqual(get.call_count, 6)
                out = change_view.panel(root)
                self.assertIn("추가 표기", out)
                self.assertNotIn("</script><script>broken", out)
                self.assertNotIn("<option>기존 단서 밖</option>", out)
                self.assertIn("중 <b>1곳</b>", change_view.panel(root, {CODE: []}))
                self.assertIn(
                    "중 <b>0곳</b>", change_view.panel(root, {CODE: ["공급계약"]})
                )
                self.assertEqual(c.run(root, 60, TODAY + timedelta(days=60)), 2)
                self.assertEqual(index.read_bytes(), before)
                row = c.snapshot(root)[2][CODE]
                self.assertTrue(row["error"])
                self.assertTrue(row["changes"])
                report(root, 7)
                self.assertNotIn(
                    "PRIVATE",
                    str(row) + (root / "report.html").read_text(encoding="utf8"),
                )
                c.put(index, {CODE: dict(name=name, corp=CORP, rid="20261002000987")})
                self.assertFalse(c.snapshot(root)[2])
