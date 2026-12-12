import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from radar import keys

GOOD = b"<response><header><resultCode>00</resultCode></header></response>"
BAD = b"<OpenAPI_ServiceResponse><returnReasonCode>30</returnReasonCode></OpenAPI_ServiceResponse>"


class KeyTests(unittest.TestCase):
    def test_dart(self):
        for code, ok in [("013", True), ("000", True), ("010", False)]:
            with patch.object(
                keys.sources,
                "fetch",
                return_value=('{"status":"' + code + '"}').encode(),
            ) as fetch:
                self.assertEqual(keys.probe("dummy")[0], ok)
                self.assertEqual(
                    urlsplit(fetch.call_args.args[0]).hostname, "opendart.fss.or.kr"
                )

    def test_customs(self):
        for value in ["dummy+a/=", "dummy%2Ba%2F%3D"]:
            with patch.object(keys.sources, "fetch", return_value=GOOD) as fetch:
                self.assertTrue(keys.probe(value, "US", date(2026, 1, 1))[0])
                u = urlsplit(fetch.call_args.args[0])
                self.assertEqual(u.hostname, "apis.data.go.kr")
                self.assertEqual(
                    parse_qs(u.query),
                    {
                        "serviceKey": ["dummy+a/="],
                        "cntyCd": ["US"],
                        "strtYymm": ["202511"],
                        "endYymm": ["202511"],
                        "hsSgn": ["330499"],
                    },
                )

    def test_error_does_not_echo(self):
        output = io.StringIO()
        with (
            redirect_stdout(output),
            patch.object(
                keys.sources,
                "fetch",
                side_effect=[RuntimeError("bad?serviceKey=dummy"), BAD],
            ),
        ):
            self.assertFalse(keys.check(keys.PORTAL, "dummy"))
        self.assertNotIn("dummy", output.getvalue())
        self.assertIn("30", output.getvalue())

    @patch.dict(os.environ, {}, clear=True)
    def test_dart_only_and_no_save(self):
        with (
            patch.object(keys.sys, "platform", "win32"),
            patch.object(keys, "read_saved", return_value={}),
            patch.object(keys, "prompt", side_effect=["dummy", ""]),
            patch.object(keys, "save_keys") as save,
            patch("builtins.input", return_value=""),
            patch.object(
                keys.sources, "fetch", return_value=b'{"status":"000"}'
            ) as fetch,
            redirect_stdout(io.StringIO()),
        ):
            keys.configure(True)
            self.assertEqual(os.environ[keys.DART], "dummy")
            save.assert_not_called()
            fetch.assert_called_once()

    @patch.dict(os.environ, {}, clear=True)
    def test_partial_success_preserves_saved(self):
        with (
            patch.object(keys.sys, "platform", "win32"),
            patch.object(keys, "read_saved", return_value={keys.DART: "old"}),
            patch.object(keys, "prompt", side_effect=["wrong", "dummy"]),
            patch.object(keys, "save_keys") as save,
            patch("builtins.input", return_value="y"),
            patch.object(
                keys.sources, "fetch", side_effect=[b'{"status":"010"}', BAD, GOOD]
            ),
            redirect_stdout(io.StringIO()),
        ):
            keys.configure(True)
            self.assertNotIn(keys.DART, os.environ)
            save.assert_called_once_with({keys.DART: "old", keys.PORTAL: "dummy"})

    @patch.dict(os.environ, {}, clear=True)
    def test_load(self):
        with patch.object(keys, "read_saved", return_value={keys.DART: "saved"}):
            keys.configure(False)
            self.assertEqual(os.environ[keys.DART], "saved")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
    def test_dpapi_roundtrip(self):
        raw = b"test only"
        encrypted = keys.crypt(raw)
        self.assertNotEqual(raw, encrypted)
        self.assertEqual(raw, keys.crypt(encrypted, True))
