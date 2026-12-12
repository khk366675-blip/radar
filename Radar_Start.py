"""One-file Windows launcher for khk366675-blip/radar. Python 3.10+."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

SOURCE = "https://codeload.github.com/khk366675-blip/radar/zip/refs/heads/main"
LIMIT = 8 * 1024 * 1024
REQUIRED = {
    "__main__.py",
    "radar/__init__.py",
    "radar/__main__.py",
    "radar/keys.py",
    "radar/products.json",
    "radar/collect.py",
    "radar/report.py",
    "radar/customs.py",
    "radar/research.py",
    "radar/trade.py",
    "radar/sources.py",
    "radar/store.py",
}


def fetch():
    request = Request(SOURCE, headers={"User-Agent": "Radar-Launcher/1"})
    with urlopen(request, timeout=12) as response:
        if response.geturl().split("/")[2] != "codeload.github.com":
            raise ValueError("unexpected source")
        payload = response.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise ValueError("archive too large")
    return payload


def build(payload):
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for info in archive.infolist():
            path = info.filename.removeprefix("radar-main/")
            if info.filename == path or not re.fullmatch(
                r"__main__\.py|radar/[A-Za-z0-9_]+\.(?:py|json)", path
            ):
                continue
            total += info.file_size
            if total > LIMIT or path in files:
                raise ValueError("invalid archive")
            data = archive.read(info)
            if path.endswith(".py"):
                compile(data, path, "exec")
            else:
                json.loads(data)
            files[path] = data
    if not REQUIRED <= files.keys():
        raise ValueError("incomplete application")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as app:
        for name in sorted(files):
            app.writestr(zipfile.ZipInfo(name), files[name])
    return buf.getvalue()


def active(folder):
    pointer = folder / "current.txt"
    if pointer.is_file():
        value = pointer.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{64}", value):
            app = folder / (value + ".pyz")
            if app.is_file() and hashlib.sha256(app.read_bytes()).hexdigest() == value:
                return app
    return None


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as t:
        tmp = Path(t.name)
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def choose(folder):
    old = active(folder)
    print("GitHub에서 Radar 업데이트를 확인합니다.", flush=True)
    try:
        package = build(fetch())
        digest = hashlib.sha256(package).hexdigest()
        new = folder / (digest + ".pyz")
        if old == new:
            return old
        print("khk366675-blip/radar · main ·", digest[:10])
        if input("새 버전을 적용하고 실행할까요? [Y/n] ").strip().lower() not in (
            "",
            "y",
            "yes",
        ):
            return old
        atomic(new, package)
        probe = subprocess.run(
            [sys.executable, "-X", "utf8", str(new), "--help"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        if probe.returncode:
            raise ValueError("application check failed")
        atomic(folder / "current.txt", digest.encode("ascii"))
        return new
    except (
        OSError,
        ValueError,
        SyntaxError,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
        RuntimeError,
        EOFError,
    ) as exc:
        print("업데이트를 확인하지 못했습니다.", type(exc).__name__)
        if old:
            print("마지막으로 설치한 버전을 실행합니다.")
        else:
            print(
                "인터넷 연결과 GitHub 저장소의 공개 상태를 확인한 후 다시 실행하세요."
            )
        return old


def main():
    if sys.version_info < (3, 10):
        print("Python 3.10 이상이 필요합니다.")
        return 1
    base = os.environ.get("LOCALAPPDATA")
    folder = (
        (Path(base) if base else Path.home() / ".local" / "share") / "Radar" / "app"
    )
    folder.mkdir(parents=True, exist_ok=True)
    app = choose(folder)
    if not app:
        return 1
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(app)], check=False
    ).returncode


if __name__ == "__main__":
    try:
        status = main()
        if status and sys.stdin.isatty():
            input("Enter를 눌러 종료하세요.")
        raise SystemExit(status)
    except (KeyboardInterrupt, EOFError):
        raise SystemExit(1)
