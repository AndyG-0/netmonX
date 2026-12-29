# netmonx-blackbox: blackbox_exporter with netmonX's probe modules (DNS lookup, HTTP, ICMP) built in.
# Build from the repository root: docker build -f images/blackbox/Dockerfile .
# Pinned by digest (Dependabot's docker ecosystem keeps it current); the tag is for readers.
FROM prom/blackbox-exporter:v0.30.0@sha256:a4b19cef2800d1ab47dd77f7feb9cd9295d45419b0354339f45c912358b5286e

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
# The upstream image runs as root. nobody with group 0 instead: ICMP probes then use unprivileged ping sockets
# (no NET_RAW needed), which the kernel allows for the groups in net.ipv4.ping_group_range. Docker's default is
# every group, podman's is "0 0", so group 0 keeps ICMP working on both.
USER 65534:0
