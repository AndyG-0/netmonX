#!/bin/sh
# netmonx-grafana startup: fill in the dashboard links, add the ntfy contact point if asked, start Grafana.
#   NETALERTX_URL      NetAlertX link on the dashboards; empty leaves the link out
#   SPEEDTEST_APP_URL  Speedtest Tracker link (default http://localhost:18765)
#   ALERT_NTFY_URL     ntfy topic URL that gets every alert; empty: set contact points up in the Grafana UI
#   GF_SECURITY_ADMIN_PASSWORD__FILE  when set, must name a readable file holding a non-blank password
set -eu
src=/usr/share/netmonx/dashboards
dst=/var/lib/netmonx/dashboards
ntfy=/etc/grafana/provisioning/alerting/netmonx-ntfy.yml

die() { echo "netmonx: $*" >&2; exit 1; }

# Fail closed. Grafana's /run.sh exports $(cat FILE) even when cat fails, and Grafana ignores an empty value, so a
# missing, unreadable or blank file would leave admin with Grafana's built-in default password on a fresh volume.
if [ -n "${GF_SECURITY_ADMIN_PASSWORD__FILE+x}" ]; then
  pwfile=$GF_SECURITY_ADMIN_PASSWORD__FILE
  if [ ! -f "$pwfile" ] || [ ! -r "$pwfile" ]; then
    die "admin password file '$pwfile' is missing or unreadable; refusing to start"
  fi
  # Same as /run.sh: command substitution drops trailing newlines; whitespace alone is no password either.
  [ -n "$(tr -d '[:space:]' < "$pwfile")" ] || die "admin password file '$pwfile' is empty; refusing to start"
fi

# Busybox's [ -w ] looks at permission bits only, so a read-only mount still passes. Try a real write.
writable() { touch "$1/.netmonx-probe" 2>/dev/null && rm -f "$1/.netmonx-probe"; }

# A URL as a sed replacement ("|" is the delimiter). Refuse characters that would break the JSON or Markdown.
url() {  # url NAME VALUE
  if printf '%s' "$2" | grep -q '[[:space:]"\\()<>]'; then
    die "$1 must be a plain URL, got '$2'"
  fi
  printf '%s' "$2" | sed 's/[&|]/\\&/g'
}

# dev.sh mounts ready-made dashboards here read-only; use those as they are.
if writable "$dst"; then
  variant=plain
  [ -n "${NETALERTX_URL:-}" ] && variant=netalertx
  netalertx=$(url NETALERTX_URL "${NETALERTX_URL:-}")
  speedtest=$(url SPEEDTEST_APP_URL "${SPEEDTEST_APP_URL:-http://localhost:18765}")
  rm -f "$dst"/*.json
  for f in "$src/$variant"/*.json; do
    sed -e "s|@@NETALERTX_URL@@|$netalertx|g" -e "s|@@SPEEDTEST_APP_URL@@|$speedtest|g" "$f" > "$dst/${f##*/}"
  done
  echo "netmonx: dashboards ready (NetAlertX link: ${NETALERTX_URL:-none}, Speedtest: ${SPEEDTEST_APP_URL:-http://localhost:18765})"
else
  echo "netmonx: $dst is read-only; using the dashboards mounted there"
fi

if writable "${ntfy%/*}"; then
  if [ -n "${ALERT_NTFY_URL:-}" ]; then
    topic=$(url ALERT_NTFY_URL "$ALERT_NTFY_URL")
    sed "s|@@ALERT_NTFY_URL@@|$topic|g" /usr/share/netmonx/ntfy-contact-point.yml > "$ntfy"
    echo "netmonx: alerts go to ntfy"
  else
    rm -f "$ntfy"
  fi
fi

exec /run.sh "$@"
