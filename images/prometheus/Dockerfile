# netmonx-prometheus: Prometheus with netmonX's scrape config and recording rules built in.
# Build from the repository root: docker build -f images/prometheus/Dockerfile .
FROM prom/prometheus:v3.15.0

# Set by CI: the release version, or <version>+edge.<sha> for builds of main.
ARG VERSION=
ARG REVISION=unknown
LABEL org.opencontainers.image.title="netmonx-prometheus" \
      org.opencontainers.image.description="Prometheus with the netmonX scrape config and recording rules" \
      org.opencontainers.image.source="https://github.com/AndyG-0/netmonX" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

COPY config/prometheus/prometheus.yml /etc/prometheus/prometheus.yml
COPY config/prometheus/rules /etc/prometheus/rules
# Speedtest Tracker on the compose network (prometheus.yml), or on pasta for rootless podman 4
# (prometheus-pasta.yml, picked by docker-compose.podman.yml).
COPY config/prometheus/speedtest/bridge.yml /etc/prometheus/scrape.d/speedtest.yml
COPY config/prometheus/speedtest/pasta.yml /etc/prometheus/scrape-pasta.d/speedtest.yml
USER root
RUN sed 's|/etc/prometheus/scrape.d/|/etc/prometheus/scrape-pasta.d/|' /etc/prometheus/prometheus.yml \
      > /etc/prometheus/prometheus-pasta.yml \
    && grep -q scrape-pasta.d /etc/prometheus/prometheus-pasta.yml
USER nobody
ENV NETMONX_VERSION=${VERSION}
CMD ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus", \
     "--storage.tsdb.retention.time=365d"]
