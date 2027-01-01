# ListenBrainz marker proxy image (`listenbrainz-proxy`).
#
# Required environment variable:
#   LISTENBRAINZ_PROXY_MARKER             marker stamped into additional_info.listening_from
#
# Optional environment variables:
#   LISTENBRAINZ_PROXY_UPSTREAM_TOKEN     token sent upstream as "Authorization: Token ...";
#                                         when unset, the server's header is forwarded
#   LISTENBRAINZ_PROXY_UPSTREAM_URL       upstream ListenBrainz API
#                                         (default: https://api.listenbrainz.org)
#   LISTENBRAINZ_PROXY_LISTEN             bind address inside the container (default: 0.0.0.0:8080)
#
# Example:
#   podman run --rm -p 8080:8080 \
#     -e LISTENBRAINZ_PROXY_MARKER=lms-shared \
#     -e LISTENBRAINZ_PROXY_UPSTREAM_TOKEN=... \
#     listenbrainz-proxy

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LISTENBRAINZ_PROXY_LISTEN=0.0.0.0:8080 \
    LISTENBRAINZ_PROXY_UPSTREAM_URL=https://api.listenbrainz.org

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

# Run unprivileged; the proxy is stateless and writes nothing.
USER 10001:10001
EXPOSE 8080

ENTRYPOINT ["listenbrainz-proxy"]
