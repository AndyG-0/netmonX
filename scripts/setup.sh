#!/usr/bin/env bash
# First-time setup: writes .env, makes the router SSH key, checks the login, puts the router and mesh
# node IPs in SMOKEPING_LOCAL (.env) and saves their SSH host keys in secrets/known_hosts.
#
#   scripts/setup.sh          asks each question (Enter keeps the value in [brackets])
#   scripts/setup.sh --yes    takes every default without asking (detected values, generated passwords)
#
# Safe to run again: it starts from the current .env and only changes what you answer. On the router it only
# runs `nvram get` (read-only), the same as the collector.
# shellcheck disable=SC2016  # single-quoted commands are meant to expand on the router
set -euo pipefail
cd "$(dirname "$0")/.."

yes=false
case ${1:-} in
  -y|--yes) yes=true ;;
  -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) echo "setup.sh: unknown option $1" >&2; exit 2 ;;
esac

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }

# --- .env helpers (values may contain spaces, * and /, so no sed) ---
get_env() { # get_env KEY: current value in .env, or empty
  local line
  while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line == "$1="* ]]; then line=${line#*=}; line=${line%\"}; echo "${line#\"}"; return; fi
  done < .env
}
set_env() { # set_env KEY VALUE: replace the KEY= line, or append it
  local line done=false tmp
  tmp=$(mktemp .env.XXXX)
  while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line == "$1="* ]]; then printf '%s=%s\n' "$1" "$2"; done=true; else printf '%s\n' "$line"; fi
  done < .env > "$tmp"
  $done || printf '%s=%s\n' "$1" "$2" >> "$tmp"
  chmod 600 "$tmp" && mv "$tmp" .env
}
prompt() { # prompt VAR "question" DEFAULT: set VAR to the answer
  local answer=$3
  if ! $yes; then
    read -r -p "$2 [$3]: " answer || true
    answer=${answer:-$3}
  fi
  printf -v "$1" '%s' "$answer"
}
ask() { prompt "$@"; set_env "$1" "${!1}"; } # same, and store it in .env
yesno() { # yesno "question" DEFAULT(y|n): returns 0 for yes
  local answer=$2
  $yes || { read -r -p "$1 [$2]: " answer || true; answer=${answer:-$2}; }
  [[ $answer == [yY]* ]]
}
keep_or() { local v; v=$(get_env "$1"); if [[ -n $v && $v != "$2" ]]; then echo "$v"; else echo "$3"; fi; }

# --- detect what we can ---
gateway() {
  if command -v ip >/dev/null 2>&1; then ip route show default 2>/dev/null | awk '{print $3; exit}'
  else route -n get default 2>/dev/null | awk '/gateway:/{print $2}'; fi
}
host_ip() {
  if command -v ip >/dev/null 2>&1; then
    ip route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}'
  else
    local ifc; ifc=$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')
    [[ -n $ifc ]] && ipconfig getifaddr "$ifc" 2>/dev/null
  fi
}
timezone() {
  if command -v timedatectl >/dev/null 2>&1; then timedatectl show -p Timezone --value 2>/dev/null
  elif [[ -f /etc/timezone ]]; then cat /etc/timezone
  else readlink /etc/localtime 2>/dev/null | sed 's|.*zoneinfo/||'; fi
}

if [[ -f .env ]]; then info "updating the existing .env"
else cp .env.example .env && chmod 600 .env && info "created .env from .env.example"; fi

info "Host"
set_env HOST_UID "$(id -u)"
set_env HOST_GID "$(id -g)"
ask TZ "Time zone" "$(keep_or TZ America/Chicago "$(timezone)")"
myip=$(host_ip || true)
host=; prompt host "This machine's LAN IP (for dashboard links)" "${myip:-127.0.0.1}"

info "Router"
gw=$(gateway || true)
ask ROUTER_HOST "Router IP" "$(keep_or ROUTER_HOST 192.168.50.1 "${gw:-192.168.50.1}")"
ask ROUTER_PORT "Router SSH port (Administration → System)" "$(get_env ROUTER_PORT)"
ask ROUTER_USER "Router admin user name" "$(get_env ROUTER_USER)"

info "Grafana and Speedtest Tracker"
pw=$(get_env GRAFANA_ADMIN_PASSWORD)
[[ -z $pw || $pw == change-me ]] && pw=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
ask GRAFANA_ADMIN_PASSWORD "Grafana admin password" "$pw"
[[ -n $(get_env SPEEDTEST_APP_KEY) ]] || set_env SPEEDTEST_APP_KEY "base64:$(openssl rand -base64 32)"
set_env NETALERTX_URL "http://$host:20211"
set_env SPEEDTEST_APP_URL "http://$host:$(get_env SPEEDTEST_PORT)"
ask ISP_PLAN_DOWN "Download speed you pay for, Mbit/s (empty: skip)" "$(get_env ISP_PLAN_DOWN)"
ask ISP_PLAN_UP "Upload speed you pay for, Mbit/s (empty: skip)" "$(get_env ISP_PLAN_UP)"
profiles=()
yesno "Start NetAlertX for device discovery? (needs host networking)" y && profiles+=(netalertx)
ask NTFY_URL "ntfy topic URL for a weekly digest (empty: no digest)" "$(get_env NTFY_URL)"
[[ -n $NTFY_URL ]] && profiles+=(digest)
set_env COMPOSE_PROFILES "$(IFS=,; echo "${profiles[*]-}")"

info "Router SSH key"
mkdir -p secrets
if [[ -f secrets/router_key ]]; then echo "secrets/router_key exists, keeping it"
else
  ssh-keygen -q -t ed25519 -N '' -C netmonx -f secrets/router_key
  chmod 600 secrets/router_key
  echo
  echo "Paste this line into the router's web UI: Administration → System → Authorized Keys, then Apply."
  echo "Also set Enable SSH to \"LAN only\" (never LAN & WAN)."
  echo
  cat secrets/router_key.pub
  echo
  $yes || read -r -p "Press Enter when done... " _ || true
fi

# The collector checks the router's and mesh nodes' SSH host keys against secrets/known_hosts.
save_host_keys() { # save_host_keys "HOSTS (one per line)"
  local h keys scan
  info "Router host keys (secrets/known_hosts)"
  command -v ssh-keyscan >/dev/null 2>&1 || { warn "ssh-keyscan not found; host keys not saved"; return 0; }
  scan=$(mktemp secrets/known_hosts.XXXX)
  while IFS= read -r h; do
    keys=$(ssh-keyscan -T 5 -p "$ROUTER_PORT" "$h" 2>/dev/null || true)
    if [[ -n $keys ]]; then printf '%s\n' "$keys" >>"$scan"
    else warn "no SSH host key from $h, so the collector won't trust it (a mesh node without SSH: MESH_SSH=false)"; fi
  done <<<"$1"
  sort -u -o "$scan" "$scan"
  if [[ ! -s $scan ]]; then
    rm -f "$scan"
    warn "could not read any host key; the collector will run without checking them"
    return 0
  fi
  if [[ -f secrets/known_hosts ]] && sort -u secrets/known_hosts | cmp -s - "$scan"; then
    rm -f "$scan"
    echo "secrets/known_hosts is up to date"
    return 0
  fi
  echo "Fingerprints (the router's should match what ssh showed on your first login to it):"
  ssh-keygen -lf "$scan" | sed 's/^/   /' || true
  if [[ -f secrets/known_hosts ]]; then
    warn "these differ from secrets/known_hosts. Expected after a router reset, a new mesh node or a firmware"
    warn "update; otherwise another device may be answering for the router."
    yesno "Replace secrets/known_hosts with these keys?" n || { rm -f "$scan"; echo "kept the old keys"; return 0; }
  else
    yesno "Save these keys so the collector checks them?" y || { rm -f "$scan"; return 0; }
  fi
  # Public keys only; readable by the collector's user (HOST_UID).
  chmod 644 "$scan" && mv "$scan" secrets/known_hosts
  echo "saved secrets/known_hosts"
}

ssh_opts=(-o ConnectTimeout=8 -o BatchMode=yes -o StrictHostKeyChecking=accept-new -p "$ROUTER_PORT"
          -i secrets/router_key)
info "Checking the login to $ROUTER_USER@$ROUTER_HOST:$ROUTER_PORT"
if out=$(ssh "${ssh_opts[@]}" "$ROUTER_USER@$ROUTER_HOST" \
           'nvram get productid; nvram get lan_ipaddr; nvram get cfg_device_list' 2>&1); then
  model=$(sed -n 1p <<<"$out") lan=$(sed -n 2p <<<"$out") devices=$(sed -n 3p <<<"$out")
  echo "ok: $model at ${lan:-$ROUTER_HOST}"
  # cfg_device_list: <model>ip>mac>... per node; the main router is in it too.
  hosts=$( (echo "${lan:-$ROUTER_HOST}"; tr '<' '\n' <<<"$devices" | awk -F'>' '$2 ~ /^[0-9.]+$/ {print $2}') \
           | awk '!seen[$0]++')
  echo "router and mesh nodes: $(tr '\n' ' ' <<<"$hosts")"
  # Smokeping pings these every second (plus SMOKEPING_INTERNET).
  set_env SMOKEPING_LOCAL "$(paste -sd' ' - <<<"$hosts")"
  echo "SMOKEPING_LOCAL=$(get_env SMOKEPING_LOCAL) in .env"
  save_host_keys "$( (echo "$ROUTER_HOST"; echo "$hosts") | awk 'NF && !seen[$0]++')"
else
  warn "SSH login failed:"
  printf "   %s\n" "$out" >&2
  warn "Check that SSH is on (LAN only), the port, the user name and the pasted key, then run this again."
fi

# restart: unless-stopped only brings containers back after a crash. After a reboot, Podman needs its
# podman-restart service, and rootless Podman also needs linger, or the containers stop when you log out.
# Only checks; never changes the system.
if command -v podman >/dev/null 2>&1 && command -v systemctl >/dev/null 2>&1; then
  info "Podman restart after reboot"
  if [[ $(id -u) -ne 0 ]]; then
    if [[ $(loginctl show-user "$USER" -p Linger --value 2>/dev/null) != yes ]]; then
      warn "linger is off: your containers stop when you log out. Fix: sudo loginctl enable-linger $USER"
    fi
    systemctl --user is-enabled podman-restart.service >/dev/null 2>&1 \
      || warn "podman-restart.service is not enabled, so nothing starts after a reboot. Fix: systemctl --user enable podman-restart.service"
  else
    systemctl is-enabled podman-restart.service >/dev/null 2>&1 \
      || warn "podman-restart.service is not enabled, so nothing starts after a reboot. Fix: systemctl enable podman-restart.service"
  fi
fi

echo
info "Done. Start with: docker compose pull && docker compose up -d"
echo "Grafana: http://$host:$(get_env GRAFANA_PORT) (user $(get_env GRAFANA_ADMIN_USER))"
