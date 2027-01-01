"""A tiny reverse proxy that stamps ListenBrainz submissions with an instance marker.

Point each server's ListenBrainz endpoint at its own proxy instance:

    LMS:       listenbrainz-api-base-url = "http://proxy:8080"
    Navidrome: ND_LISTENBRAINZ_BASEURL  = "http://proxy:8080/1/"

Every ``POST /1/submit-listens`` is rewritten to set ``additional_info.listening_from``
to the configured marker, while every other endpoint and header is passed through
unchanged.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import urlsplit

import httpx

from .log import redact_url
from .secret import Secret

logger = logging.getLogger("listenbrainz_proxy.proxy")

MARKER_FIELD = "listening_from"
SUBMIT_PATH = "/1/submit-listens"
MAX_BODY_BYTES = 4 * 1024 * 1024

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_REQUEST_DROP = _HOP_BY_HOP | {"host", "content-length", "expect", "accept-encoding"}
_RESPONSE_DROP = _HOP_BY_HOP | {"content-length", "content-encoding"}


@dataclass(slots=True)
class ProxyConfig:
    marker: str
    host: str = "127.0.0.1"
    port: int = 8080
    upstream: str = "https://api.listenbrainz.org"
    timeout: float = 30.0
    # When set, this token replaces the server's Authorization header upstream.
    upstream_token: Secret | None = None


class ProxyConfigError(Exception):
    """Invalid proxy CLI configuration."""


def parse_listen_address(value: str) -> tuple[str, int]:
    """Parse ``HOST:PORT`` (with bracketed IPv6 hosts allowed)."""
    host, sep, port_text = value.rpartition(":")
    if not sep or not host or not port_text.isdigit():
        raise ProxyConfigError(f"listen address must be HOST:PORT, got {value!r}")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port = int(port_text)
    if not 0 <= port <= 65535:
        raise ProxyConfigError(f"listen port must be between 0 and 65535, got {port}")
    return host, port


def validate_config(config: ProxyConfig) -> None:
    if not config.marker.strip():
        raise ProxyConfigError("marker must not be empty")
    if any(character.isspace() for character in config.marker):
        raise ProxyConfigError(f"marker must not contain whitespace: {config.marker!r}")
    parsed = urlsplit(config.upstream)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ProxyConfigError(
            f"upstream must be an http:// or https:// URL, got {config.upstream!r}"
        )
    if config.timeout <= 0:
        raise ProxyConfigError("timeout must be positive")
    if config.upstream_token and any(
        character in config.upstream_token.reveal() for character in "\r\n"
    ):
        raise ProxyConfigError("upstream_token must not contain newlines")


def rewrite_listen_body(body: bytes, marker: str) -> bytes:
    """Set ``additional_info.listening_from`` on every listen in a submit-listens body.

    Unparseable or unexpected bodies are returned untouched so upstream can reject them
    as it normally would; the proxy must never turn a forwarded request into a new error.
    """
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return body
    if not isinstance(payload, dict):
        return body
    listens = payload.get("payload")
    if not isinstance(listens, list):
        return body

    changed = False
    for listen in listens:
        if not isinstance(listen, dict):
            continue
        metadata = listen.get("track_metadata")
        if not isinstance(metadata, dict):
            continue
        additional = metadata.get("additional_info")
        if additional is None:
            additional = {}
            metadata["additional_info"] = additional
        elif not isinstance(additional, dict):
            continue
        if additional.get(MARKER_FIELD) != marker:
            additional[MARKER_FIELD] = marker
            changed = True
    if not changed:
        return body
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class _ProxyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], proxy: Proxy) -> None:
        self.proxy = proxy
        super().__init__(address, _ProxyHandler)


class _ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _ProxyHTTPServer

    def log_message(self, format: str, *args: object) -> None:
        # Never let the stdlib log raw request lines: query strings can carry credentials.
        logger.debug("%s: %s", self.address_string(), redact_url(format % args))

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def _read_body(self) -> bytes:
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        if "chunked" in transfer_encoding:
            chunks: list[bytes] = []
            total = 0
            while True:
                header = self.rfile.readline(65536)
                if not header:
                    raise ValueError("truncated chunked body")
                size_text = header.split(b";", 1)[0].strip()
                try:
                    size = int(size_text, 16)
                except ValueError:
                    raise ValueError("invalid chunk size") from None
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65536)
                        if trailer in {b"\r\n", b"\n", b""}:
                            break
                    break
                total += size
                if total > MAX_BODY_BYTES:
                    raise OverflowError
                chunk = self.rfile.read(size)
                if len(chunk) != size:
                    raise ValueError("truncated chunk")
                chunks.append(chunk)
                self.rfile.read(2)
            return b"".join(chunks)

        length_header = self.headers.get("Content-Length")
        if not length_header:
            return b""
        try:
            length = int(length_header)
        except ValueError:
            raise ValueError("invalid Content-Length") from None
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise OverflowError
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("truncated request body")
        return body

    def _send_json(self, status: int, payload: Mapping[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self, method: str) -> None:
        proxy = self.server.proxy
        parsed = urlsplit(self.path)
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
            self._send_json(400, {"error": "invalid request target"})
            return

        if parsed.path == "/healthz" and method == "GET":
            self._send_json(200, {"ok": True, "marker": proxy.config.marker})
            return

        try:
            body = self._read_body() if method not in {"GET", "HEAD"} else b""
        except OverflowError:
            self.close_connection = True
            self._send_json(413, {"error": "request body too large"})
            return
        except ValueError:
            self.close_connection = True
            self._send_json(400, {"error": "malformed request body"})
            return

        rewritten = body
        if (
            method == "POST"
            and parsed.path.rstrip("/") == SUBMIT_PATH
            and self.headers.get("Content-Encoding", "identity").lower() == "identity"
        ):
            rewritten = rewrite_listen_body(body, proxy.config.marker)

        headers: list[tuple[str, str]] = [
            (name, value)
            for name, value in self.headers.items()
            if name.lower() not in _REQUEST_DROP
        ]
        if proxy.config.upstream_token:
            headers = [(name, value) for name, value in headers if name.lower() != "authorization"]
            headers.append(("Authorization", f"Token {proxy.config.upstream_token.reveal()}"))
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        url = f"{proxy.config.upstream.rstrip('/')}{target}"
        logger.debug("proxy %s %s marker=%s", method, parsed.path, proxy.config.marker)
        try:
            response = proxy._client.request(
                method,
                url,
                headers=headers,
                content=rewritten or None,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "upstream failed for %s %s: %s",
                method,
                parsed.path,
                redact_url(str(exc)),
            )
            self._send_json(502, {"error": "upstream request failed"})
            return

        content = response.content
        self.send_response(response.status_code)
        for name, value in response.headers.multi_items():
            if name.lower() not in _RESPONSE_DROP:
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if method != "HEAD" and content:
            self.wfile.write(content)


class Proxy:
    """Threaded HTTP server wrapper; exposes ``address`` for tests and discovery."""

    def __init__(
        self, config: ProxyConfig, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        validate_config(config)
        self.config = config
        self._client = httpx.Client(transport=transport, timeout=config.timeout)
        try:
            self._httpd = _ProxyHTTPServer((config.host, config.port), self)
        except OSError:
            self._client.close()
            raise

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._httpd.server_address[:2]
        return str(host), int(port)

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._httpd.serve_forever(poll_interval=poll_interval)

    def shutdown(self) -> None:
        self._httpd.shutdown()

    def close(self) -> None:
        self._httpd.server_close()
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
