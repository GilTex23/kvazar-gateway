#!/bin/bash -p
set -euo pipefail
unset CDPATH

entry_dir=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# Guard the project source before loading the common launcher.
if (( EUID == 0 )) || [[ ${1:-} == --check || ${1:-} == --dry-run ]]; then
    for source_path in "$entry_dir/${BASH_SOURCE[0]##*/}" "$entry_dir/scripts/common.sh"; do
        [[ -f $source_path ]] || exit 1
        while :; do
            if [[ -L $source_path ]] ||
                ! [[ $(/usr/bin/stat -c '%u:%a' -- "$source_path") =~ ^0:([0-7]{1,4})$ ]] ||
                (( 8#${BASH_REMATCH[1]} & 022 )); then
                printf 'Error: Unsafe installer source at %s. Use a reviewed root-owned deployment copy.\n' "$source_path" >&2
                exit 1
            fi
            [[ $source_path == / ]] && break
            source_path=${source_path%/*}
            source_path=${source_path:-/}
        done
    done
fi
# shellcheck source=scripts/common.sh
source "$entry_dir/scripts/common.sh"
case ${1:-} in
    --adopt-updates) action=adopt ;;
    --repair-update-ssh) action=repair-ssh ;;
    --refresh-update-controller) action=refresh-controller ;;
    --apply-panel-address) action=panel-address ;;
    --prepare-panel-ca) action=prepare-panel-ca ;;
    --rollback-panel-address) action=rollback-panel-address ;;
    --backup) action=backup ;;
    --restore-backup) action=restore-backup ;;
esac
if [[ -n ${action:-} ]]; then
    shift
    [[ $EUID == 0 ]] || kvazar_error 'Run this operation with sudo'
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
    umask 077
    kvazar_verify_source "$entry_dir/scripts" "$entry_dir/agent" "$entry_dir/deploy"
    exec /usr/bin/env -i PATH="$PATH" LC_ALL="$LC_ALL" /usr/bin/python3 -I -B -c '
import sys
sys.path.insert(0, sys.argv.pop(1))
from scripts.kvazar_install.managed_update import main
raise SystemExit(main())
' "$entry_dir" "$action" "$@"
fi
if [[ ${1:-} == --panel ]]; then
    shift
    if [[ ${1:-} == --help || ${1:-} == -h ]]; then
        printf '%s\n' 'Usage: sudo ./install.sh --panel --interface LAN_INTERFACE [--listeners https|http|both] [--hostname NAME] [--port 8443] [--http-port 8080] [--update-source ORIGIN] [--installed-ref COMMIT] [--channel main|dev|stable] [--ssh-config /absolute/path]'
        exit 0
    fi
    [[ $EUID == 0 ]] || kvazar_error 'Run this operation with sudo'
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
    umask 077
    kvazar_platform_without_python
    kvazar_verify_source "$entry_dir/scripts" "$entry_dir/backend" "$entry_dir/frontend"
    [[ -d /run/systemd/system && $(< /proc/1/comm) == systemd ]] ||
        kvazar_error 'Systemd must be running as PID 1'
    if [[ ! -x /usr/bin/python3 ]]; then
        /usr/bin/env -i PATH="$PATH" DEBIAN_FRONTEND=noninteractive /usr/bin/apt-get update
        /usr/bin/env -i PATH="$PATH" DEBIAN_FRONTEND=noninteractive /usr/bin/apt-get -y --no-install-recommends install python3
    fi
    exec /usr/bin/env -i PATH="$PATH" LC_ALL="$LC_ALL" /usr/bin/python3 -I -B -c '
import sys
sys.path.insert(0, sys.argv.pop(1))
from scripts.kvazar_install.panel import main
raise SystemExit(main())
' "$entry_dir" "$@"
fi
kvazar_main install "$@"
