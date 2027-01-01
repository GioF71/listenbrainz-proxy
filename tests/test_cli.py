from __future__ import annotations

import pytest

from listenbrainz_proxy.cli import build_parser, resolve_config
from listenbrainz_proxy.proxy import ProxyConfigError
from listenbrainz_proxy.secret import Secret


def test_cli_flags_win_over_environment() -> None:
    args = build_parser().parse_args(
        [
            "--marker",
            "cli-marker",
            "--listen",
            "127.0.0.1:9000",
            "--upstream",
            "https://upstream.test/",
            "--upstream-token",
            "cli-token",
        ]
    )
    config = resolve_config(
        args,
        {
            "LISTENBRAINZ_PROXY_MARKER": "env-marker",
            "LISTENBRAINZ_PROXY_UPSTREAM_TOKEN": "env-token",
            "LISTENBRAINZ_PROXY_UPSTREAM_URL": "https://env.test",
            "LISTENBRAINZ_PROXY_LISTEN": "0.0.0.0:8000",
        },
    )

    assert config.marker == "cli-marker"
    assert (config.host, config.port) == ("127.0.0.1", 9000)
    assert config.upstream == "https://upstream.test"
    assert config.upstream_token == Secret("cli-token")


def test_environment_configures_all_options() -> None:
    args = build_parser().parse_args([])
    config = resolve_config(
        args,
        {
            "LISTENBRAINZ_PROXY_MARKER": "navidrome-proxy",
            "LISTENBRAINZ_PROXY_UPSTREAM_TOKEN": "endpoint-token",
            "LISTENBRAINZ_PROXY_UPSTREAM_URL": "https://multiscrobbler.bustocastle.xyz",
            "LISTENBRAINZ_PROXY_LISTEN": "0.0.0.0:8081",
        },
    )

    assert config.marker == "navidrome-proxy"
    assert (config.host, config.port) == ("0.0.0.0", 8081)
    assert config.upstream == "https://multiscrobbler.bustocastle.xyz"
    assert config.upstream_token == Secret("endpoint-token")


def test_defaults_apply_when_optional_values_are_absent() -> None:
    args = build_parser().parse_args(["--marker", "lms-shared"])
    config = resolve_config(args, {})

    assert (config.host, config.port) == ("127.0.0.1", 8080)
    assert config.upstream == "https://api.listenbrainz.org"
    assert config.upstream_token is None


def test_marker_is_required() -> None:
    args = build_parser().parse_args([])

    with pytest.raises(ProxyConfigError, match="marker is required"):
        resolve_config(args, {})

    with pytest.raises(ProxyConfigError, match="marker is required"):
        resolve_config(args, {"LISTENBRAINZ_PROXY_MARKER": "   "})
