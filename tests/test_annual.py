import io
import json
import os
import socket
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import URLError

from radar import annual, changes as c, change_view, sources
from test_changes import CODE, CORP, OLD, RID, TODAY, data, filing, table


def document(year=2025):
    return f"""<DOCUMENT>
    <DOCUMENT-NAME ACODE="11011">사 업 보 고 서</DOCUMENT-NAME>
    <COMPANY-NAME AREGCIK="{CORP}">예시</COMPANY-NAME>
    <BODY><SECTION-1><TITLE>I. 회사의 개요</TITLE>다른절</SECTION-1>
    <SECTION-1 ATOC="Y"><TITLE>II. 사업의 내용</TITLE>
    <SECTION-2><TITLE>1. 사업의 개요</TITLE>요약</SECTION-2>
    <SECTION-2><TITLE ATITLE="주요 제품">2. 주요 제품 및 서비스</TITLE>
    <P>연결 (단위 : 백만원)</P>
    <TABLE><TR><TH>품목</TH><TH>{year}년 매출액</TH><TH>{year}년 비율</TH></TR>
    <TR><TD>제품가</TD><TU>50</TU><TD>50%</TD></TR>
    <TR><TD>제품나</TD><TE>50</TE><TD>50%</TD></TR>
    <TR><TD>합계</TD><TD>100</TD><TD>100%</TD></TR></TABLE>
    </SECTION-2></SECTION-1></BODY></DOCUMENT>"""


def archive(rid=RID, xml=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("attachment.xml", "<WRONG/>")
        z.writestr(rid + ".xml", xml or document())
    return buf.getvalue()


class AnnualRecovery(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.trace = {}

    def acquire(self, viewer, prefer=False, period="2025.12", paused=None):
        return annual.acquire(self.root, "SECRET", RID, CORP, period, viewer,
                              prefer, self.trace, paused)

    def test_xml_scope_and_reuse(self):
        viewer = Mock(side_effect=c.b.Missing("2025.12 목차 · 시간 초과"))
        with patch.object(sources, "fetch", return_value=archive()) as fetch:
            body, page = self.acquire(viewer)
            self.assertIn("document.xml?", fetch.call_args.args[0])
            self.assertNotIn("다른절", page)
            self.assertEqual(body, RID)
            self.assertEqual(self.trace["2025.12"], annual.XML)
            old = annual.section(document(2024), CORP)
            result = c.compare(old, page, 2025)
            self.assertTrue(result["measured"])
            self.assertEqual(result["sales"][0]["after"], 50_000_000)
            self.assertEqual(self.acquire(viewer), (body, page))
            self.assertIn("저장본", self.trace["2025.12"])
            viewer.assert_called_once()
            fetch.assert_called_once()
            cache = next(self.root.rglob("*.gz"))
            cache.write_bytes(b"bad gzip")
            self.acquire(viewer, prefer=True)
            self.assertEqual(fetch.call_count, 2)
            self.assertIsNone(annual.read_cache(cache, [RID, CORP, "2024.12", 1]))

    def test_reject_wrong_receipt_type_and_issuer(self):
        with self.assertRaises(c.b.Missing):
            annual.unpack(archive(OLD), RID)
        for wrong in [
            document().replace(CORP, "87654321"),
            document().replace("11011", "11012"),
            document().replace("사 업 보 고 서", "반기보고서"),
            document().replace("II. 사업의 내용", "III. 재무에 관한 사항"),
            document()+document(),
        ]:
            with self.assertRaises(c.b.Missing):
                annual.section(wrong, CORP)
        with patch.object(sources, "fetch") as fetch:
            with self.assertRaisesRegex(c.b.Missing, "법인코드"):
                self.acquire(Mock(side_effect=c.b.Missing("법인코드 불일치")))
            fetch.assert_not_called()

    def test_quota_pause_and_viewer_recovery(self):
        viewer = Mock(return_value=(RID, table(("일반상품", "100%"))))
        paused = Event()
        with patch.object(sources, "fetch", return_value=b"<result><status>020</status></result>") as fetch:
            self.assertEqual(self.acquire(viewer, True, paused=paused)[0], RID)
            self.assertTrue(paused.is_set())
            self.acquire(viewer, True, "2024.12", paused)
            fetch.assert_called_once()
            self.assertEqual(viewer.call_count, 2)

    def test_error_redaction_and_bounded_attempts(self):
        for exc, category in [(socket.gaierror("SECRET"), "DNS 오류"),
                              (TimeoutError("SECRET"), "시간 초과"),
                              (ConnectionResetError("SECRET"), "연결 끊김")]:
            with (patch.object(sources.request, "urlopen", side_effect=URLError(exc)) as get,
                  patch.object(sources.time, "sleep")):
                with self.assertRaisesRegex(c.b.Missing, category) as err:
                    c.request_stage("목차", sources.fetch, "https://example.invalid/SECRET")
                self.assertNotIn("SECRET", str(err.exception))
                self.assertEqual(get.call_count, 2)
        with patch.object(sources, "fetch", side_effect=RuntimeError("SECRET")):
            with self.assertRaises(c.b.Missing) as err:
                self.acquire(Mock(side_effect=c.b.Missing("목차 · 시간 초과")))
            self.assertNotIn("SECRET", str(err.exception))

    def test_mixed_checkpoints_keep_all_targets(self):
        retry = {f"err{i}": {"error": "이전 오류"} for i in range(8)}
        upgrade = {f"old{i}": {"checked": "2026-12-12"} for i in range(7)}
        targets = [*retry, *upgrade, *(f"new{i}" for i in range(45))]
        ordered = c.mix_targets(targets, {**retry, **upgrade})
        self.assertCountEqual(ordered, targets)
        self.assertEqual({key[:3] for key in ordered[:5]}, {"new", "old", "err"})
        for i in range(0, 60, 5):
            self.assertTrue(any(k.startswith("new") for k in ordered[i:i+5]))

    def test_partial_download_saved_and_resumed(self):
        (self.root / "business").mkdir()
        ready = {CODE: dict(name="기업", corp=CORP, anchor=RID, schema=c.SCHEMA)}
        listing = data(filing(OLD, "2024.12"), filing(RID, "2025.12"))
        fail = sources.NetworkFailure(TimeoutError("SECRET"))
        with (patch.object(c, "eligible", return_value=ready),
              patch.dict(os.environ, DART_API_KEY="SECRET"),
              patch.object(c.time, "sleep"), redirect_stdout(io.StringIO()),
              patch.object(sources, "fetch", side_effect=[
                  listing, fail, archive(OLD, document(2024)), fail, fail,
                  listing, archive(RID),
              ]) as fetch):
            self.assertEqual(c.run(self.root, 60, TODAY), 2)
            row = c.snapshot(self.root)[2][CODE]
            self.assertIn("시간 초과", row["error"])
            self.assertNotIn("SECRET", json.dumps(row))
            self.assertEqual(c.run(self.root, 60, TODAY), 0)
            self.assertEqual(fetch.call_count, 5)
            self.assertEqual(c.run(self.root, 60, TODAY.replace(day=13)), 0)
            self.assertEqual(fetch.call_count, 7)
            row = c.snapshot(self.root)[2][CODE]
            self.assertTrue(row["measured"])
            self.assertIn("저장본", row["annual_routes"]["2024.12"])
            text = change_view.panel(self.root)
            self.assertIn("오류 재시도 1곳", text)
            self.assertIn("OpenDART XML 수신 1건", text)
            self.assertIn("저장본 재사용 1건", text)
            self.assertNotIn("SECRET", text)

    def test_outage_stats_and_stats_failures(self):
        (self.root / "business").mkdir()
        ready = {str(i): dict(name=str(i), corp=CORP) for i in range(10)}
        with (patch.object(c, "eligible", return_value=ready),
              patch.dict(os.environ, DART_API_KEY="SECRET"),
              patch.object(c.time, "sleep"), redirect_stdout(io.StringIO()),
              patch.object(c, "pair", side_effect=sources.NetworkFailure(TimeoutError()))):
            self.assertEqual(c.run(self.root, 10, TODAY), 2)
            panel = change_view.panel(self.root)
            self.assertIn("5곳 미시도", panel)
            self.assertIn("10곳 중 5곳 시도", panel)
            path = self.root / "business" / "changes_last.json"
            path.write_text('{"started":"<script>"}')
            self.assertEqual(change_view.last_run(self.root), "")
