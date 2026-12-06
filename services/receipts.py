"""Receipt file storage: uploads, e-receipt links and zip bundles."""

import ipaddress
import os
import posixpath
import shutil
import socket
import urllib.parse
import urllib.request
import uuid
import zipfile

from flask import current_app
from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"}
ALLOWED_SCHEMES = {"http", "https"}
MAX_RECEIPT_BYTES = 5 * 1024 * 1024


class ReceiptError(Exception):
    pass


def receipts_dir() -> str:
    return current_app.config["RECEIPTS_DIR"]


def _unique_name(filename: str) -> str:
    return f"{uuid.uuid4().hex[:8]}-{secure_filename(filename) or 'receipt'}"


def _resolve_under_receipts(name: str) -> str:
    """Resolve *name* to an absolute path strictly inside the receipts directory.

    Member names and query parameters are attacker-controlled; reject absolute
    paths, ``..`` traversal, NUL bytes and symlink escapes so receipts can
    never be read from or written to outside the receipts root.
    """
    if not name or "\x00" in name:
        raise ReceiptError("That is not a valid receipt name")
    base = os.path.realpath(receipts_dir())
    target = os.path.realpath(os.path.join(base, name))
    if not target.startswith(base + os.sep):
        raise ReceiptError("That is not a valid receipt name")
    return target


def save_upload(upload) -> str:
    ext = os.path.splitext(upload.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ReceiptError(f"{ext or 'That file type'} is not a supported receipt format")
    name = _unique_name(upload.filename)
    upload.save(os.path.join(receipts_dir(), name))
    return name


ALLOWED_URL_SCHEMES = {"http", "https"}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fetch receipt links exactly as given: a redirect could bounce the server
    from a validated public URL to an internal address or another scheme."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_fetch_opener = urllib.request.build_opener(_NoRedirectHandler)


def _validate_fetch_url(url: str) -> None:
    """Only public http(s) URLs may be fetched; anything else is an SSRF risk."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ALLOWED_URL_SCHEMES:
        raise ReceiptError("Receipt links must start with http:// or https://")
    host = parsed.hostname
    if not host:
        raise ReceiptError("That receipt link is not a valid URL")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ReceiptError(f"That receipt link is not a valid URL: {exc}") from exc
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ReceiptError(f"Could not resolve the receipt host: {exc}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if (not ip.is_global or ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise ReceiptError("That receipt link points at a private or internal address")


def fetch_from_url(url: str) -> str:
    """Download an e-receipt (ride share, airline, hotel folio...) and store it like an upload."""
    _validate_fetch_url(url)
    try:
        with _fetch_opener.open(url, timeout=10) as resp:
            data = resp.read(MAX_RECEIPT_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise ReceiptError(f"Could not download the receipt: {exc}") from exc
    if len(data) > MAX_RECEIPT_BYTES:
        raise ReceiptError("That receipt is larger than 5 MB")

    name = _unique_name(filename)
    with open(os.path.join(receipts_dir(), name), "wb") as fh:
        fh.write(data)
    return name


def extract_bundle(fileobj) -> list[str]:
    """Unpack a zip of receipts (e.g. exported from a phone's photo library)."""
    try:
        archive = zipfile.ZipFile(fileobj)
    except zipfile.BadZipFile as exc:
        raise ReceiptError("That file is not a zip archive") from exc

    names = []
    with archive:
        for info in archive.infolist():
            if info.is_dir() or info.filename.startswith("__MACOSX"):
                continue
            try:
                target = receipt_path(info.filename)
            except ReceiptError as exc:
                raise ReceiptError("That zip contains a file with an unsafe name") from exc
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            names.append(info.filename)
    return names


def receipt_path(name: str) -> str:
    """Resolve a stored receipt name to a path inside the receipts directory.

    The name may come from an HTTP parameter, a zip entry or the database, so
    it is untrusted: absolute paths, ``..`` segments and symlinks must not let
    it escape the receipts directory.
    """
    base = os.path.realpath(receipts_dir())
    path = os.path.realpath(os.path.join(base, name))
    if path != base and not path.startswith(base + os.sep):
        raise ReceiptError("Invalid receipt name")
    return path
