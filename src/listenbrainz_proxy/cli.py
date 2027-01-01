"""Command line entry point for the ListenBrainz marker proxy."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Mapping, Sequence

from . import __version__
from .log import setup_logging
from .proxy import Proxy, ProxyConfig, ProxyConfigError, parse_listen_address
from .secret import Secret

MARKER_ENV = "LISTENBRAINZ_PROXY_MARKER"
LISTEN_ENV = "LISTENBRAINZ_PROXY_LISTEN"
UPSTREAM_ENV = "LISTENBRAINZ_PROXY_UPSTREAM_URL"
TOKEN_ENV = "LISTENBRAINZ_PROXY_UPSTREAM_TOKEN"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="listenbrainz-proxy",
        description="Reverse proxy that stamps ListenBrainz submissions with an instance marker.",
    )
    parser.add_argument("--version", action="version", version=f"listenbrainz-proxy {__version__}")
    parser.add_argument(
        "--marker",
        default=None,
        help=(
            "value written to additional_info.listening_from "
            "(default: $LISTENBRAINZ_PROXY_MARKER)"
        ),
    )
    parser.add_argument(
        "--listen",
        default=None,
        metavar="HOST:PORT",
        help=(
            "address to listen on (default: $LISTENBRAINZ_PROXY_LISTEN or 127.0.0.1:8080)"
        ),
    )
    parser.add_argument(
        "--upstream",
        default=None,
        help=(
            "ListenBrainz API base URL to forward to (default: "
            "$LISTENBRAINZ_PROXY_UPSTREAM_URL or https://api.listenbrainz.org)"
        ),
    )
    parser.add_argument(
        "--upstream-token",
        default=None,
        help=(
            "token sent upstream as 'Authorization: Token …', replacing the server's header "
            "(default: $LISTENBRAINZ_PROXY_UPSTREAM_TOKEN; otherwise the incoming header is "
            "forwarded)"
        ),
    )
    return parser


def resolve_config(
    args: argparse.Namespace, env: Mapping[str, str] | None = None
) -> ProxyConfig:
    """Resolve CLI flags and environment variables into a validated proxy configuration."""
    environment = os.environ if env is None else env

    marker = args.marker if args.marker is not None else environment.get(MARKER_ENV)
    if not marker or not str(marker).strip():
        raise ProxyConfigError("marker is required (--marker or LISTENBRAINZ_PROXY_MARKER)")

    listen = args.listen or environment.get(LISTEN_ENV) or "127.0.0.1:8080"
    upstream = (
        args.upstream or environment.get(UPSTREAM_ENV) or "https://api.listenbrainz.org"
    )
    token_value = (
        args.upstream_token
        if args.upstream_token is not None
        else environment.get(TOKEN_ENV)
    )
    token = Secret(str(token_value).strip()) if token_value and str(token_value).strip() else None

    host, port = parse_listen_address(str(listen))
    return ProxyConfig(
        marker=str(marker).strip(),
        host=host,
        port=port,
        upstream=str(upstream).rstrip("/"),
        upstream_token=token,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = resolve_config(args)
        secrets = (config.upstream_token.reveal(),) if config.upstream_token else ()
        setup_logging(secrets=secrets)
        proxy = Proxy(config)
    except ProxyConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"proxy error: {exc}", file=sys.stderr)
        return 1

    with proxy:
        host, port = proxy.address
        print(
            f"proxy listening on http://{host}:{port} "
            f"marker={config.marker!r} upstream={config.upstream}",
            flush=True,
        )
        with contextlib.suppress(KeyboardInterrupt):
            proxy.serve_forever()
    return 0
