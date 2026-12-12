#!/bin/bash -p
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
runtime=/opt/kvazar-gateway-runtime
case ${1:-} in
    update|rollback)
        (( EUID == 0 )) || { printf 'Run this operation with sudo.\n' >&2; exit 1; }
        controller=$runtime/update-controller
        [[ -f $controller/scripts/kvazar_install/managed_update.py ]] ||
            { printf 'Adopt the managed update workflow using install.sh --adopt-updates.\n' >&2; exit 1; }
        exec /usr/bin/python3 -I -B -c '
import sys
sys.path.insert(0, sys.argv.pop(1))
from scripts.kvazar_install.managed_update import main
raise SystemExit(main())
' "$controller" "$@"
        ;;
    *)
        exec "$runtime/app/selection/current/venv/bin/kvazar-gateway" "$@"
        ;;
esac
