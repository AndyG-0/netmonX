# netmonx-grafana: Grafana with netmonX's datasource, alert rules and dashboards built in.
# Build from the repository root: docker build -f images/grafana/Dockerfile .
# At startup, netmonx-entrypoint.sh fills in the dashboard links (NETALERTX_URL, SPEEDTEST_APP_URL) and,
# with ALERT_NTFY_URL set, sends alerts to ntfy.

# Both dashboard variants (with and without the NetAlertX link), with placeholders for the URLs.
# Base images are pinned by digest (Dependabot's docker ecosystem keeps them current); the tags are for readers.
FROM python:3.12-alpine3.22@sha256:a190708a2dec1bd18b1decb539f8e8f5407abaa9bf39cacda583f7f8c11db322 AS dashboards
WORKDIR /src
COPY scripts/build_dashboards.py scripts/
RUN python3 scripts/build_dashboards.py --out /out/netalertx >/dev/null \
    && python3 scripts/build_dashboards.py --netalertx-url "" --out /out/plain >/dev/null

FROM grafana/grafana:13.4.1@sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7

# Set by CI: the release version, or <version>+edge.<sha> for builds of main.
ARG VERSION=
ARG REVISION=unknown
LABEL org.opencontainers.image.title="netmonx-grafana" \
      org.opencontainers.image.description="Grafana with the netmonX dashboards, alert rules and Prometheus datasource" \
      org.opencontainers.image.source="https://github.com/AndyG-0/netmonX" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

USER root
COPY config/grafana/provisioning /etc/grafana/provisioning
COPY --from=dashboards /out /usr/share/netmonx/dashboards
COPY images/grafana/netmonx-entrypoint.sh images/grafana/ntfy-contact-point.yml /usr/share/netmonx/
# Grafana runs as uid 472 in group 0 (or any uid in group 0): the entrypoint writes the dashboards and the
# optional contact point at startup.
RUN mkdir -p /var/lib/netmonx/dashboards \
    && chown -R 472:0 /var/lib/netmonx \
    && chmod -R g+rwX /var/lib/netmonx /etc/grafana/provisioning/alerting \
    && chmod 755 /usr/share/netmonx/netmonx-entrypoint.sh
ENV NETMONX_VERSION=${VERSION} \
    GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/var/lib/netmonx/dashboards/overview.json \
    GF_ANALYTICS_REPORTING_ENABLED=false
USER 472
ENTRYPOINT ["/usr/share/netmonx/netmonx-entrypoint.sh"]
