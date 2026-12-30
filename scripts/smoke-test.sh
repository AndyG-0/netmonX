#!/usr/bin/env bash
# Start one netmonX image on its own and check that it does its job. CI runs it on every image it builds.
#
#   scripts/smoke-test.sh collector|grafana|prometheus|blackbox IMAGE [VERSION]
#
# VERSION (collector only): the version the image must report in netmonx_collector_build_info.
# ENGINE=podman uses podman instead of docker; SMOKE_PORT picks the host port (default 39000).
set -euo pipefail
cd "$(dirname "$0")/.."

kind=${1:?usage: smoke-test.sh collector|grafana|prometheus|blackbox IMAGE [VERSION]}
image=${2:?usage: smoke-test.sh KIND IMAGE [VERSION]}
version=${3:-}
engine=${ENGINE:-docker}
port=${SMOKE_PORT:-39000}
name=netmonx-smoke-$kind
tmp=$(mktemp -d)

cleanup() { "$engine" rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
trap cleanup EXIT
fail() {
  echo "smoke-test $kind: $*" >&2
  "$engine" logs "$name" 2>&1 | tail -n 40 >&2 || true
  exit 1
}
# wait_for SECONDS COMMAND...: retry COMMAND once a second.
wait_for() {
  local t=$1; shift
  for _ in $(seq "$t"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  return 1
}
run() { "$engine" run -d --name "$name" "$@" >/dev/null; }
json() { python3 -c "import json, sys; d = json.load(sys.stdin); print($1)"; }

case $kind in
  collector)
    # No router: the collector must still start and serve its own metrics.
    ssh-keygen -q -t ed25519 -N '' -f "$tmp/key" && chmod 644 "$tmp/key"
    run -p "127.0.0.1:$port:9877" -e ROUTER_HOST=127.0.0.1 -e ROUTER_KEY_PATH=/key -e MESH_NODES=none \
      -e FAST_INTERVAL=2 -v "$tmp/key:/key:ro" "$image"
    want='^asus_up'
    [[ -n $version ]] && want="netmonx_collector_build_info\{version=\"${version//+/\\+}\"\} 1.0"
    wait_for 30 sh -c "curl -sf localhost:$port/metrics | grep -Eq '$want'" || fail "no metrics matching $want"
    echo "collector: metrics OK"
    ;;

  grafana)
    # A missing, empty or blank admin password file must stop the container, not fall back to Grafana's default
    # password. Bounded by `timeout`: an image without the check would just keep running.
    : > "$tmp/empty" && printf ' \n\n' > "$tmp/blank" && chmod 644 "$tmp/empty" "$tmp/blank"
    for pwcase in missing empty blank; do
      mount=()
      [[ $pwcase != missing ]] && mount=(-v "$tmp/$pwcase:/run/secrets/pw:ro")
      if out=$(timeout 60 "$engine" run --rm "${mount[@]}" -e GF_SECURITY_ADMIN_PASSWORD__FILE=/run/secrets/pw \
        "$image" 2>&1); then
        fail "started with a $pwcase admin password file"
      fi
      grep -q 'refusing to start' <<<"$out" || fail "$pwcase admin password file: no refusal (got: ${out:0:300})"
    done
    echo "grafana: refuses a missing, empty or blank admin password file"

    # The preview's way in: the admin password from a file (GF_SECURITY_ADMIN_PASSWORD__FILE).
    pw=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')  # a throwaway admin password for this run
    printf '%s\n' "$pw" > "$tmp/pw" && chmod 644 "$tmp/pw"
    run -p "127.0.0.1:$port:3000" -v "$tmp/pw:/run/secrets/pw:ro" -e GF_SECURITY_ADMIN_PASSWORD__FILE=/run/secrets/pw \
      -e NETALERTX_URL=http://nas.example:20211 -e SPEEDTEST_APP_URL=http://nas.example:18765 \
      -e ALERT_NTFY_URL=https://ntfy.example/smoke "$image"
    api() { curl -sf --user "admin:$pw" "localhost:$port$1"; }
    wait_for 120 api /api/health || fail "Grafana didn't start"
    want=$(find dashboards -name '*.json' | wc -l | tr -d ' ')
    # Provisioning finishes a moment after the API answers.
    count() { api '/api/search?type=dash-db' | json 'len(d)'; }
    for _ in $(seq 30); do [[ $(count 2>/dev/null) == "$want" ]] && break; sleep 1; done
    [[ $(count) == "$want" ]] || fail "expected $want dashboards"
    for uid in $(api '/api/search?type=dash-db' | json '" ".join(x["uid"] for x in d)'); do
      body=$(api "/api/dashboards/uid/$uid")
      grep -q '@@' <<<"$body" && fail "dashboard $uid still has a placeholder"
    done
    links=$(api /api/dashboards/uid/netmonx-overview | json '" ".join(l.get("url", "") for l in d["dashboard"]["links"])')
    [[ $links == *http://nas.example:20211* && $links == *http://nas.example:18765* ]] || fail "links not filled in: $links"
    rules=$(grep -c '^      - uid:' config/grafana/provisioning/alerting/rules.yml)
    got=$(api /api/v1/provisioning/alert-rules | json 'len(d)')
    [[ $got == "$rules" ]] || fail "expected $rules alert rules, got $got"
    grep -q 'https://ntfy.example/smoke' <<<"$(api /api/v1/provisioning/contact-points)" || fail "ntfy contact point missing"
    echo "grafana: $want dashboards, links filled in, $got alert rules, ntfy contact point"
    ;;

  prometheus)
    "$engine" run --rm --entrypoint promtool "$image" check config /etc/prometheus/prometheus.yml >/dev/null \
      || fail "promtool check config failed"
    run -p "127.0.0.1:$port:9090" "$image"
    wait_for 60 curl -sf "localhost:$port/-/ready" || fail "Prometheus didn't get ready"
    groups=$(curl -sf "localhost:$port/api/v1/rules" | json '" ".join(sorted(g["name"] for g in d["data"]["groups"]))')
    for g in isp_base isp_report recommendations; do
      [[ " $groups " == *" $g "* ]] || fail "rule group $g missing (have: $groups)"
    done
    echo "prometheus: config OK, rule groups: $groups"
    ;;

  blackbox)
    run -p "127.0.0.1:$port:9115" "$image"
    wait_for 30 curl -sf "localhost:$port/config" || fail "blackbox_exporter didn't start"
    config=$(curl -sf "localhost:$port/config")
    for m in dns_lookup http_2xx icmp; do
      grep -Eq "^ +$m:" <<<"$config" || fail "module $m missing"
    done
    # An HTTP probe of blackbox_exporter itself.
    grep -q '^probe_success 1' <<<"$(curl -sf "localhost:$port/probe?module=http_2xx&target=http://127.0.0.1:9115/metrics")" \
      || fail "http_2xx probe failed"
    echo "blackbox: modules dns_lookup, http_2xx, icmp; probe OK"
    ;;

  *) echo "smoke-test.sh: unknown image kind $kind" >&2; exit 2 ;;
esac
