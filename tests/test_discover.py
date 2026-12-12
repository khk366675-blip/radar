import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from radar import business as b
from radar import discover as d
from radar.report import report

TODAY = date(2026, 12, 12)
RID = "20260319000001"
CORP = "00111111"
ITEM = dict(
    name="임의의회사",
    code="000111",
    industry="신산업",
    market="코스닥",
    products="특수장치",
)
MAIN = f"""<title>기업/사업보고서/2026.03.19</title>openCorpInfoNew('{CORP}', ...)
var node1 = {{}};
node1['text'] = "II. 사업의 내용";
node1['rcpNo'] = "{RID}";
node1['dcmNo'] = "1234";
node1['eleId'] = "9";
node1['offset'] = "110";
node1['length'] = "21646";
node1['dtd'] = "dart4.xsd";
"""
DOC = """
<p class="section-2">1. 사업의 개요</p><p>신규 사업 진출을 검토중입니다.</p>
<p class="section-2">2. 주요 제품 및 서비스</p>
<table><tr><td>특수 측정 센서</td><td>123,456</td></tr></table>
<p class="section-2">3. 원재료 및 생산설비</p><p>에틸렌을 공급받고 있습니다.</p>
<p class="section-2">4. 매출 및 수주상황</p><p>당사는 초정밀 측정 센서를 해외에 판매합니다.</p>
<p class="section-2">5. 위험관리</p><p>공급 위험으로 인한 원재료 조달</p>"""


def filing(rid=RID, period="2025.12", code=ITEM["code"]):
    return dict(
        stock_code=code,
        corp_code=CORP,
        report_nm=f"[기재정정]사업보고서 ({period})",
        rcept_no=rid,
    )


class TestBusiness(unittest.TestCase):
    def test_period_before_correction_date(self):
        data = {
            "status": "000",
            "list": [
                filing("20261114000001", "2024.12"),
                filing("20260214000001"),
                filing(),
                filing("20260714000001", code="000000"),
            ],
        }
        with patch.object(b.sources, "fetch", return_value=json.dumps(data).encode()):
            self.assertEqual(
                b.filing_choices(ITEM["code"], CORP, "X", TODAY), [(RID, "사업보고서")]
            )

    def test_industry_headings_and_table_labels(self):
        doc = DOC.replace("2. 주요", "2. (제조서비스업) 주요").replace(
            "4. 매출", "4. [산업] 매출"
        )
        self.assertEqual(b.excerpts(doc), b.excerpts(DOC))
        self.assertEqual(
            b.meaningful(
                [
                    "사업구분 · 회사명 · 주요 사업내용 등",
                    "제품 설명",
                    "부문",
                    "(나) 영업이익",
                    "특수 측정 센서",
                ]
            ),
            ["특수 측정 센서"],
        )
        alt = (
            MAIN.replace("['text']", '["text"]')
            .replace("II.", "Ⅱ")
            .replace(' = "', " = '")
            .replace('";', "';")
        )
        self.assertEqual(
            b.business_url(alt, RID, CORP), b.business_url(MAIN, RID, CORP)
        )

    def test_interim_fallback(self):
        rid = "20261114000001"
        interim = dict(filing(rid), report_nm="분기보고서 (2026.09)")
        half = dict(filing("20260814000001"), report_nm="반기보고서 (2026.06)")
        page = MAIN.replace(RID, rid).replace("사업보고서", "분기보고서")
        for annual in [True, False]:
            entries = [half, interim] + ([filing()] if annual else [])
            responses = [json.dumps({"status": "000", "list": entries}).encode()]
            if annual:
                responses.append(MAIN.replace("사업의 내용", "기타").encode())
            responses.extend([page.encode(), DOC.encode()])
            with patch.object(b.sources, "fetch", side_effect=responses):
                item = b.fetch_company(ITEM["code"], CORP, "X", {}, TODAY, {})
            self.assertEqual((item["kind"], item["rid"]), ("분기보고서", rid))
            result = d.discovery(
                [ITEM], {}, [], [], {ITEM["code"]: dict(item, name=ITEM["name"])}, {}
            )[0]
            self.assertEqual(result["document"], "분기보고서")
            self.assertEqual(result["refs"], [["분기보고서 20261114", rid]])
            self.assertFalse(result["tags"])

    def test_prospectus_without_periodic_and_no_signal_change(self):
        code = "0012X0"
        entry = dict(filing(code=""), report_nm="[기재정정]투자설명서")
        options = {
            "status": "000",
            "list": [
                dict(entry, corp_code="99999999", rcept_no="20261201000222"),
                dict(entry, stock_code="000000", rcept_no="20261201000111"),
                dict(entry, report_nm="예비투자설명서", rcept_no="20261201000011"),
                entry,
                dict(entry, rcept_no="20260301000001"),
            ],
        }
        prefix = f"""node2['text'] = "제2부 발행인에 관한 사항";
node2['rcpNo'] = "{RID}";"""
        main = MAIN.replace("사업보고서", "투자설명서").replace(
            "var node1", prefix + "var node1"
        )
        responses = [
            b'{"status":"013"}',
            json.dumps(options).encode(),
            main.encode(),
            DOC.encode(),
        ]
        with patch.object(b.sources, "fetch", side_effect=responses) as fetch:
            item = b.fetch_company(code, CORP, "X", {}, TODAY, {})
            self.assertEqual(fetch.call_count, 4)
        self.assertEqual(item["rid"], RID)
        self.assertEqual(item["kind"], "투자설명서")
        self.assertFalse(item["via_history"])
        stocks = [dict(ITEM, code=code), ITEM]
        market = {"period": "2026Q3", "rows": [row(ITEM["code"])]}
        plain = d.discovery(stocks, market, [], [], {}, {})
        enriched = d.discovery(
            stocks, market, [], [], {code: dict(item, name=ITEM["name"])}, {}
        )
        self.assertEqual(
            [(r["code"], r["tags"], r["growth"]) for r in plain],
            [(r["code"], r["tags"], r["growth"]) for r in enriched],
        )
        self.assertEqual(enriched[-1]["refs"], [["투자설명서 20260319", RID]])
        for page, corp in [
            (main, ""),
            (main, "99999999"),
            (main.replace("제2부", "제1부"), CORP),
            (main.replace(prefix, ""), CORP),
        ]:
            with self.assertRaises(b.Missing):
                b.business_url(page, RID, corp, b.PROSPECTUS)

    def test_missing_is_not_api_failure_and_withdrawal_blocks(self):
        for response in [
            {"status": "020"},
            {"status": "000", "list": [filing(code="999999")]},
        ]:
            with patch.object(
                b.sources, "fetch", return_value=json.dumps(response).encode()
            ) as fetch:
                with self.assertRaises(b.Missing):
                    b.fetch_company(ITEM["code"], CORP, "X", {}, TODAY, {})
                self.assertEqual(fetch.call_count, 1)
        listings = {
            "status": "000",
            "list": [
                dict(filing(), report_nm="철회신고서"),
                dict(filing(), report_nm="투자설명서"),
            ],
        }
        with patch.object(
            b.sources,
            "fetch",
            side_effect=[b'{"status":"013"}', json.dumps(listings).encode()],
        ):
            with self.assertRaisesRegex(b.Missing, "철회"):
                b.fetch_company(ITEM["code"], CORP, "X", {}, TODAY, {})

    def test_no_downgrade_from_prior_periodic(self):
        with patch.object(
            b.sources, "fetch", return_value=b'{"status":"013"}'
        ) as fetch:
            with self.assertRaisesRegex(b.Missing, "이전 자료 유지"):
                b.fetch_company(ITEM["code"], CORP, "X", {}, TODAY, dict(rid=RID))
            self.assertEqual(fetch.call_count, 1)

    def test_identity_errors_do_not_trigger_fallback(self):
        with (
            patch.object(
                b,
                "filing_choices",
                return_value=[(RID, "사업보고서"), ("20261114000001", "분기보고서")],
            ),
            patch.object(
                b.sources, "fetch", return_value=MAIN.replace(CORP, "00000000").encode()
            ) as fetch,
        ):
            with self.assertRaisesRegex(b.Missing, "법인코드 불일치"):
                b.fetch_company(ITEM["code"], CORP, "X", {}, TODAY, {})
            self.assertEqual(fetch.call_count, 1)

    def test_retry_reserves_room_for_new_issuers(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"DART_API_KEY": "X"}),
            patch("time.sleep"),
            redirect_stdout(StringIO()),
        ):
            root = Path(directory)
            (root / "finance").mkdir()
            (root / "business").mkdir()
            stocks = [dict(ITEM, code=f"{i:06}") for i in range(12)]
            b.put(root / "listed.json", dict(items=stocks))
            b.put(
                root / "finance" / "codes.json",
                dict(mapping={x["code"]: CORP for x in stocks}),
            )
            failed = {
                x["code"]: dict(name=x["name"], attempt=str(TODAY), error="미확인")
                for x in stocks[:5]
            }
            b.put(root / "business" / "index.json", failed)
            with patch.object(
                b, "fetch_company", side_effect=b.Missing("아직 미확인")
            ) as fetch:
                self.assertEqual(b.run(root, 4, TODAY), 2)
                batch = {call.args[0] for call in fetch.call_args_list}
                self.assertEqual(len(batch), 4)
                self.assertEqual(len(batch.intersection(failed)), 1)
                fetch.reset_mock()
                b.run(root, 4, TODAY)
                self.assertTrue(
                    batch.isdisjoint(call.args[0] for call in fetch.call_args_list)
                )

    def test_scope(self):
        row = b.excerpts(DOC)
        self.assertEqual(row["products"], ["특수 측정 센서"])
        self.assertIn("해외에 판매", row["sales"][0])
        self.assertNotIn("에틸렌", str(row))
        self.assertNotIn("원재료", str(row))
        self.assertNotIn("overview", row)
        self.assertTrue(b.excerpts(DOC.split("2. 주요")[0])["overview"])
        with self.assertRaises(b.Missing):
            b.excerpts("no content")

    def test_viewer_and_history(self):
        self.assertIn("rcpNo=" + RID, b.business_url(MAIN, RID, CORP))
        with self.assertRaises(b.Missing):
            b.business_url(MAIN, RID, "00111112")
        with self.assertRaises(b.Missing):
            b.business_url(MAIN, "20251212000000", CORP)
        with self.assertRaises(b.Missing):
            b.business_url(MAIN.replace("dart4.xsd", "http://other"), RID, CORP)
        with patch.object(
            b.sources,
            "fetch",
            side_effect=[
                f'<select id="history"><option value="rcpNo={RID}" title="사업보고서"></option></select>'.encode(),
                MAIN.encode(),
                DOC.encode(),
            ],
        ):
            row = b.fetch_company(
                "000111", CORP, "", dict(q="2026Q3", rid="20261111000000"), TODAY, {}
            )
            self.assertEqual(row["rid"], RID)
            self.assertTrue(row["via_history"])

    def test_resume_failures_and_security(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"DART_API_KEY": "HIDDEN"}),
            patch("time.sleep"),
            redirect_stdout(StringIO()),
        ):
            root = Path(directory)
            (root / "finance").mkdir()
            b.put(root / "listed.json", {"date": str(TODAY), "items": [ITEM]})
            b.put(root / "finance" / "codes.json", dict(mapping={"000111": CORP}))
            with patch.object(
                b.sources,
                "fetch",
                side_effect=[
                    json.dumps({"status": "000", "list": [filing()]}).encode(),
                    MAIN.encode(),
                    DOC.encode(),
                ],
            ) as fetch:
                self.assertEqual(b.run(root, 1, TODAY), 0)
                self.assertEqual(b.run(root, 1, TODAY), 0)
                self.assertEqual(fetch.call_count, 3)
            with patch.object(b.sources, "fetch", side_effect=RuntimeError("HIDDEN")):
                self.assertEqual(b.run(root, 1, TODAY + timedelta(days=31)), 2)
            rec = b.read(root / "business" / "index.json")["000111"]
            self.assertTrue(rec["error"])
            self.assertEqual(rec["rid"], RID)
            report(root, 7)
            self.assertNotIn(
                "HIDDEN", str(rec) + (root / "report.html").read_text(encoding="utf8")
            )

    def test_queue(self):
        items = [dict(ITEM, code=f"{i:06}") for i in range(100)]
        order = b.queue(items, {}, TODAY)
        self.assertEqual(order, b.queue(items[::-1], {}, TODAY))
        seen = {code: dict(attempt=str(TODAY), error="오류") for code in order[:60]}
        self.assertEqual(order[60:], b.queue(items, seen, TODAY))
        self.assertEqual(
            order[60:], b.queue(items, seen, TODAY + timedelta(days=1))[:40]
        )


def row(code):
    return dict(
        code=code,
        signal="기타",
        op=1,
        growth=16,
        accel=10,
        prior=dict(growth=6),
        change=2,
        risks=[],
        gain=1,
        rid=RID,
    )


class TestDiscovery(unittest.TestCase):
    def test_trade_cannot_gate_or_rank(self):
        items = [dict(ITEM, code=f"{i:06}") for i in range(8)]
        market = dict(period="2026Q3", rows=[row(x["code"]) for x in items[:5]])
        dart = [
            dict(
                code=items[5]["code"],
                uid=RID,
                title="회사 · 신규시설투자등",
                day="2026-12-12",
            ),
            dict(
                code=items[6]["code"],
                uid=RID,
                title="회사 · [기재정정]신규시설투자등",
                day="2026-12-12",
            ),
        ]
        data = d.discovery(items, market, dart, [], {}, {})
        with_trade = d.discovery(
            items, market, dart, [], {}, {"000004": ["100000"], "000007": ["000000"]}
        )
        self.assertEqual([x["code"] for x in data], [x["code"] for x in with_trade])
        self.assertEqual(len(data), 8)
        self.assertEqual(sum("시설투자" in x["tags"] for x in data), 1)
        self.assertEqual(sum("성장 가속" in x["tags"] for x in data), 5)
        self.assertEqual(d.sectors(data)[0][:3], (1, 5, 5))
        self.assertEqual(d.sectors([x for x in data if x["code"] != "000001"]), [])

    def test_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            b.put(
                root / "listed.json",
                dict(
                    date=str(TODAY),
                    items=[dict(ITEM, products="</script><script>alert(1)")],
                ),
            )
            out = d.panel(root, {}, [], [])
            self.assertNotIn("</script><script>alert", out)
            self.assertIn("전 종목 발굴", out)
