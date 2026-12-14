#!/usr/bin/env bash
# WildTrack — local Supabase keep-alive.
#
# Run this from a machine that is already on (task scheduler on Windows,
# a cron line on Linux/macOS). It does exactly what the GitHub Action does,
# so you can use either or both.
#
# Setup
#   1. Deploy the function once:
#        supabase functions deploy keep-alive --no-verify-jwt
#   2. Export the two values (add to ~/.bashrc or your shell profile):
#        export SUPABASE_URL="https://tfwcqwxnbxzijuzgnbso.supabase.co"
#        export SUPABASE_SERVICE_ROLE_KEY="eyJhbG..."
#   3. Run:  bash scripts/supabase-keepalive.sh
#
# Windows task scheduler (run every day at 06:00):
#   schtasks /create /tn "WildTrackKeepAlive" /tr "bash C:\path\to\scripts\supabase-keepalive.sh" /sc daily /st 06:00
#
# Linux/macOS cron (every day at 06:00):
#   0 6 * * * /path/to/scripts/supabase-keepalive.sh >> /tmp/wildtrack-keepalive.log 2>&1

set -uo pipefail

: "${SUPABASE_URL:?Set SUPABASE_URL (Supabase project URL)}"
: "${SUPABASE_SERVICE_ROLE_KEY:?Set SUPABASE_SERVICE_ROLE_KEY (service_role key)}"

URL="${SUPABASE_URL%/}/functions/v1/keep-alive"

code=$(curl -s -o /tmp/wildtrack-keepalive-resp.json -w '%{http_code}' --max-time 25 \
  -X POST "$URL" \
  -H "Authorization: Bearer $SUPABASE_SERVICE_ROLE_KEY" \
  -H "Content-Type: application/json" \
  -d '{}')

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  HTTP $code  $(cat /tmp/wildtrack-keepalive-resp.json 2>/dev/null)"

if [ "$code" != "200" ]; then
  echo "WARNING: keep-alive failed (HTTP $code). If this repeats, the project may pause." >&2
  exit 1
fi
