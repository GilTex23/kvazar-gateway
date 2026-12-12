#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    printf '%s\n' 'Usage: web-auth.sh bootstrap-issue|recovery-issue|recovery-cancel' >&2
    exit 2
fi

case "$1" in
    bootstrap-issue|recovery-issue|recovery-cancel) ;;
    *) exit 2 ;;
esac

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
deployment="$repo/deploy/compose"
exec docker compose --env-file "$deployment/.env" -f "$deployment/compose.yml" \
    exec -T backend python -m backend.web_auth "$1"
