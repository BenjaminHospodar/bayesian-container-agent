#!/bin/bash
# Live demo driver. Run on the LXC as root from /opt/selfheal. Script: demo/demo-script.md.
#
#   demo/demo.sh preflight   clean stack, pre-build the v2 image, check nothing else is running
#   demo/demo.sh agent       start the BN+MEU agent in the foreground (pane A)
#   demo/demo.sh upstream    1. freeze redis; the webapp shows the errors
#   demo/demo.sh stream      2. two people transcode on jellyfin (legit load, CPU contention)
#   demo/demo.sh deploy      3. roll out the broken webapp:v2 image
#   demo/demo.sh onboard     4a. start a new labelled service the agent has never seen
#   demo/demo.sh kill-new    4b. crash that new service
#   demo/demo.sh status      what is injected, whether it is still in effect, webapp probe
#   demo/demo.sh clear       forget fixed faults and stop the stream (between scenarios)
#   demo/demo.sh cleanup     after the demo: remove the new service, full reset, status
set -euo pipefail
cd "$(dirname "$0")/.."
INJ=./faults/inject.py
DC=(docker compose --project-directory infra -f infra/docker-compose.yml -f demo/onboard.yml)

case "${1:-}" in
  preflight)
    if pgrep -af 'inject\.py run' >/dev/null; then
      echo "an inject.py run is in progress: not touching the stack"; exit 1
    fi
    if pgrep -af 'agent\.loop' >/dev/null; then
      echo "an agent is already running:"; pgrep -af 'agent\.loop'; exit 1
    fi
    "${DC[@]}" rm -sf sessions >/dev/null 2>&1 || true
    unset RESTART_POLICY
    $INJ reset
    $INJ prepare >/dev/null
    for c in webapp postgres redis jellyfin; do
      docker inspect -f "{{.Name}} restart={{.HostConfig.RestartPolicy.Name}} cpus={{.HostConfig.NanoCpus}} image={{.Config.Image}}" "selfheal-$c-1"
    done
    $INJ status
    echo "Grafana: http://10.0.0.224:3000/d/selfheal-testbed  (run this 15+ min before the demo; start the agent 3 min before)"
    ;;
  agent)
    mkdir -p runs
    export PYTHONPATH="${PYTHONPATH:+$PYTHONPATH:}src:."
    exec .venv/bin/python -m agent.loop --audit "runs/demo-$(date +%Y%m%dT%H%M%S).jsonl"
    ;;
  upstream) $INJ inject hang -t redis ;;
  stream)   $INJ inject jellyfin_stream -t jellyfin -p viewers=2 -p mode=transcode ;;
  deploy)   $INJ inject bad_deploy -t webapp ;;
  onboard)  "${DC[@]}" up -d --no-deps sessions ;;
  kill-new) docker kill selfheal-sessions-1 ;;
  status)   $INJ status ;;
  clear)    $INJ revert; $INJ status ;;
  cleanup)
    "${DC[@]}" rm -sf sessions || true
    $INJ reset
    $INJ status
    docker compose ps --format '{{.Service}} {{.Status}}'
    ;;
  *) sed -n '2,15p' "$0"; exit 1 ;;
esac
