import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from radar import changes as c, change_view
from test_changes import CORP, OLD, RID, TODAY, page


def annual(year, sales, total, share, unit="백만원", basis="연결", other=None):
    if other is None:
        other = total - sales
    return page(f"""
    <tr><th colspan="3">{basis} (단위 : {unit})</th></tr>
    <tr><th rowspan="2">품목</th><th colspan="2">{year}년</th></tr>
    <tr><th>매출액</th><th>비중</th></tr>
    <tr><td>주력제품</td><td>{sales}</td><td>{share}%</td></tr>
    <tr><td>일반제품</td><td>{other}</td><td>{100-share}%</td></tr>
    <tr><td>합계</td><td>{total}</td><td>100%</td></tr>""")


def multiple(a=100, b=900):
    return page(f"""
    <tr><th rowspan="2">품목</th><th colspan="2">2024년</th><th colspan="2">2025년</th></tr>
    <tr><td>매출액</td><td>비율</td><td>매출액</td><td>비율</td></tr>
    <tr><td>주력제품</td><td>{a}</td><td>10%</td><td>90</td><td>15%</td></tr>
    <tr><td>일반제품</td><td>{b}</td><td>90%</td><td>510</td><td>85%</td></tr>
    <tr><td>합계</td><td>{a+b}</td><td>100%</td><td>600</td><td>100%</td></tr>
    """).replace("<table>", "연결<table><tr><td>단위 : 백만원</td></tr></table><table>")


class AmountTests(unittest.TestCase):
    def setUp(self):
        self.old = annual(2024, 100, 1000, 10)
        self.new = annual(2025, 90, 600, 15)

    def test_share_and_money_are_independent(self):
        for value, total, share, pp, growth in [
            (90, 600, 15, 5, -10), (150, 2500, 6, -4, 50),
            (180, 1200, 15, 5, 80), (100, 500, 20, 10, 0),
        ]:
            r = c.compare(self.old, annual(2025, value, total, share), 2025)
            self.assertEqual(r["changes"][0]["delta"], pp)
            a = r["sales"][0]
            self.assertEqual(a["growth"], growth)
            self.assertEqual(a["delta"], (value-100)*10**6)
            self.assertEqual(a["total_delta"], (total-1000)*10**6)
            self.assertEqual(a["current"]["current"]["raw"], str(value))
        self.assertEqual(a["direction"], "정체")

    def test_units_and_combined(self):
        for unit, x in [("원", 100000000), ("천원", 100000), ("억원", 1)]:
            old = annual(2024, x, x*10, 10, unit)
            if unit == "억원":
                # 1억 rounded to whole 억 cannot distinguish a 1천만원 move.
                self.assertIn("반올림", c.compare(old, self.new, 2025)["sales"][0]["reason"])
                old = old.replace(">1<", ">1.00<")
            self.assertEqual(c.compare(old, self.new, 2025)["sales"][0]["growth"], -10)
        def combined(year, a, b, share):
            return page(f"""
            <tr><th>제품명</th><th>{year}년</th></tr>
            <tr><td>센서장비</td><td>{a:,} ({share}%)</td></tr>
            <tr><td>기타</td><td>{b:,} ({100-share}%)</td></tr>
            <tr><td>합계</td><td>{a+b:,} (100%)</td></tr>"""
            ).replace("<table>", "연결 매출 현황 (단위: 천원)<table>")
        result = c.compare(combined(2024, 1000, 1000, 50), combined(2025, 1800, 200, 90), 2025)
        self.assertEqual(result["sales"][0]["after"], 1800000)
        self.assertEqual(result["changes"][0]["delta"], 40)

    def test_annual_restatement_and_reverse_header(self):
        r = c.compare(self.old, multiple(), 2025)
        self.assertEqual(r["target"]["number"], 2)
        self.assertEqual(r["sales"][0]["growth"], -10)
        self.assertEqual(r["sales"][0]["check"]["difference"], 0)
        for after in (multiple(101, 899), multiple(101, 900)):
            r = c.compare(self.old, after, 2025)
            self.assertIn("전년", r["sales"][0]["reason"])
            self.assertEqual(r["changes"][0]["delta"], 5)
        old = annual(2024, 100300, 1000000, 10, "천원")
        a = c.compare(old, multiple(), 2025)["sales"][0]
        self.assertEqual(a["check"]["tolerance"], 500500)
        self.assertNotIn("reason", a)

    def test_bad_evidence_does_not_erase_share(self):
        for after in [
            self.new.replace("백만원", "불명"), self.new.replace("백만원", "백만원, USD"),
            self.new.replace("연결", "별도"), self.new.replace("연결", "신규사업부"),
            self.new.replace("연결", "연결 범위 변경"), self.new.replace("510", "5110"),
            self.new.replace(">90<", ">-<"), self.new.replace(">90<", "><"),
            self.new.replace("2025년", "2025년 반기"),
        ]:
            r = c.compare(self.old, after, 2025)
            self.assertEqual(r["changes"][0]["delta"], 5)
            self.assertTrue(r["sales"][0]["reason"])
        for bad in ["판매량", "수주액", "단가", "원재료"]:
            try:
                r = c.compare(self.old, self.new.replace("매출액", bad), 2025)
            except c.Skip:
                continue
            self.assertTrue(r["sales"][0].get("reason"))

    def test_explicit_zero_negative_duplicate_and_missing_share(self):
        for val in (0, -10):
            row = c.compare(annual(2024, val, 1000, 0), self.new, 2025)["sales"][0]
            self.assertIsNone(row["growth"])
            self.assertEqual(row["delta"], (90-val)*10**6)
        r = c.compare(self.old, self.new.replace("일반제품", "주력제품"), 2025)
        self.assertIn("중복", r["sales"][0]["reason"])
        r = c.compare(self.old, self.new.replace("15%", "-"), 2025)
        self.assertFalse(r["measured"])
        self.assertEqual(r["sales"][0]["growth"], -10)

    def test_subtotal_and_segment_paths(self):
        sub = "<tr><td>소계</td><td>90</td><td>15%</td></tr>"
        new = self.new.replace("<tr><td>합계", sub+"<tr><td>합계")
        self.assertEqual(c.compare(self.old, new, 2025)["sales"][0]["growth"], -10)
        def segment(s, name):
            return s.replace('colspan="3"', 'colspan="4"').replace(
                '<th rowspan="2">품목', '<th rowspan="2">사업부문</th><th rowspan="2">품목'
            ).replace("<tr><td>", f"<tr><td>{name}</td><td>")
        r = c.compare(segment(self.old, "가공"), segment(self.new, "조립"), 2025)
        self.assertIn("경로", r["sales"][0]["reason"])

    def test_rounding_and_precision(self):
        old = annual(2024, 100100, 1000000, 10, "천원")
        row = c.compare(old, annual(2025, 100, 1000, 10), 2025)["sales"][0]
        self.assertIn("반올림", row["reason"])
        self.assertNotIn("direction", row)
        new = self.new.replace(">90<", ">120<").replace(">510<", ">480<")
        r = c.compare(self.old, new, 2025)
        self.assertIn("비중·금액", r["sales"][0]["reason"])
        self.assertTrue(r["measured"])

    def test_three_level_header_and_reversed_metrics(self):
        new = multiple().replace('rowspan="2"', 'rowspan="3"').replace(
            "<tr><td>매출액", '<tr><td colspan="2">제9기</td><td colspan="2">제10기</td></tr><tr><td>매출액'
        )
        r = c.compare(self.old, new, 2025)
        self.assertIn("제10기", r["target"]["sales"]["current"]["header"])
        self.assertEqual(r["sales"][0]["growth"], -10)
        reverse = self.new.replace(
            '<th colspan="2">2025년</th>', '<th>매출액</th><th>비율</th>'
        ).replace('<th>매출액</th><th>비중</th>', '<th>2025년</th><th>2025년</th>')
        r = c.compare(self.old, reverse, 2025)
        self.assertEqual(r["sales"][0]["growth"], -10)
        self.assertTrue(r["measured"])

    def test_period_ranges_and_sales_type(self):
        def form(year, end="12.31"):
            return page("""
            <tr><td>매출 유형</td><td>품목</td><td>매출액</td><td>매출비중</td></tr>
            <tr><td>제품</td><td>기계장치</td><td>10</td><td>100%</td></tr>
            <tr><td>합계</td><td></td><td>10</td><td>100%</td></tr>
            """).replace("<table>", f"연결 [{year}.01.01 ~ {year}.{end}] (단위: 원)<table>")
        r = c.compare(form(2024), form(2025), 2025)
        self.assertEqual(r["sales"][0]["direction"], "정체")
        for month, end in [(12, "09.30"), (6, "12.31")]:
            r = c.compare(form(2024), form(2025, end), 2025, month)
            self.assertIn("기간", r["sales"][0]["reason"])
        r = c.compare(self.old, self.new.replace("<table>", "가격대 10 ~ 30% <table>"), 2025)
        self.assertNotEqual(r["target"]["sales"]["reason"], "연간 기간 미확인")

    def test_combined_without_total_percentage(self):
        def form(year, other=60, total="100"):
            return page(f"""
            <tr><td>품목</td><td>{year}년 매출액(비율)</td></tr>
            <tr><td>솔루션</td><td>40(40%)</td></tr>
            <tr><td>기타</td><td>60({other}%)</td></tr>
            <tr><td>매출 합계</td><td>{total}</td></tr>
            """).replace("<table>", "(단위: 천원)<table>").replace(
                "</table>", "</table>(*) 연결재무제표 기준입니다. (1) 제품 설명"
            )
        r = c.compare(form(2024), form(2025), 2025)
        self.assertEqual(r["sales"][0]["after"], 40000)
        self.assertEqual(r["target"]["sales"]["scope"], "연결")
        for invalid in (form(2025, 55), form(2025, total="90"), form(2025, total="100(95%)")):
            self.assertIn("reason", c.compare(form(2024), invalid, 2025)["sales"][0])

    def test_recognition_notes_and_existing_cache(self):
        old = self.old.replace("</table>", "</table>주) 유상사급 상계처리 전 기준")
        r = c.compare(old, self.new, 2025)
        self.assertIn("주석", r["sales"][0]["reason"])
        self.assertTrue(r["measured"])
        self.assertFalse(c.needs_sales_review(r))
        self.assertTrue(c.needs_sales_review(dict(r, sales_version=1)))
        plain = dict(c.compare(self.old, self.new, 2025), sales_version=1)
        self.assertFalse(c.needs_sales_review(plain))
        self.assertTrue(c.needs_sales_review({}))

    def test_panel_splits_dates_without_counting_old_errors_as_new(self):
        rows = {
            "001001": dict(error="연결 실패", name="이전", attempt="2026-12-12"),
            "001002": dict(error="연결 실패", name="신규", attempt="2026-12-13"),
            "001003": dict(skip="보류", name="보류", attempt="2026-12-13"),
        }
        with tempfile.TemporaryDirectory() as folder, patch.object(
            change_view, "snapshot", return_value=(rows, rows, rows)
        ):
            out = change_view.panel(Path(folder))
            self.assertIn("이날 시도한 2곳 중 오류 1곳", out)
            self.assertIn("이전 날짜에 남은 오류 1곳", out)

    def test_cache_upgrade_atomic_failure_and_resume(self):
        with (tempfile.TemporaryDirectory() as d, redirect_stdout(StringIO()),
              patch.dict(os.environ, DART_API_KEY="mock"), patch.object(c.time, "sleep")):
            root = Path(d)
            folder = root / "business"
            folder.mkdir()
            code = "010101"
            c.put(root / "listed.json", dict(items=[dict(name="회사", code=code)]))
            c.put(folder / "index.json", {code: dict(name="회사", corp=CORP, rid=RID)})
            pair = dict(prev_rid=OLD, rid=RID, period="2025.12", prev_period="2024.12")
            row = dict(c.eligible(root)[code], **pair, checked=str(TODAY), attempt=str(TODAY),
                       retry_version=c.RETRY_VERSION, changes=[], measured=True)
            path = folder / "changes.json"
            c.put(path, {code: row})
            original = path.read_bytes()
            self.assertIn("금액 재검토 대기", change_view.panel(root))
            with (patch.object(c, "pair", return_value=pair),
                  patch.object(c, "load_report", side_effect=[(OLD,self.old),(RID,self.new)]*2) as get):
                with patch.object(Path, "replace", side_effect=OSError):
                    with self.assertRaises(OSError):
                        c.run(root, 60, TODAY)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(c.run(root, 60, TODAY), 0)
                self.assertEqual(c.run(root, 60, TODAY), 0)
                self.assertEqual(get.call_count, 4)
                self.assertEqual(json.loads(path.read_bytes())[code]["sales"][0]["growth"], -10)

    def test_outage_leaves_unattempted_records_alone(self):
        with (tempfile.TemporaryDirectory() as d, redirect_stdout(StringIO()),
              patch.dict(os.environ, DART_API_KEY="mock"), patch.object(c.time, "sleep")):
            root = Path(d)
            (root / "business").mkdir()
            ready = {str(i):dict(name=str(i), corp=CORP) for i in range(8)}
            with (patch.object(c, "eligible", return_value=ready),
                  patch.object(c, "pair", side_effect=RuntimeError("연결 실패 또는 시간 초과"))):
                self.assertEqual(c.run(root, 8, TODAY), 2)
                self.assertEqual(len(c.snapshot(root)[2]), 5)
                self.assertEqual(c.run(root, 8, TODAY), 2)
                self.assertEqual(len(c.snapshot(root)[2]), 8)
