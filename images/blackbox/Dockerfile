# netmonx-blackbox: blackbox_exporter with netmonX's probe modules (DNS lookup, HTTP, ICMP) built in.
# Build from the repository root: docker build -f images/blackbox/Dockerfile .
FROM prom/blackbox-exporter:v0.30.0

# Set by CI: the release version, or <version>+edge.<sha> for builds of main.
ARG VERSION=
ARG REVISION=unknown
LABEL org.opencontainers.image.title="netmonx-blackbox" \
      org.opencontainers.image.description="blackbox_exporter with the netmonX probe modules" \
      org.opencontainers.image.source="https://github.com/AndyG-0/netmonX" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

COPY config/blackbox/blackbox.yml /etc/blackbox_exporter/config.yml
ENV NETMONX_VERSION=${VERSION}
