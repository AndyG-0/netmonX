#!/usr/bin/env bash
# Collect what's needed to find out why the collector stopped, crashed or went stale, into one text file.
#
#   scripts/diagnose.sh                 write diagnostics/netmonx-diag-<date>.txt
#   scripts/diagnose.sh --since 24h     how far back to read logs (default 72h)
#   scripts/diagnose.sh --stacks        also ask a running collector for its thread and task stacks (USR1/USR2;
#                                       it keeps running). Use this when it is up but stale.
#   scripts/diagnose.sh --stdout        print the report instead of writing a file
#
# Only reads: container state, logs, crash reports, /healthz and a few metrics, kernel OOM messages and
# whether containers come back after a reboot. Changes nothing (--stacks only writes to the collector's log).
# The report holds LAN IPs, MACs and device names from the logs; read it before sharing it.
# Works with docker or podman.
# shellcheck disable=SC2016  # single-quoted commands are meant to expand inside the container
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

PROJECT=${COMPOSE_PROJECT_NAME:-netmonx}
since=72h stacks=false out=file
while (($#)); do
  case $1 in
    --since) since=${2:?--since needs a value, e.g. 24h}; shift ;;
    --stacks) stacks=true ;;
    --stdout) out=stdout ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "diagnose.sh: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done

if command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1; then engine=podman
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then engine=docker
else echo "diagnose.sh: neither podman nor docker is reachable" >&2; exit 1; fi

# Run a command under a heading; failures are recorded, never fatal.
section() { printf '\n===== %s\n' "$1"; }
run() {
  printf '$ %s\n' "$*"
  "$@" 2>&1 || printf '(exit %s)\n' "$?"
}

# Inside the container: fetch a collector URL (the image has python, not curl).
fetch() {
  "$engine" exec "$C" python -c "import sys, urllib.request
try:
    r = urllib.request.urlopen('http://127.0.0.1:9877$1', timeout=5); print(r.status); print(r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code); print(e.read().decode())" 2>&1
}

report() {
  section "netmonX diagnostics"
  echo "time:    $(date -u +%Y-%m-%dT%H:%M:%SZ) (local $(date))"
  echo "host:    $(uname -srm)"
  echo "engine:  $("$engine" --version 2>&1)"
  echo "uptime:  $(uptime)"
  [[ -f .env ]] && echo "version: NETMONX_VERSION=$(grep -E '^NETMONX_VERSION=' .env | cut -d= -f2-)"

  C=$("$engine" ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}}' | grep asus-collector | head -1)
  [[ -n $C ]] || C=$("$engine" ps -a --format '{{.Names}}' | grep asus-collector | head -1)
  if [[ -z $C ]]; then
    section "collector container"
    echo "no asus-collector container found (is the stack up? COMPOSE_PROJECT_NAME=$PROJECT)"
  else
    running=$("$engine" inspect "$C" --format '{{.State.Running}}' 2>/dev/null)

    section "collector container: $C"
    # A format string, not the whole inspect: the environment holds the MQTT password.
    "$engine" inspect "$C" --format 'image={{.Config.Image}} ({{.Image}})
status={{.State.Status}} running={{.State.Running}} exit={{.State.ExitCode}} oom_killed={{.State.OOMKilled}} error={{.State.Error}}
started={{.State.StartedAt}} finished={{.State.FinishedAt}} restarts={{.RestartCount}}
restart_policy={{.HostConfig.RestartPolicy.Name}} memory_limit={{.HostConfig.Memory}} pids_limit={{.HostConfig.PidsLimit}}
log_driver={{.HostConfig.LogConfig.Type}}'
    "$engine" inspect "$C" --format 'health={{if .State.Health}}{{.State.Health.Status}} failing_streak={{.State.Health.FailingStreak}}{{range .State.Health.Log}}
  {{.Start}} exit={{.ExitCode}} {{.Output}}{{end}}{{else}}none{{end}}'
    [[ $running == true ]] && run "$engine" stats --no-stream "$C"

    section "every netmonX container"
    run "$engine" ps -a --filter "label=com.docker.compose.project=$PROJECT" --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'

    if [[ $running == true ]] && $stacks; then
      section "asking the collector for stacks (USR1 threads, USR2 asyncio tasks)"
      run "$engine" kill -s USR1 "$C"
      run "$engine" kill -s USR2 "$C"
      sleep 2
    fi

    section "collector log: warnings and errors, last $since"
    "$engine" logs --since "$since" "$C" 2>&1 \
      | grep -E 'WARNING|ERROR|CRITICAL|Traceback|watchdog|Fatal Python|Segmentation|connecting to|serving metrics' \
      | tail -300
    # With --stacks the dumps just written are at the end of the log.
    tail_n=150; $stacks && tail_n=500
    section "collector log: last $tail_n lines"
    "$engine" logs --tail "$tail_n" "$C" 2>&1

    section "crash reports (watchdog)"
    if [[ $running == true ]]; then
      run "$engine" exec "$C" sh -c 'ls -l /var/lib/netmonx/crash-*.txt 2>/dev/null || echo "none"'
      latest=$("$engine" exec "$C" sh -c 'ls -t /var/lib/netmonx/crash-*.txt 2>/dev/null | head -1')
      if [[ -n $latest ]]; then
        echo; echo "--- newest: $latest"
        "$engine" exec "$C" cat "$latest" 2>&1
      fi
    else
      # Stopped container: read its volume through a throwaway container of the same image (read-only).
      vol=$("$engine" inspect "$C" --format '{{range .Mounts}}{{if eq .Destination "/var/lib/netmonx"}}{{.Name}}{{end}}{{end}}')
      image=$("$engine" inspect "$C" --format '{{.Image}}')
      echo "container not running; reading volume ${vol:-?}"
      if [[ -n $vol ]]; then
        "$engine" run --rm --network none --entrypoint sh -v "$vol:/v:ro" "$image" -c \
          'ls -l /v/crash-*.txt 2>/dev/null || { echo none; exit; }; f=$(ls -t /v/crash-*.txt | head -1); echo; echo "--- newest: $f"; cat "$f"' 2>&1
      fi
    fi

    if [[ $running == true ]]; then
      section "/healthz"
      fetch /healthz
      section "metrics: process, loops and poll state"
      fetch /metrics | grep -E '^(process_|python_info|python_gc_objects_collected|netmonx_collector_(build_info|event_loop|asyncio|poll_loop_heartbeat|ssh_connects|ssh_command_errors)|asus_up|asus_last_poll|asus_poll_errors)' | grep -v '_created'
      echo "(now: $(date +%s))"
    fi
  fi

  section "host: kernel out-of-memory kills, last $since"
  if command -v journalctl >/dev/null 2>&1; then
    journalctl -k --since "-${since}" --no-pager 2>&1 | grep -iE 'out of memory|oom|killed process' | tail -50 || echo "none"
  else
    dmesg 2>&1 | grep -iE 'out of memory|oom|killed process' | tail -50 || echo "none (or dmesg not readable)"
  fi
  command -v free >/dev/null 2>&1 && run free -m

  section "host: do containers come back after a reboot?"
  if [[ $engine == podman ]]; then
    podman info --format 'rootless={{.Host.Security.Rootless}} log_driver={{.Host.LogDriver}} cgroups={{.Host.CgroupsVersion}}'
    if command -v systemctl >/dev/null 2>&1; then
      if [[ $(id -u) -ne 0 ]]; then
        run loginctl show-user "$USER" -p Linger
        run systemctl --user is-enabled podman-restart.service
      else
        run systemctl is-enabled podman-restart.service
      fi
      section "host: system boots, last 5"
      run journalctl --list-boots --no-pager -q | tail -5
    fi
  else
    run systemctl is-enabled docker.service
  fi
}

if [[ $out == stdout ]]; then
  report
else
  mkdir -p diagnostics
  file=diagnostics/netmonx-diag-$(date +%Y%m%d-%H%M%S).txt
  report > "$file" 2>&1
  chmod 600 "$file"
  echo "wrote $file ($(wc -l < "$file" | tr -d ' ') lines). It holds LAN IPs and device names; read it before sharing."
fi
