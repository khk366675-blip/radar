import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from radar import amounts, annual, changes as c
from test_changes import CODE, CORP, OLD, RID, TODAY, data, filing, page


def rows(*values):
    return "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row)
                   + "</tr>" for row in values)


def terms(year, term, a, b):
    upper = rows(["품목", f"제{term-1}기", f"제{term-1}기", f"제{term}기", f"제{term}기"],
                 ["품목", "매출액", "비율", "매출액", "비율"],
                 ["품목가", b, b, a, a], ["품목나", 100-b, 100-b, 100-a, 100-a],
                 ["합계", 100, 100, 100, 100])
    ref = rows(["사업부문", f"{year}년(당기)", f"{year-1}년(전기)"],
               ["사업부문", "매출액", "매출액"],
               ["가사업", a, b], ["나사업", 100-a, 100-b], ["합계", 100, 100])
    return (page(upper).replace("<table>", "(단위: 천원)<table>"),
            "(단위: 천원)<table>" + ref + "</table>")


def typed(year, a, b):
    return page(rows(
        ["매출유형", "품목", f"{year}년", f"{year}년", f"{year-1}년", f"{year-1}년"],
        ["매출유형", "품목", "금액", "비율", "금액", "비율"],
        ["제품매출", "품목가", a, a, b, b],
        ["제품매출", "품목나", 100-a, 100-a, 100-b, 100-b],
        ["제품매출", "품목다", "-", "-", "-", "-"],
        ["합계", "합계", 100, 100, 100, 100]
    )).replace("<table>", "(단위: 백만원)<table>")


class AnnualColumns(unittest.TestCase):
    def setUp(self):
        self.old = "".join(terms(2024, 11, 10, 5))
        self.main, self.ref = terms(2025, 12, 20, 10)
        self.new = self.main + self.ref

    def test_short_date_requires_explicit_matching_year_and_full_period(self):
        for quote in ("'", "’"):
            text = f"2025년 {quote}25.01.01 ~ {quote}25.12.31"
            self.assertTrue(amounts.annual_period("", text, "2025", 12))
            for other in (text[6:], text.replace("25.01", "24.01"),
                          text.replace("12.31", "06.30"), text + " 반기"):
                self.assertFalse(amounts.annual_period("", other, "2025", 12))
            self.assertFalse(amounts.annual_period("", text, "2025", 3))

    def test_fiscal_term_reverse_and_anchor(self):
        result = c.compare(self.old, self.new, 2025)
        self.assertEqual(result["sales"][0]["delta"], 10000)
        self.assertEqual(result["changes"][0]["delta"], 10)
        self.assertEqual(result["target"]["term_reference"]["columns"][0],
                         dict(term="제11기", year=2024, column=3))

    def test_ambiguous_anchors_fail_closed(self):
        for ref in ("", self.ref*2, self.ref.replace("천원", "억원"),
                    self.ref.replace(">20<", ">21<").replace(">80<", ">79<"),
                    self.ref.replace("2025년", "2023년"),
                    self.ref.replace("당기", "전기"), "상반기" + self.ref,
                    self.ref.replace("매출액", "영업이익")):
            result = c.compare(self.old, self.main + ref, 2025)
            self.assertFalse(result["measured"])
            self.assertNotIn("delta", result["sales"][0])

    def test_paired_dashes_are_not_zero(self):
        result = c.compare(typed(2024, 10, 5), typed(2025, 20, 10), 2025)
        self.assertEqual(result["target"]["sales"]["current"]["omitted"], [5])
        self.assertNotIn("delta", result["sales"][2])
        self.assertIsNone(result["sales"][2]["share_after"])
        self.assertEqual(result["sales"][0]["growth"], 100)
        self.assertEqual(result["changes"][0]["delta"], 10)

    def test_unreconciled_or_non_sales_columns(self):
        new = typed(2025, 20, 10)
        for bad in (new.replace(">80<", ">81<"), new.replace("제품매출", "생산"),
                    new.replace("2025년", "2025년 예상"), new.replace(">-<", "><"),
                    new.replace(">10<", ">11<", 1).replace(">90<", ">89<", 1)):
            result = c.compare(typed(2024, 10, 5), bad, 2025)
            self.assertNotIn("delta", result["sales"][0])

    def test_cached_projection_never_refreshes_dates_or_mixes_receipts(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(c.b.sources, "fetch") as fetch:
            root = Path(folder)
            record = c.compare(terms(2024, 11, 10, 5)[0], self.main, 2025)
            record.update(corp=CORP, annual_routes={"2025.12": annual.XML},
                          checked="2026-01-01", sales_version=2)
            for prefix, rid, body, date in (("", RID, self.new, "2025.12"),
                                            ("prev_", OLD, self.old, "2024.12")):
                record[prefix+"rid"] = record[prefix+"body_rid"] = rid
                record[prefix+"period"] = date
                path = root / "business" / "annual" / CORP / (rid + ".json.gz")
                annual.save_cache(path, [rid, CORP, date, 1], rid, body, annual.XML)
            out = c.review_cached(root, {CODE: record})[CODE]
            self.assertEqual(out["checked"], record["checked"])
            self.assertEqual(out["sales"][0]["growth"], 100)
            self.assertEqual(c.review_cached(root, {CODE: out}), {})
            for mismatch in [dict(error="오류"), dict(body_rid=OLD), dict(prev_period="2024.09")]:
                self.assertEqual(c.review_cached(root, {CODE: dict(record, **mismatch)}), {})
            fetch.assert_not_called()


class AttachmentHistory(unittest.TestCase):
    def setUp(self):
        self.body = filing("20260301000001", "2025.12")
        self.corrected = dict(self.body, rcept_no="20260316000001",
                              report_nm="[기재정정]사업보고서 (2025.12)")
        self.last = dict(filing(RID, "2025.12"), report_nm="[첨부정정]사업보고서 (2025.12)")

    def test_preserve_final_receipt_and_use_corrected_body(self):
        with patch.object(c.b.sources, "fetch", side_effect=[
            data(self.last, filing(OLD, "2024.12")),
            data(self.last, self.body, self.corrected),
        ]) as get:
            pair = c.pair(CODE, CORP, "test", TODAY)
            self.assertIn("last_reprt_at=N", get.call_args.args[0])
            self.assertEqual(pair["rid"], RID)
            self.assertEqual(pair["annual_rid"], self.corrected["rcept_no"])
            self.assertNotIn("prev_annual_rid", pair)

    def test_no_arbitrary_predecessor(self):
        for items in ([self.body], [self.last, self.corrected],
                      [self.last, dict(self.body, corp_code="87654321")],
                      [self.last, dict(self.body, rm="철")],
                      [self.last, self.body, dict(self.corrected, report_nm="사업보고서 (2025.12)")],
                      [self.last, self.body, dict(self.corrected, rcept_no="20260701000002")]):
            h = json.loads(data(*items))
            self.assertIsNone(c.attachment_body(h, CODE, CORP, "2025.12", RID))
        h = dict(json.loads(data(self.last, self.body)), total_page=2)
        self.assertIsNone(c.attachment_body(h, CODE, CORP, "2025.12", RID))
