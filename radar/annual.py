"""Receipt-bound annual sections for menu 15. Never store the request URL."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tempfile
import zipfile
import zlib
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlencode

from . import business as b
from .contracts import clean

LIMIT = 45_000_000
TITLE = re.compile(r"<TITLE\b[^>]*>(.*?)</TITLE>", re.I | re.S)
WEB = "DART"
XML = "OpenDART XML"


def unpack(payload, rid):
    """Read only the primary receipt member, never extract the archive."""
    if not payload.startswith(b"PK"):
        code = re.search(rb"<status>\s*(\d{3})\s*</status>", payload[:2048])
        raise b.Missing("응답 " + (code[1].decode() if code else "형식 확인"))
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            docs = [i for i in archive.infolist() if i.filename.lower() == rid + ".xml"]
            if len(docs) != 1 or not 0 < docs[0].file_size <= LIMIT:
                raise b.Missing("접수번호 원본 파일 미확인")
            with archive.open(docs[0]) as f:
                content = f.read(LIMIT + 1)
            if len(content) != docs[0].file_size:
                raise b.Missing("원본 파일 크기 확인")
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
        raise b.Missing("압축파일 확인") from None
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return content.decode("cp949")
        except UnicodeDecodeError:
            raise b.Missing("원본 인코딩 확인") from None


def section(xml, corp, form_code="11011", *, listed_period=None):
    """Project the requested DART business section into the existing table parser."""
    xml = re.sub(r"<!--.*?-->", "", xml, flags=re.S)
    if re.search(r"<!DOCTYPE|<!ENTITY|<!\[CDATA\[", xml, re.I):
        raise b.Missing("원본 형식 확인")
    names = re.findall(r"<DOCUMENT-NAME\b([^>]*)>(.*?)</DOCUMENT-NAME>", xml, re.I | re.S)
    issuers = re.findall(r"<COMPANY-NAME\b([^>]*)>", xml, re.I)
    kind = {"11011": "사업보고서", "11012": "반기보고서",
            "11013": "분기보고서", "11014": "분기보고서"}[form_code]
    if (len(names) != 1 or not re.fullmatch(
        r"(?:\[(?:기재)?정정\])?" + kind, re.sub(r"\s+", "", clean(names[0][1]))
    )):
        raise b.Missing(kind + " 유형 확인")
    form = re.search(r"""\bACODE\s*=\s*["']([^"']+)["']""", names[0][0], re.I)
    if form and form[1] != form_code:
        # The financial API's reprt_code and an XML template ID are
        # different fields. Only a September receipt from a verified list
        # may use a shared quarterly template. The product parser still
        # has to verify the period label and reconcile the statement totals.
        shared = (form_code == "11014" and form[1] == "11013"
                  and re.fullmatch(r"20\d\dQ3", listed_period or ""))
        if not shared:
            raise b.Missing(kind + " 서식 확인")
    if len(issuers) != 1 or not re.search(
        rf"""\bAREGCIK\s*=\s*["']{re.escape(corp)}["']""", issuers[0], re.I
    ):
        raise b.Missing("법인코드 불일치")
    sections = []
    for m in re.finditer(r"<SECTION-1\b[^>]*>(.*?)</SECTION-1>", xml, re.S | re.I):
        title = TITLE.search(m[1])
        if title and re.fullmatch(
            r"(?:II|Ⅱ|2)[.]?사업의내용", re.sub(r"\s+", "", clean(title[1]))
        ):
            sections.append(m[1])
    if len(sections) != 1:
        raise b.Missing("사업의 내용 원본 구분 불가")
    page = re.sub(r"&(?:cr|nbsp);", " ", sections[0], flags=re.I)
    page = re.sub(r"(<\/?)T[UE]\b", r"\1TD", page, flags=re.I)
    page = re.sub(r"<(TD|TH)\b([^>]*)/\s*>", r"<\1\2></\1>", page, flags=re.I)
    # Only actual section headings delimit product tables. Titles inside
    # nested tables must not truncate the section.
    page, count = re.subn(
        r"(<SECTION-2\b[^>]*>\s*)<TITLE\b[^>]*>(.*?)</TITLE>",
        r'\1<p class="section-2">\2</p>', page, flags=re.I | re.S
    )
    if not count:
        raise b.Missing("원본 하위 목차 미확인")
    return page


def download(key, rid, corp, form_code="11011", *, listed_period=None):
    url = b.API + "document.xml?" + urlencode(dict(crtfc_key=key, rcept_no=rid))
    try:
        payload = b.sources.fetch(url)
    except b.sources.NetworkFailure as exc:
        raise b.Missing(exc.category) from None
    except RuntimeError as exc:
        safe = str(exc) if re.fullmatch(r"HTTP \d{3}", str(exc)) else "통신 오류"
        raise b.Missing(safe) from None
    except (ValueError, OSError):
        raise b.Missing("응답 확인 필요") from None
    return rid, section(unpack(payload, rid), corp, form_code, listed_period=listed_period)


def read_cache(path, identity):
    try:
        with gzip.open(path, "rb") as f:
            data = json.loads(f.read(LIMIT + 1))
        if not isinstance(data, dict) or data.get("identity") != identity:
            return None
        body, page, route = data["body"], data["page"], data["route"]
        if not isinstance(page, str) or not re.fullmatch(r"\d{14}", body):
            return None
        if route not in (WEB, XML) or body > identity[0]:
            return None
        if data["sha256"] != hashlib.sha256(page.encode()).hexdigest():
            return None
        return body, page, route
    except (OSError, ValueError, TypeError, KeyError, EOFError, zlib.error):
        return None


def save_cache(path, identity, body, page, route):
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            data = dict(identity=identity, body=body, page=page, route=route,
                        sha256=hashlib.sha256(page.encode()).hexdigest())
            f.write(gzip.compress(json.dumps(data, ensure_ascii=False).encode(), compresslevel=3))
        temp.replace(path)
        return True
    except OSError:
        return False
    finally:
        if temp is not None:
            with suppress(OSError):
                temp.unlink(missing_ok=True)


def acquire(root, key, rid, corp, period, viewer, prefer_xml, trace, xml_paused=None):
    if not re.fullmatch(r"\d{14}", rid) or not re.fullmatch(r"\d{8}", corp):
        raise b.Missing("공시 식별자 확인")
    identity = [rid, corp, period, 1]
    path = root / "business" / "annual" / corp / (rid + ".json.gz")
    cached = read_cache(path, identity)
    if cached:
        body, page, route = cached
        trace[period] = route + " · 저장본"
        return body, page

    # The list API has already established issuer, annual type, period and
    # receipt. Both paths must still verify their own document and issuer.
    errors = []
    routes = (XML, WEB) if prefer_xml else (WEB, XML)
    for route in routes:
        if route == XML and xml_paused is not None and xml_paused.is_set():
            continue
        try:
            if route == WEB:
                body, page = viewer(rid, corp, period)
            else:
                body, page = download(key, rid, corp)
        except b.Missing as exc:
            message = str(exc)
            if route == WEB:
                errors.append(message)
                if not is_transport(message):
                    break
            else:
                errors.append(period + " 원본 XML · " + message)
                if xml_paused is not None and message in {
                    "응답 010", "응답 011", "응답 012", "응답 020", "HTTP 429",
                }:
                    xml_paused.set()
                if message == "법인코드 불일치":
                    break
            continue
        trace[period] = route
        if not save_cache(path, identity, body, page, route):
            trace[period] += " · 저장 실패"
        return body, page
    raise b.Missing(" / ".join(errors)) from None


def is_transport(message):
    return any(reason in message for reason in (
        "연결 실패 또는 시간 초과", "시간 초과", "DNS 오류", "연결 끊김",
        "네트워크 오류", "TLS 오류", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"
    ))
