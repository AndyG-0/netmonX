# Pinned by digest (Dependabot's docker ecosystem keeps it current); the tag is for readers.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# Set by CI: the release version, or <version>+edge.<sha> for builds of main.
ARG VERSION=
ARG REVISION=unknown
LABEL org.opencontainers.image.title="netmonx-collector" \
      org.opencontainers.image.description="Read-only SSH collector for stock Asuswrt routers, exposing Prometheus metrics" \
      org.opencontainers.image.source="https://github.com/AndyG-0/netmonX" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

# Debian security fixes released after the base image was built.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 collector
WORKDIR /app
COPY pyproject.toml ./
COPY netmon_collector ./netmon_collector
RUN pip install --no-cache-dir . \
    # Device history (STATE_DIR). Any uid may write: compose runs the container as the host user.
    && mkdir -p /var/lib/netmonx && chmod 1777 /var/lib/netmonx

# OpenSSL's ARM CPU feature probe crashes ("Illegal instruction") in some ARM VMs, e.g. podman on Apple
# Silicon. The collector does little crypto, so plain code paths cost nothing noticeable. Ignored on x86.
# PYTHONFAULTHANDLER: a crash in native code (OpenSSL, cryptography) still prints a Python traceback.
ENV COLLECTOR_VERSION=${VERSION} \
    OPENSSL_armcap=0 \
    PYTHONFAULTHANDLER=1
USER collector
EXPOSE 9877
# /healthz turns 503 when a poll loop or the event loop stops making progress (see watchdog.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9877/healthz', timeout=4)" || exit 1
CMD ["netmon-collector"]
