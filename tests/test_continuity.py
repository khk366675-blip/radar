import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from radar import annual, business, changes, continuity as ct
from test_changes import CODE, CORP, OLD, RID, data, filing, page
from test_annual import archive, document


CUTOFF = date(2026, 12, 12)
RIDS = ["20250813000001", "20251112000002", "20260811000003", "20261112000004"]


def form(period, value, total, label="주력품목"):
    header = period[:4]+"년 "+{"1":"1분기", "2":"반기", "3":"3분기"}[period[-1]]
    share = value*100/total
    return page(f"""
        <tr><th rowspan="2">품목</th><th colspan="2">{header}</th>
        <th colspan="2">{int(period[:4])-1}년</th></tr>
        <tr><td>매출액</td><td>비율</td><td>매출액</td><td>비율</td></tr>
        <tr><td>{label}</td><td>{value}</td><td>{share}%</td><td>500</td><td>50%</td></tr>
        <tr><td>기타</td><td>{total-value}</td><td>{100-share}%</td><td>500</td><td>50%</td></tr>
        <tr><td>합계</td><td>{total}</td><td>100%</td><td>1000</td><td>100%</td></tr>
        """).replace("<table>", "연결 (단위 : 백만원)<table>")


def quarter(n, total, prev, sales, before):
    return dict(code=CODE, name="기업", basis="CFS", q=f"2026Q{n}", rid=RIDS[n],
                rev=sales*10**6, prev_rev=before*10**6, y_rev=total*10**6,
                y_prev_rev=prev*10**6, op=80*10**6, prev_op=10*10**6)


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.q = quarter(3, 1700, 1400, 500, 400)
        self.q["prior"] = quarter(2, 1200, 1000, 600, 500)
        self.market = dict(period="2026Q3", asof=str(CUTOFF), rows=[self.q])
        self.row = dict(name="기업", corp=CORP, prev_rid=OLD, rid=RID,
                        period="2025.12", sales_version=changes.SALES_VERSION,
                        target={"sales": {"scope": "연결"}},
                        sales=[dict(label="주력품목", current={"path": ["주력품목"]},
                                    before=100, after=200, delta=100)])
        self.periods = ct.periods(self.q)
        self.pages = {p: form(p, v, t) for p, v, t in zip(
            self.periods, (100, 200, 180, 250), (1000, 1400, 1200, 1700))}
        self.listing = [dict(corp_code=CORP, stock_code=CODE, rcept_no=rid,
                             report_nm=("반기보고서 ("+p[:4]+".06)" if p[-1]=="2"
                                        else "분기보고서 ("+p[:4]+".09)"))
                        for p, rid in zip(self.periods, RIDS)]

    def item(self):
        return ct.reconcile(self.row, self.q, self.pages)["items"]["주력품목"]

    def test_receipt_period_and_prior_comparative_heading(self):
        original = self.item()
        self.pages["2026Q2"] = self.pages["2026Q2"].replace("2026년 반기", "2026년 상반기").replace(
            "2025년", "2025년 상반기")
        self.pages["2026Q3"] = self.pages["2026Q3"].replace("3분기", "제13기 (당 분 기)")
        self.assertEqual(self.item(), original)
        base = self.pages["2026Q3"]
        for bad in ["당분기 3개월", "2분기", "하반기", "전년당분기", "당분기 단독"]:
            self.pages["2026Q3"] = base.replace("제13기 (당 분 기)", bad)
            with self.assertRaises(ct.Hold):
                self.item()

    def test_date_only_requires_exact_end_and_total(self):
        base = page("""
          <tr><th>품목</th><th>매출액</th><th>비율</th></tr>
          <tr><td>주력품목</td><td>250</td><td>14.71%</td></tr>
          <tr><td>기타</td><td>1450</td><td>85.29%</td></tr>
          <tr><td>합계</td><td>1700</td><td>100%</td></tr>
        """).replace("<table>", "연결 (기준일 2026년 9월 30일) (단위 : 백만원)<table>")
        self.pages["2026Q3"] = base
        result = ct.reconcile(self.row, self.q, self.pages)
        self.assertEqual(result["items"]["주력품목"]["last"]["growth"], -30)
        self.assertEqual(result["tables"][-1]["header"], "매출액")
        self.assertIn("기준일", result["tables"][-1]["proof"])
        for bad in [base.replace("9월", "6월"), base.replace("30일", "29일"),
                    base.replace("2026년", "2025년"), base.replace("기준일", "예상 기준일"),
                    base.replace("매출액", "판매량"), base.replace("연결", "별도"),
                    base.replace("1450", "1440").replace("1700", "1690"), base+base]:
            self.pages["2026Q3"] = bad
            with self.assertRaises(ct.Hold):
                self.item()

    def test_read_only_recheck_requires_all_bound_xml_receipts(self):
        asof = str(CUTOFF)
        record = dict(links=dict(zip(self.periods, RIDS)), id=ct.identity(self.row, self.q),
                      asof=asof, hold="2025Q2 · 누적 기간·표·합계 확인 불가")
        with tempfile.TemporaryDirectory() as tmp, patch.object(business.sources, "fetch") as fetch:
            root = Path(tmp)
            def check(r):
                return ct.review_cached(root, self.row, self.q, r, asof)
            self.assertIs(check(record), record)
            for period, rid in record["links"].items():
                path = root / "business" / "interim" / CORP / (rid + ".json.gz")
                annual.save_cache(path, [rid, CORP, period, 1], rid, self.pages[period], annual.XML)
            saved = path.read_bytes()
            result = check(record)
            self.assertNotIn("hold", result)
            self.assertEqual(result["items"]["주력품목"], self.item())
            self.assertIn("hold", record)
            self.assertEqual(saved, path.read_bytes())
            for bad in [dict(record, asof="2026-12-10"), dict(record, id="other"),
                        dict(record, links=dict(record["links"], **{"2026Q3": RIDS[0]}))]:
                self.assertIs(check(bad), bad)
            path.write_bytes(b"broken")
            self.assertIs(check(record), record)
            fetch.assert_not_called()

    def test_rising_ytd_and_declining_single(self):
        a = self.item()
        self.assertEqual(a["earlier"]["growth"], 80)
        self.assertEqual(a["last"]["growth"], -30)
        self.assertFalse(a["sustained"])
        self.assertTrue(ct.company_pair(self.q, "2026Q3", str(CUTOFF))["sustained"])

    def test_sustained_requires_same_item_and_annual_growth(self):
        self.pages["2026Q3"] = form("2026Q3", 350, 1700)
        self.assertTrue(self.item()["sustained"])
        self.row["sales"][0]["delta"] = -2
        self.assertFalse(self.item()["sustained"])
        self.pages["2026Q3"] = form("2026Q3", 350, 1700, "다른품목")
        with self.assertRaises(ct.Hold):
            self.item()

    def test_zero_and_rounding(self):
        self.pages["2025Q3"] = form("2025Q3", 100, 1400)
        self.assertIsNone(self.item()["last"]["growth"])
        self.pages["2025Q3"] = form("2025Q3", 169, 1400)
        self.assertEqual(self.item()["last"]["direction"], "차이 미확정")

    def test_reject_wrong_quarter_basis_and_amount(self):
        base = self.pages["2026Q3"]
        for bad in [base.replace("3분기", "2분기"), base.replace("3분기", ""),
                    base.replace("3분기", "3분기 3개월"), base.replace("연결", "별도"),
                    base.replace("백만원", "억원"), base.replace("매출액", "판매량"),
                    form("2026Q3", 100, 1695), form("2026Q3", 50, 1700)]:
            with self.subTest(body=bad[:100]), self.assertRaises(ct.Hold):
                self.pages["2026Q3"] = bad
                self.item()

    def test_no_mixed_periods_or_lookahead(self):
        self.assertTrue(ct.eligible(self.row, self.q, self.market))
        for arg in (dict(asof="2026-11-10"), dict(period="2025Q3")):
            self.assertFalse(ct.eligible(self.row, self.q, dict(self.market, **arg)))
        self.assertFalse(ct.eligible(dict(self.row, period="2024.12"), self.q, self.market))
        for arg in (dict(basis="OFS"), dict(q="2026Q1"), dict(rid=self.q["rid"])):
            q = dict(self.q, prior=dict(self.q["prior"], **arg))
            self.assertFalse(ct.eligible(self.row, q, self.market))
        self.q["rev"] += 1000000
        with self.assertRaises(ct.Hold):
            self.item()

    def test_receipt_guard(self):
        for records in [self.listing, self.listing[:3], [*self.listing, self.listing[0]],
                        [*self.listing[:3], dict(self.listing[-1], corp_code="00000000")],
                        [*self.listing[:3], dict(self.listing[-1], rcept_no="20261113000001")]]:
            with patch.object(business.sources, "fetch", return_value=data(*records)):
                if records == self.listing:
                    self.assertEqual(list(ct.receipts(CODE, CORP, self.q, "key", CUTOFF).values()), RIDS)
                else:
                    with self.assertRaises(ct.Hold):
                        ct.receipts(CODE, CORP, self.q, "key", CUTOFF)

    def test_correction_from_full_history_only(self):
        head = filing(RID, "2025.12")
        attach = dict(head, report_nm="[첨부정정]사업보고서 (2025.12)")
        old = filing(OLD, "2024.12")
        body = dict(head, rcept_no="20260321000001")
        for latest in (attach, head):
            with patch.object(business.sources, "fetch", side_effect=[
                data(head, old), data(latest, body, old)
            ]):
                result = changes.pair(CODE, CORP, "key", CUTOFF, (RID,))
                self.assertEqual(result.get("annual_rid"), body["rcept_no"] if latest == attach else None)

    def test_form_identity_and_cache(self):
        xml = document().replace("11011", "11014").replace("사 업 보 고 서", "분기보고서")
        with self.assertRaises(business.Missing):
            annual.section(xml, CORP)
        with self.assertRaises(business.Missing):
            annual.section(xml, CORP, "11012")
        with tempfile.TemporaryDirectory() as tmp, patch.object(ct.time, "sleep"), \
                patch.object(business.sources, "fetch", return_value=archive(RID, xml)) as get:
            for _ in range(2):
                self.assertIn("주요 제품", ct.read_page(Path(tmp), "KEY", RID, CORP, "2026Q3"))
            self.assertEqual(get.call_count, 1)

    def test_menu_persists_and_skips_same_receipts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                changes, "snapshot", return_value=({}, {}, {CODE: self.row})), patch.object(
                business.sources, "fetch", return_value=data(*self.listing)) as fetch, patch.object(
                ct, "read_page", side_effect=lambda *args: self.pages[args[-1]]):
            root = Path(tmp)
            (root/"business").mkdir()
            ct.put(root/"market.json", self.market)
            for _ in range(2):
                ct.run(root, "SECRET", CUTOFF, 2)
            p = root/"business"/"continuity.json"
            self.assertNotIn("SECRET", p.read_text("utf8"))
            result = json.loads(p.read_text("utf8"))[CODE]
            self.assertEqual(result["items"]["주력품목"]["last"]["growth"], -30)
            self.assertEqual(fetch.call_count, 1)
            self.q["y_rev"] += 1
            self.assertNotEqual(ct.identity(self.row, self.q), result["id"])

    def test_shared_template_limited_to_listed_third_quarter(self):
        xml = document().replace("11011", "11013").replace("사 업 보 고 서", "분기보고서")
        for period in (None, "2026Q1", "2026Q2"):
            with self.assertRaises(business.Missing):
                annual.section(xml, CORP, "11014", listed_period=period)
        self.assertIn("주요 제품", annual.section(xml, CORP, "11014", listed_period="2026Q3"))
        with self.assertRaises(business.Missing):
            annual.section(xml, "12340000", "11014", listed_period="2026Q3")
        self.pages["2026Q3"] = form("2026Q1", 250, 1700)
        with self.assertRaises(ct.Hold):
            self.item()

    def test_interim_resume_skips_annual_and_protects_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                changes, "snapshot", return_value=({}, {}, {CODE: self.row})), patch.object(
                business.sources, "fetch", return_value=data(*self.listing)), patch.object(
                ct, "read_page", side_effect=[self.pages["2025Q2"], business.Missing("SECRET")]) as read, patch.dict(
                ct.os.environ, DART_API_KEY="SECRET"), patch.object(changes, "pair") as pair:
            root = Path(tmp)
            (root/"business").mkdir()
            ct.put(root/"market.json", self.market)
            path = root/"business"/"continuity.json"
            ct.put(path, {CODE: dict(id=ct.identity(self.row, self.q), asof=str(CUTOFF),
                                    error="Missing", attempt=str(CUTOFF))})
            self.assertEqual(ct.run(root, "SECRET", CUTOFF, 15), 2)
            self.assertEqual(ct.run(root, "SECRET", CUTOFF, 15), 0)
            saved = path.read_text("utf8")
            self.assertIn("2025Q3 원문", saved)
            self.assertNotIn("SECRET", saved)
            self.assertEqual(read.call_count, 2)
            pair.assert_not_called()
