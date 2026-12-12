import io
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import Radar_Start as launcher
from radar import customs


def archive(extra=b"", omit="", override=None):
    root = Path(__file__).resolve().parents[1]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for path in sorted(
            [
                root / "__main__.py",
                *(root / "radar").glob("*.py"),
                *(root / "radar").glob("*.json"),
            ]
        ):
            relative = path.relative_to(root).as_posix()
            if relative != omit:
                data = path.read_bytes()
                if relative == "__main__.py":
                    data = (override if override is not None else data) + extra
                z.writestr("radar-main/" + relative, data)
        z.writestr("radar-main/data/report.html", b"local")
        z.writestr("radar-main/../evil.py", b"")
    return buf.getvalue()


class LauncherTests(unittest.TestCase):
    def test_first_and_next_start(self):
        with tempfile.TemporaryDirectory() as home, redirect_stdout(io.StringIO()):
            folder = Path(home)
            with (
                patch.object(launcher, "fetch", return_value=archive()),
                patch("builtins.input", return_value="") as ask,
            ):
                app = launcher.choose(folder)
                self.assertIsNotNone(app)
                self.assertEqual(app, launcher.choose(folder))
                self.assertEqual(ask.call_count, 1)
            with zipfile.ZipFile(app) as z:
                self.assertTrue(
                    all(
                        p == "__main__.py" or p.startswith("radar/")
                        for p in z.namelist()
                    )
                )
            with (
                patch.object(
                    launcher, "fetch", return_value=archive(extra=b"\n# next\n")
                ),
                patch("builtins.input", side_effect=["n", "y"]),
            ):
                self.assertEqual(app, launcher.choose(folder))
                next_app = launcher.choose(folder)
                self.assertNotEqual(app, next_app)
            with patch.object(launcher, "fetch", side_effect=OSError):
                self.assertEqual(next_app, launcher.choose(folder))
            for bad in (
                archive(omit="radar/keys.py"),
                b"bad zip",
                archive(override=b"raise SystemExit(1)"),
            ):
                with (
                    patch.object(launcher, "fetch", return_value=bad),
                    patch("builtins.input", return_value="y"),
                ):
                    self.assertEqual(next_app, launcher.choose(folder))
                    self.assertEqual(next_app, launcher.active(folder))

    def test_hs_codes(self):
        def xml(fields):
            return (
                "<response><resultCode>00</resultCode><item><year>2026.10</year>"
                + fields
                + "<expWgt>1</expWgt><expDlr>3</expDlr></item></response>"
            ).encode()

        for tag in ["hsCode", "hsCd"]:
            data = xml(f"<{tag}>330499</{tag}>")
            self.assertEqual(
                customs.parse(data, "330499", "202610"), {"202610": [3, 1]}
            )
        for bad in [
            "",
            "<hsCode>3304981234</hsCode>",
            "<hsCode>33049912</hsCode>",
            "<hsCode>330499</hsCode><hsCd>123456</hsCd>",
        ]:
            with self.assertRaises(customs.Invalid):
                customs.parse(xml(bad), "330499", "202610")
