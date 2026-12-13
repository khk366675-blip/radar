import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from radar import auto, business, changes, change_view, sources, store
from radar.customs import put
from test_annual import archive, document
from test_changes import CODE, CORP, OLD, RID, TODAY, data, filing
from test_continuity import quarter, RIDS, form


class Automation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "finance").mkdir()
        self.listed({CODE: CORP})
        put(self.root / "market.json", dict(period="2026Q3", asof=str(TODAY), rows=[dict(code=CODE, name="기업")]))
        self.folder = self.root / "business"
        for p in (patch.dict(os.environ, DART_API_KEY="SECRET"), patch.object(auto.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.listing = data(filing(OLD, "2024.12"), filing(RID, "2025.12"))
        self.responses = [self.listing, archive(), archive(OLD, document(2024))]

    def listed(self, mapping):
        put(self.root / "listed.json", dict(items=[dict(code=c, name="기업") for c in mapping]))
        put(self.root / "finance" / "codes.json", dict(mapping=mapping))

    def execute(self, responses, rc=0, day=TODAY, **kw):
        stream = StringIO()
        with patch.object(sources, "fetch", side_effect=responses) as fetch, redirect_stdout(stream):
            self.assertEqual(auto.run(self.root, today=day, **kw), rc, stream.getvalue())
        self.assertNotIn("SECRET", stream.getvalue())
        for path in self.folder.glob("*.json"):
            self.assertNotIn("SECRET", path.read_text("utf8"))
        return fetch

    def test_one_list_two_documents_resume_and_expiry(self):
        fetch = self.execute(self.responses)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(sum("list.json" in call.args[0] for call in fetch.call_args_list), 1)
        row = changes.snapshot(self.root)[2][CODE]
        self.assertTrue(row["measured"])
        self.assertIn("저장본", row["annual_routes"]["2025.12"])
        self.assertIn("최근 자동 수집", change_view.panel(self.root))
        self.execute([]).assert_not_called()
        self.assertEqual(self.execute([self.listing], day=TODAY + timedelta(days=30)).call_count, 1)

    def test_corrected_receipt_from_daily_feed(self):
        self.execute(self.responses)
        rid = "20261212000001"
        db = store.connect(self.root)
        with db:
            store.save(db, "dart", [dict(uid=rid, day=str(TODAY), corp=CORP,
                       title="기업 · [기재정정]사업보고서 (2025.12)")], "now")
        db.close()
        corrected = data(filing(OLD, "2024.12"), filing(rid, "2025.12"))
        self.assertEqual(self.execute([corrected, archive(rid)]).call_count, 2)
        self.assertEqual(changes.snapshot(self.root)[2][CODE]["rid"], rid)
        self.execute([]).assert_not_called()

    def test_annual_then_fresh_quarters_same_pass(self):
        q = quarter(3, 1700, 1400, 500, 400)
        q["prior"] = quarter(2, 1200, 1000, 600, 500)
        put(self.root / "market.json", dict(period="2026Q3", asof=str(TODAY), rows=[q]))
        periods = auto.continuity.periods(q)
        listing = [dict(corp_code=CORP, stock_code=CODE, rcept_no=rid,
                        report_nm=("반기보고서 (" + p[:4] + ".06)" if p[-1] == "2"
                                   else "분기보고서 (" + p[:4] + ".09)"))
                   for p, rid in zip(periods, RIDS)]
        pages = [form(p, v, t, "제품가") for p, v, t in zip(
            periods, (100, 200, 180, 250), (1000, 1400, 1200, 1700))]
        with patch.object(auto.continuity, "read_page", side_effect=pages):
            self.execute(self.responses + [data(*listing)])
        result = business.read(self.folder / "continuity.json")[CODE]
        self.assertEqual(result["items"]["제품가"]["last"]["growth"], -30)
        self.execute([]).assert_not_called()

    def test_quarter_limit_can_resume_without_repeating_annual_work(self):
        q = quarter(3, 1700, 1400, 500, 400)
        q["prior"] = quarter(2, 1200, 1000, 600, 500)
        put(self.root / "market.json", dict(period="2026Q3", asof=str(TODAY), rows=[q]))
        self.execute(self.responses + [b'{"status":"020"}'], 2)
        self.assertFalse((self.folder / "continuity.json").exists())
        self.assertEqual(self.execute([data()]).call_count, 1)
        self.assertIn("hold", business.read(self.folder / "continuity.json")[CODE])

    def test_api_limit_does_not_advance_or_overwrite(self):
        self.listed({str(n).zfill(6): str(n).zfill(8) for n in range(12)})
        fetch = self.execute([b'{"status":"020"}'] * 5, 2)
        self.assertLessEqual(fetch.call_count, 5)
        stats = business.read(self.folder / "auto.json")
        self.assertEqual((stats["attempted"], stats["state"]), (0, "일시 중단"))
        self.assertFalse((self.folder / "index.json").exists())

    def test_network_backoff_then_recovery(self):
        error = sources.NetworkFailure(TimeoutError())
        self.assertEqual(self.execute([error, error], 2).call_count, 2)
        self.assertFalse((self.folder / "index.json").exists())
        self.execute([error] + self.responses)
        self.execute([]).assert_not_called()

    def test_interrupt_reuses_first_document(self):
        self.execute([self.listing, archive(), KeyboardInterrupt()], 2)
        self.assertIn("사용자 중단", change_view.auto_summary(self.root))
        self.assertEqual(self.execute([self.listing, archive(OLD, document(2024))]).call_count, 2)
        self.assertEqual(len(changes.snapshot(self.root)[2]), 1)

    def test_partial_or_foreign_list_is_not_a_skip(self):
        for value in (dict(total_page=2), dict(total_count=7),
                      dict(list=[dict(filing(RID, "2025.12"), corp_code="00000001")])):
            response = json.loads(self.listing)
            response.update(value)
            with patch.object(sources, "fetch", return_value=json.dumps(response)):
                with self.assertRaises(business.Missing):
                    auto.periodic(CODE, CORP, "SECRET", TODAY)

    def test_failed_refresh_retains_success(self):
        self.execute(self.responses)
        old = changes.snapshot(self.root)[2][CODE]
        day = TODAY + timedelta(days=30)
        self.execute([ValueError("SECRET")], 2, day=day)
        self.assertEqual(changes.snapshot(self.root)[2][CODE], old)
        self.assertEqual(business.read(self.folder / "index.json")[CODE]["rid"], RID)
        self.execute([], day=day).assert_not_called()
        self.execute([self.listing], day=day + timedelta(days=1))

    def test_unknown_issuer_and_safe_report(self):
        self.listed({CODE: "bad"})
        self.execute([], 2).assert_not_called()
        self.execute([]).assert_not_called()
        path = self.folder / "auto.json"
        put(path, dict(business.read(path), state="<script>"))
        self.assertEqual(change_view.auto_summary(self.root), "")
