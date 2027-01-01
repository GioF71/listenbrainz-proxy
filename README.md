# ListenBrainz Proxy

A tiny, stateless reverse proxy that stamps ListenBrainz submissions with an instance
marker. It sits between a music server (LMS, Navidrome, …) and ListenBrainz or a
ListenBrainz-compatible endpoint such as Multi-Scrobbler.

It is designed to work with the
[Subsonic ListenBrainz Adapter](https://github.com/GioF71/subsonic-listenbrainz-adapter).
The proxy's marker identifies the server that produced a listen, so the adapter can exclude
that server's own listens when writing plays back.

## Why

LMS always sends `additional_info.listening_from = "LMS"` and Navidrome always sends
`submission_client = "navidrome"`; neither string is configurable. With two servers of the
same kind there is no way to tell which one produced a listen from the payload alone.

Pointing each server's ListenBrainz endpoint at its own proxy gives every instance a unique
marker:

- the proxy sets `additional_info.listening_from = <marker>` on every listen submitted to
  `POST /1/submit-listens`;
- everything else — headers, query strings, other endpoints, unknown fields and `playing_now`
  payloads — is passed through unchanged;
- the adapter's `exclude_sources` can then skip exactly that instance's own listens. See the
  [Subsonic ListenBrainz Adapter](https://github.com/GioF71/subsonic-listenbrainz-adapter).

The marker also survives Multi-Scrobbler: MS replaces `submission_client` with its own name
but passes unknown `additional_info` fields such as `listening_from` through to ListenBrainz.

## Install

Requires Python 3.11+.

From [PyPI](https://pypi.org/project/listenbrainz-proxy/):

```console
python3 -m venv .venv
.venv/bin/pip install listenbrainz-proxy
.venv/bin/listenbrainz-proxy --version
```

For development from a source checkout:

```console
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/listenbrainz-proxy --marker lms-shared
```

## Usage

```console
listenbrainz-proxy --marker lms-shared --listen 0.0.0.0:8080
```

| Flag | Environment variable | Meaning |
|---|---|---|
| `--marker` | `LISTENBRAINZ_PROXY_MARKER` | Required marker written to `additional_info.listening_from` |
| `--listen` | `LISTENBRAINZ_PROXY_LISTEN` | Bind address (default `127.0.0.1:8080`) |
| `--upstream` | `LISTENBRAINZ_PROXY_UPSTREAM_URL` | Upstream base URL (default `https://api.listenbrainz.org`) |
| `--upstream-token` | `LISTENBRAINZ_PROXY_UPSTREAM_TOKEN` | Token sent upstream, replacing the server's `Authorization` header |

CLI flags win over environment variables.

By default the server's `Authorization` header is forwarded untouched, so the server must hold
the destination's ListenBrainz token. When an upstream token is configured, the proxy replaces
the header with `Authorization: Token <token>` for every upstream request.

### Server configuration

LMS (`lms.conf`):

```ini
listenbrainz-api-base-url = "http://proxy:8080";
```

LMS appends `/1/...` itself.

Navidrome:

```console
ND_LISTENBRAINZ_BASEURL=http://proxy:8080/1/
```

Navidrome `path.Join`s endpoints onto the base URL, so include `/1/`.

Adapter `config.toml` in the
[Subsonic ListenBrainz Adapter](https://github.com/GioF71/subsonic-listenbrainz-adapter):

```toml
[[server]]
name = "lms-shared"
proxy_url = "http://proxy:8080"
exclude_sources = ["lms-shared"]
```

Set `exclude_sources` to the same marker configured on the proxy. When `proxy_url` is set,
`slb doctor` probes `/healthz` and checks that the marker matches the server's effective
`exclude_sources`. This lets the adapter ignore listens exported by this server while still
delivering player listens to it. The adapter's README covers `exclude_sources` and the proxy
check in more detail.

### Upstream through Multi-Scrobbler

The proxy also works in front of a ListenBrainz-compatible endpoint:

```console
listenbrainz-proxy \
  --marker navidrome-proxy \
  --upstream https://multiscrobbler.example.com \
  --upstream-token "$MULTISCROBBLER_ENDPOINT_TOKEN"
```

Then the marker is preserved through Multi-Scrobbler to ListenBrainz.

### Health

```console
$ curl http://127.0.0.1:8080/healthz
{"ok":true,"marker":"lms-shared"}
```

### Security

The proxy sees the `Authorization` token from the server. Keep it on localhost or a trusted
LAN/container network and do not expose the port publicly without authentication. Request
lines and headers are not logged, and configured secrets are scrubbed from log output.

## Docker / Compose

### Published images

Multi-platform images (`linux/amd64`, `linux/arm64/v8`, `linux/arm/v7`) are published to:

- [Docker Hub](https://hub.docker.com/r/giof71/listenbrainz-proxy) as
  `giof71/listenbrainz-proxy`
- [GitHub Container Registry](https://github.com/GioF71/listenbrainz-proxy/pkgs/container/listenbrainz-proxy)
  as `ghcr.io/giof71/listenbrainz-proxy`

Both registries carry the same tags. GitHub Actions publishes them when a `v*` tag is pushed;
the workflow can also be run manually with an explicit tag.

```console
podman pull giof71/listenbrainz-proxy:latest
# or: podman pull ghcr.io/giof71/listenbrainz-proxy:latest
```

The examples below use the Docker Hub name. Substitute `ghcr.io/giof71/listenbrainz-proxy`
to use GHCR.

### Build the image

```console
podman build -t giof71/listenbrainz-proxy:latest .
```

or, with Docker:

```console
docker build -t giof71/listenbrainz-proxy:latest .
```

For an explicit target architecture (for example when building on an ARM host for an amd64
server):

```console
docker build --platform linux/amd64 -t giof71/listenbrainz-proxy:latest .
```

### Run the image

```console
podman run --rm -p 8080:8080 \
  -e LISTENBRAINZ_PROXY_MARKER=lms-shared \
  -e LISTENBRAINZ_PROXY_UPSTREAM_TOKEN=... \
  giof71/listenbrainz-proxy:latest
```

A Compose service is included in [`compose.yaml`](https://github.com/GioF71/listenbrainz-proxy/blob/main/compose.yaml);
configure it with `.env`
(see [`.env.example`](https://github.com/GioF71/listenbrainz-proxy/blob/main/.env.example)):

```console
podman compose up -d listenbrainz-proxy
# or: docker compose up -d listenbrainz-proxy
```

On a shared Compose network servers can reach the proxy at `http://listenbrainz-proxy:8080`
without publishing a host port. For a second server of the same kind, duplicate the service
with a distinct marker and host port. In the image `LISTENBRAINZ_PROXY_LISTEN` defaults to
`0.0.0.0:8080`.

## Development

```console
.venv/bin/pytest
.venv/bin/ruff check src tests
```

Tests are offline: HTTP is exercised through `httpx.MockTransport`.

## Licence

MIT.
