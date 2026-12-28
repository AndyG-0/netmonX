# Preview only: the demo stand-ins and the history seed (collector/netmon_collector/preview), plus promtool to
# write the seed's history into Prometheus. Built from the collector folder by .preview/compose.yaml.
# Keep the Prometheus version in step with images/prometheus/Dockerfile (promtool must write blocks it can read).
# Also published as ghcr.io/andyg-0/netmonx-preview-demo for the edge copy (preview.toml [edge]).
# Base images are pinned by digest (Dependabot's docker ecosystem keeps them current); the tags are for readers.
FROM prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c AS prometheus

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
COPY --from=prometheus /bin/promtool /usr/local/bin/promtool
WORKDIR /app
# Standard library only, so no pip install: just the package's own code.
COPY netmon_collector/__init__.py netmon_collector/
COPY netmon_collector/preview netmon_collector/preview
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
# compose.yaml runs every service as 65534 (nobody, also Prometheus's user, so the seed's blocks stay
# Prometheus's to compact and delete), except the speedtest stand-in: it starts as root only to bind port 80,
# then drops to 65534 (fakes.drop_root).
CMD ["sleep", "infinity"]
