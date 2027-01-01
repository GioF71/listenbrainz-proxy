from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest

from listenbrainz_proxy.proxy import (
    Proxy,
    ProxyConfig,
    ProxyConfigError,
    parse_listen_address,
    rewrite_listen_body,
)
from listenbrainz_proxy.secret import Secret

MARKER = "lms-shared"


def submit_body(*, listening_from: str | None = None) -> bytes:
    info: dict[str, object] = {
        "submission_client": "navidrome",
        "recording_mbid": "rec-1",
        "custom_field": {"keep": True},
    }
    if listening_from is not None:
        info["listening_from"] = listening_from
    return json.dumps(
        {
            "listen_type": "single",
            "payload": [
                {
                    "listened_at": 1_700_000_000,
                    "track_metadata": {
                        "track_name": "Song One",
                        "artist_name": "Artist",
                        "release_name": "Album",
                        "additional_info": info,
                    },
                }
            ],
        }
    ).encode()


@contextmanager
def running_proxy(handler, *, upstream_token: Secret | None = None) -> Iterator[Proxy]:
    proxy = Proxy(
        ProxyConfig(
            marker=MARKER,
            host="127.0.0.1",
            port=0,
            upstream="https://lb.test",
            upstream_token=upstream_token,
        ),
        transport=httpx.MockTransport(handler),
    )
    thread = threading.Thread(target=lambda: proxy.serve_forever(0.05), daemon=True)
    thread.start()
    try:
        yield proxy
    finally:
        proxy.shutdown()
        thread.join(timeout=2)
        proxy.close()


def send(
    proxy: Proxy,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    host, port = proxy.address
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        return (
            response.status,
            {name.lower(): value for name, value in response.getheaders()},
            data,
        )
    finally:
        connection.close()


def test_rewrite_replaces_marker_and_preserves_the_rest() -> None:
    rewritten = json.loads(rewrite_listen_body(submit_body(listening_from="LMS"), MARKER))

    info = rewritten["payload"][0]["track_metadata"]["additional_info"]
    assert info["listening_from"] == MARKER
    assert info["submission_client"] == "navidrome"
    assert info["recording_mbid"] == "rec-1"
    assert info["custom_field"] == {"keep": True}
    assert rewritten["payload"][0]["listened_at"] == 1_700_000_000


def test_rewrite_adds_additional_info_when_missing() -> None:
    body = json.dumps(
        {
            "listen_type": "single",
            "payload": [
                {
                    "listened_at": 1_700_000_000,
                    "track_metadata": {"track_name": "Song", "artist_name": "Artist"},
                }
            ],
        }
    ).encode()

    rewritten = json.loads(rewrite_listen_body(body, MARKER))

    assert rewritten["payload"][0]["track_metadata"]["additional_info"] == {
        "listening_from": MARKER
    }


def test_rewrite_handles_playing_now_shape() -> None:
    body = json.dumps(
        {
            "listen_type": "playing_now",
            "payload": [{"track_metadata": {"track_name": "Song", "artist_name": "Artist"}}],
        }
    ).encode()

    rewritten = json.loads(rewrite_listen_body(body, MARKER))

    assert rewritten["payload"][0]["track_metadata"]["additional_info"]["listening_from"] == MARKER


def test_rewrite_leaves_unexpected_bodies_untouched() -> None:
    for body in (b"not json", b"[]", b'{"payload": []}', b'{"payload": "not a list"}'):
        assert rewrite_listen_body(body, MARKER) == body


def test_submit_listens_is_rewritten_and_forwarded() -> None:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"status": "ok"},
            headers={"Content-Type": "application/json", "Retry-After": "7"},
        )

    with running_proxy(upstream) as proxy:
        status, headers, body = send(
            proxy,
            "POST",
            "/1/submit-listens",
            body=submit_body(listening_from="LMS"),
            headers={"Authorization": "Token secret", "Content-Type": "application/json"},
        )

    assert status == 200
    assert json.loads(body) == {"status": "ok"}
    assert headers["retry-after"] == "7"
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://lb.test/1/submit-listens"
    assert request.headers["Authorization"] == "Token secret"
    forwarded = json.loads(request.content)
    assert (
        forwarded["payload"][0]["track_metadata"]["additional_info"]["listening_from"] == MARKER
    )


def test_other_endpoints_and_queries_pass_through_unchanged() -> None:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"valid": True})

    with running_proxy(upstream) as proxy:
        status, _, body = send(
            proxy,
            "GET",
            "/1/user/gio/listens?max_ts=1700000000&count=10",
            headers={"Authorization": "Token secret"},
        )

    assert status == 200
    assert json.loads(body) == {"valid": True}
    request = seen[0]
    assert request.method == "GET"
    assert request.url.path == "/1/user/gio/listens"
    assert dict(request.url.params) == {"max_ts": "1700000000", "count": "10"}
    assert request.content == b""
    assert request.headers["Authorization"] == "Token secret"


def test_upstream_token_replaces_the_incoming_authorization() -> None:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"valid": True})

    with running_proxy(upstream, upstream_token=Secret("destination-token")) as proxy:
        status, _, _ = send(
            proxy,
            "GET",
            "/1/validate-token",
            headers={"Authorization": "Token placeholder"},
        )

    assert status == 200
    assert seen[0].headers["Authorization"] == "Token destination-token"


def test_upstream_token_is_not_exposed_in_healthz() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:  # pragma: no cover - not called
        raise AssertionError("healthz must not reach upstream")

    with running_proxy(upstream, upstream_token=Secret("destination-token")) as proxy:
        _, _, body = send(proxy, "GET", "/healthz")

    assert b"destination-token" not in body
    assert json.loads(body) == {"ok": True, "marker": MARKER}


def test_healthz_reports_the_marker() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:  # pragma: no cover - not called
        raise AssertionError("healthz must not reach upstream")

    with running_proxy(upstream) as proxy:
        status, headers, body = send(proxy, "GET", "/healthz")

    assert status == 200
    assert headers["content-type"] == "application/json"
    assert json.loads(body) == {"ok": True, "marker": MARKER}


def test_upstream_failure_is_reported_as_bad_gateway() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with running_proxy(upstream) as proxy:
        status, _, body = send(proxy, "GET", "/1/validate-token")

    assert status == 502
    assert json.loads(body) == {"error": "upstream request failed"}


def test_parse_listen_address_accepts_hosts_and_ipv6() -> None:
    assert parse_listen_address("0.0.0.0:8080") == ("0.0.0.0", 8080)
    assert parse_listen_address("[::1]:9000") == ("::1", 9000)

    for value in ("localhost", "localhost:http", ":8080", "localhost:99999"):
        with pytest.raises(ProxyConfigError):
            parse_listen_address(value)


def test_proxy_config_is_validated() -> None:
    with pytest.raises(ProxyConfigError):
        Proxy(ProxyConfig(marker="   ", port=0))
    with pytest.raises(ProxyConfigError):
        Proxy(ProxyConfig(marker="bad marker", port=0))
    with pytest.raises(ProxyConfigError):
        Proxy(ProxyConfig(marker=MARKER, port=0, upstream="ftp://lb.test"))
    with pytest.raises(ProxyConfigError):
        Proxy(
            ProxyConfig(
                marker=MARKER,
                port=0,
                upstream_token=Secret("bad\ntoken"),
            )
        )
