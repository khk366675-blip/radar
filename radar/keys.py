"""Interactive API checks and optional per-user Windows key storage."""

import ctypes as ct
import getpass
import json
import os
import re
import sys
import tempfile
import warnings
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlencode

from . import sources

DART = "DART_API_KEY"
PORTAL = "DATA_GO_KR_KEY"
LABELS = {DART: "OpenDART 인증키", PORTAL: "공공데이터포털 일반 인증키 (관세청)"}


def path():
    return Path(os.environ["LOCALAPPDATA"]) / "Radar" / "keys.dpapi"


def crypt(data, decrypt=False):
    """Use Windows DPAPI in the current user context, without UI."""
    from ctypes import wintypes as w

    class Blob(ct.Structure):
        _fields_ = [("cbData", w.DWORD), ("pbData", ct.POINTER(ct.c_ubyte))]

    buf = (ct.c_ubyte * len(data)).from_buffer_copy(data)
    src, dest = Blob(len(data), buf), Blob()
    api = ct.WinDLL("crypt32", use_last_error=True)
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    fn.argtypes = [
        ct.POINTER(Blob),
        ct.c_void_p,
        ct.c_void_p,
        ct.c_void_p,
        ct.c_void_p,
        w.DWORD,
        ct.POINTER(Blob),
    ]
    fn.restype = w.BOOL
    free = ct.WinDLL("kernel32").LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    if not fn(ct.byref(src), None, None, None, None, 1, ct.byref(dest)):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(dest.pbData, dest.cbData)
    finally:
        free(dest.pbData)


def read_saved():
    if sys.platform != "win32" or not path().exists():
        return {}
    values = json.loads(crypt(path().read_bytes(), decrypt=True))
    return {
        k: values[k] for k in LABELS if isinstance(values.get(k), str) and values[k]
    }


def save_keys(values):
    ciphertext = crypt(json.dumps(values).encode())
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(ciphertext)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def delete_saved():
    if sys.platform == "win32" and path().exists():
        if (
            input("현재 Windows 계정의 Radar 저장 키를 모두 삭제할까요? [y/N] ")
            .strip()
            .lower()
            == "y"
        ):
            path().unlink()
            print("저장 키 삭제 완료")
    else:
        print("저장된 키가 없습니다.")


def probe(key, country=None, today=None):
    today = today or datetime.now(sources.KST).date()
    if country is None:
        q = {
            "crtfc_key": key,
            "bgn_de": (today - timedelta(days=6)).strftime("%Y%m%d"),
            "end_de": today.strftime("%Y%m%d"),
            "page_no": 1,
            "page_count": 1,
            "last_reprt_at": "N",
        }
        data = sources.fetch("https://opendart.fss.or.kr/api/list.json?" + urlencode(q))
        code = str(json.loads(data)["status"])
        ok = code in ("000", "013")
    else:
        month = (
            (today.replace(day=1) - timedelta(days=1)).replace(day=1)
            - timedelta(days=1)
        ).strftime("%Y%m")
        q = {
            "serviceKey": unquote(key),
            "strtYymm": month,
            "endYymm": month,
            "hsSgn": "330499",
        }
        endpoint = "Itemtrade/getItemtradeList"
        if country:
            q["cntyCd"] = country
            endpoint = "nitemtrade/getNitemtradeList"
        data = sources.fetch(
            "https://apis.data.go.kr/1220000/" + endpoint + "?" + urlencode(q)
        )
        root = ET.fromstring(data)
        code = (
            root.findtext(".//{*}resultCode")
            or root.findtext(".//{*}returnReasonCode")
            or ""
        ).strip()
        ok = code in ("00", "0", "0000") and root.find(".//{*}resultCode") is not None
    if ok:
        return True, "연결 성공"
    reason = (
        "응답 코드 " + code
        if re.fullmatch("[0-9]{1,4}", code)
        else "응답 형식 확인 필요"
    )
    return False, reason


def check(name, key):
    checks = (
        [("OpenDART", None)]
        if name == DART
        else [("관세청 품목별", ""), ("관세청 품목별 국가별", "US")]
    )
    passed = False
    for label, country in checks:
        print(label + " 확인 중…", flush=True)
        try:
            ok, detail = probe(key, country)
        except Exception as exc:
            # Never display raw URLs, payloads or exception details.
            ok = False
            detail = (
                str(exc)
                if type(exc) is RuntimeError
                and re.fullmatch(r"HTTP [0-9]{3}", str(exc))
                else "연결 또는 응답 형식 확인 필요"
            )
        passed |= ok
        print(label, "·", detail, flush=True)
        if not ok:
            print(
                "  키와 해당 서비스 활용 승인을 확인하세요."
                if name == PORTAL
                else "  인증키와 OpenDART 이용 상태를 확인하세요."
            )
    return passed


def prompt(label):
    if not sys.stdin.isatty() or sys.stdin is not sys.__stdin__:
        raise RuntimeError("키 입력은 터미널에서만 가능합니다.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(label + " > ").strip()


def configure(ask):
    try:
        saved = read_saved()
        can_save = sys.platform == "win32"
    except Exception:
        saved = {}
        can_save = False
        print(
            "저장 키를 읽을 수 없어 기존 파일을 유지합니다. Windows 계정을 확인하세요."
        )
    current = {k: os.environ.get(k, "").strip() or saved.get(k, "") for k in LABELS}
    if ask:
        print("키를 붙여넣고 Enter를 누르세요. 입력 내용은 표시되지 않습니다.")
        print(
            "빈칸으로 Enter를 누르면 기존 키를 확인합니다. 기존 키가 없으면 건너뜁니다."
        )
        entered = {}
        for i, (name, label) in enumerate(LABELS.items(), 1):
            value = prompt(f"[{i}/2] {label}")
            if value:
                entered[name] = value
                current[name] = value
        verified = {}
        for name, key in current.items():
            if not key:
                print(LABELS[name], "· 건너뜀")
            elif check(name, key):
                if name in entered:
                    verified[name] = key
            else:
                current[name] = ""
        if can_save and verified:
            print(
                "연결에 성공한 새 키만 저장할 수 있습니다. 관세청은 한 서비스만 성공해도 저장됩니다."
            )
            if (
                input("이 Windows 계정에 암호화해 저장할까요? [y/N] ").strip().lower()
                == "y"
            ):
                try:
                    save_keys({**saved, **verified})
                    print("저장 완료 · 다음 실행부터 자동으로 불러옵니다.")
                except Exception:
                    print("저장 실패 · 새 키는 이번 실행에만 사용합니다.")
            else:
                print("새 키는 이번 실행에만 사용합니다.")
    if current[DART]:
        os.environ[DART] = current[DART]
    else:
        os.environ.pop(DART, None)
    return current[PORTAL]
