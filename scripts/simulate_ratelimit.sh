#!/bin/sh
# Turn the router's cloud rate-limit simulation on or off (Description §3.3: "a documented,
# reversible way to simulate a cloud rate-limit condition").
#
# While the flag exists, the router treats NVIDIA NIM as rate-limited: requests go to local
# Gemma and the routing log shows "simulated": true and rule "1-rate-limit". Nothing is sent
# to NIM, so no real quota is used.
#
# Usage: scripts/simulate_ratelimit.sh on|off|status
#
# Local development: the flag is a file at $ROUTER_RATELIMIT_FLAG
#   (default: state/router/simulate_ratelimit, the router's default).
# Deployed: the router runs in the Cloud Run container, which has no shell, so the flag lives
#   on the Cloud Storage bucket that the container mounts. Set RATELIMIT_FLAG_GCS to the
#   object's gs:// URL and the script uses gcloud. The bucket mount caches metadata, so the
#   router can take a little while to notice the change (measured: on within seconds, off within
#   about a minute).
set -eu

cmd=${1:-status}
here=$(cd "$(dirname "$0")/.." && pwd)
flag=${ROUTER_RATELIMIT_FLAG:-$here/state/router/simulate_ratelimit}
gcs=${RATELIMIT_FLAG_GCS:-}

if [ -n "$gcs" ]; then
  case $cmd in
    on)     printf 'simulated rate limit on since %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
              | gcloud storage cp - "$gcs" && echo "rate-limit simulation ON ($gcs)" ;;
    off)    gcloud storage rm "$gcs" && echo "rate-limit simulation OFF" ;;
    status) if gcloud storage ls "$gcs" >/dev/null 2>&1; then echo ON; else echo OFF; fi ;;
    *)      echo "usage: $0 on|off|status" >&2; exit 2 ;;
  esac
  exit 0
fi

case $cmd in
  on)     mkdir -p "$(dirname "$flag")"
          printf 'simulated rate limit on since %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$flag"
          echo "rate-limit simulation ON ($flag)" ;;
  off)    rm -f "$flag"; echo "rate-limit simulation OFF" ;;
  status) if [ -e "$flag" ]; then echo "ON ($(cat "$flag"))"; else echo OFF; fi ;;
  *)      echo "usage: $0 on|off|status" >&2; exit 2 ;;
esac
