"""GET /read?url=...[&format=json]: fetch a public web page and return its main content as Markdown."""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import trafilatura
from lxml import etree, html

PORT = 8890
MAX_BYTES = 5 * 1024 * 1024
FETCH_SECONDS = 7.0  # leaves room to answer within the 9 seconds nginx allows
USER_AGENT = "searxng-reader/1.0 (self-hosted page reader)"  # Wikipedia rejects fake browser names
HTML_TYPES = ("text/html", "application/xhtml+xml")
MAX_FORWARDS = 3
STUB_BYTES = 2048
REFRESH = re.compile(r"\s*([0-5])(?:\.\d*)?\s*[;,]\s*url\s*=\s*['\"]?([^'\"]+)", re.IGNORECASE)  # 5 seconds or less
HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE)
TEXT_TYPES = ("application/json", "application/xml", "application/yaml", "application/toml")


class ReadError(Exception):
    """A failure to report to the caller.

    Never use 404, 405 or 501 as the status: clients can take those to mean this
    server has no reader at all, rather than that one page failed.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _is_public(raw_ip: str) -> bool:
    ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


def _connect_public(address, timeout=None, source_address=None):
    """Connect only to addresses that were checked, so DNS cannot change between check and use."""
    host, port = address
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ReadError(502, f"Could not resolve host: {host}") from exc
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    for ip in addresses:
        if not _is_public(ip):
            raise ReadError(400, f"Blocked non-public IP: {ip}")
    error: OSError = OSError("no addresses")
    for ip in addresses:
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as exc:
            error = exc
    raise error


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_public


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_public


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req, context=self._context)


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, clean_url(newurl))


# The empty ProxyHandler ignores proxy settings: the address check must see the real destination.
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _HTTPHandler(), _HTTPSHandler(), _RedirectHandler()
)


def clean_url(url: str) -> str:
    """Return an ASCII http(s) URL, or raise ReadError."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        host, port = parts.hostname or "", parts.port
        if not host.isascii():
            host = host.encode("idna").decode("ascii")
    except ValueError as exc:
        raise ReadError(400, "Invalid URL") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise ReadError(400, "Only http and https URLs are supported")
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    path = urllib.parse.quote(parts.path or "/", safe="%/:=&~+!$,;'@()*")
    query = urllib.parse.quote(parts.query, safe="%/:=&?~+!$,;'@()*[]")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))


def fetch(url: str, deadline: float) -> tuple[bytes, str, str | None, str]:
    """Return (body, content type, charset, final URL)."""
    request = urllib.request.Request(
        clean_url(url),
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
            "Accept-Language": "en,*;q=0.5",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with _OPENER.open(request, timeout=max(0.1, deadline - time.monotonic())) as response:
            content_type = response.headers.get_content_type()
            if content_type not in HTML_TYPES + TEXT_TYPES and not content_type.startswith("text/"):
                raise ReadError(415, f"Unsupported content type: {content_type}")
            body = bytearray()
            while chunk := response.read1(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ReadError(413, f"Page is larger than {MAX_BYTES} bytes")
                if time.monotonic() > deadline:
                    raise ReadError(504, "Page took too long to download")
            data = bytes(body)
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                unzip = zlib.decompressobj(31)
                data = unzip.decompress(data, MAX_BYTES)
                if unzip.unconsumed_tail:
                    raise ReadError(413, f"Page is larger than {MAX_BYTES} bytes")
            return data, content_type, response.headers.get_content_charset(), response.geturl()
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ReadError(502, f"Website returned HTTP {exc.code}") from exc
    except TimeoutError as exc:
        raise ReadError(504, "Website took too long to respond") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ReadError(504, "Website took too long to respond") from exc
        raise ReadError(502, f"Could not open page: {exc.reason}") from exc
    except (OSError, http.client.HTTPException, zlib.error, ValueError) as exc:
        raise ReadError(502, f"Could not open page: {exc}") from exc


def drop_hidden(page: str | bytes) -> str:
    """Remove elements that visitors cannot see: a page could use them to slip text to the model."""
    tree = trafilatura.load_html(page)
    if tree is None:
        return ""
    for element in list(tree.iter(etree.Element)):
        if element.tag in ("html", "head", "body") or element.getparent() is None:
            continue  # some pages hide the whole body until their scripts have run
        if (
            element.get("hidden", "until-found").strip().lower() != "until-found"
            or element.get("aria-hidden", "").strip().lower() == "true"
            or HIDDEN_STYLE.search(element.get("style", ""))
        ):
            element.drop_tree()
    return html.tostring(tree, encoding="unicode")


def extract(data: bytes, content_type: str, charset: str | None) -> tuple[str, str]:
    """Return (title, markdown)."""
    try:
        text = data.decode(charset) if charset else None
    except (LookupError, UnicodeDecodeError):
        text = None
    if content_type not in HTML_TYPES:
        return "", (text if text is not None else data.decode("utf-8", errors="replace")).strip()
    # Without a usable charset header, trafilatura detects the encoding from the bytes.
    page = drop_hidden(text if text is not None else data)
    options = {"output_format": "markdown", "include_links": True, "include_tables": True, "include_comments": False}
    markdown = trafilatura.extract(page, **options) or trafilatura.extract(page, favor_recall=True, **options) or ""
    metadata = trafilatura.extract_metadata(page)
    title = " ".join((metadata.title or "").split()) if metadata else ""
    return title, markdown.strip()


def forward_target(data: bytes, content_type: str, url: str) -> str | None:
    """Return where an HTML page forwards its visitors (<meta http-equiv="refresh">), if anywhere."""
    if content_type not in HTML_TYPES or b"refresh" not in data.lower():
        return None
    tree = etree.fromstring(data, etree.HTMLParser())
    # In <noscript>, a full page is only turning away browsers without JavaScript; a tiny one has moved.
    where = "" if len(data) < STUB_BYTES else "[not(ancestor::noscript)]"
    for meta in tree.xpath(f"//meta[@http-equiv and @content]{where}") if tree is not None else ():
        match = REFRESH.match(meta.get("content"))
        if meta.get("http-equiv").strip().lower() == "refresh" and match:
            try:
                target = urllib.parse.urldefrag(urllib.parse.urljoin(url, match[2].strip())).url
            except ValueError:
                return None
            return target if target != urllib.parse.urldefrag(url).url else None
    return None


def read(url: str) -> dict[str, object]:
    deadline = time.monotonic() + FETCH_SECONDS
    data, content_type, charset, final_url = fetch(url, deadline)
    forwards = 0
    while target := forward_target(data, content_type, final_url):
        forwards += 1
        if forwards > MAX_FORWARDS:
            raise ReadError(502, "Page forwards too many times")
        data, content_type, charset, final_url = fetch(target, deadline)
    title, markdown = extract(data, content_type, charset)
    if not markdown:
        raise ReadError(422, "Page has no readable text (it may need JavaScript)")
    return {"url": url, "title": title, "length": len(markdown), "markdown": markdown}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        if parts.path == "/health":
            return self._json(200, {"status": "ok"})
        if parts.path.rstrip("/") != "/read":
            return self._json(404, {"error": "Not found"})
        url = query.get("url", [""])[0].strip()
        if not url:
            return self._json(400, {"error": "Missing url parameter"})
        try:
            page = read(url)
        except ReadError as exc:
            return self._json(exc.status, {"error": str(exc)})
        except Exception as exc:  # a page that breaks the extractor must still get an answer
            self.log_error("read failed: %r", exc)
            return self._json(500, {"error": "Could not process page"})
        if query.get("format", [""])[0] == "json":
            return self._json(200, page)
        heading = f"# {page['title']}\n\n" if page["title"] else ""
        self._send(200, "text/markdown", f"{heading}Source: {url}\n\n{page['markdown']}\n")

    def _json(self, status: int, payload: dict[str, object]) -> None:
        self._send(status, "application/json", json.dumps(payload, ensure_ascii=False))

    def _send(self, status: int, content_type: str, text: str) -> None:
        body = text.encode("utf-8", errors="replace")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-") -> None:
        pass  # requested URLs are private; do not log them


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
