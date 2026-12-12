#!/bin/bash -p
set -euo pipefail
unset CDPATH
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if [[ ${EUID} != 0 || $# != 1 || ( $1 != enable && $1 != disable && $1 != rollback && $1 != publish-ca ) ]]; then
    printf '%s\n' 'Usage: sudo bash scripts/management-web.sh enable|disable|rollback|publish-ca' >&2
    exit 2
fi

scripts=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
for path in "$scripts/${BASH_SOURCE[0]##*/}" "$scripts/common.sh"; do
    [[ -f $path ]] || exit 1
    while :; do
        if [[ -L $path ]] ||
            ! [[ $(/usr/bin/stat -c '%u:%a' -- "$path") =~ ^0:([0-7]{1,4})$ ]] ||
            (( 8#${BASH_REMATCH[1]} & 022 )); then
            printf 'Error: Unsafe installer source at %s. Use a reviewed root-owned deployment copy.\n' "$path" >&2
            exit 1
        fi
        [[ $path == / ]] && break
        path=${path%/*}
        path=${path:-/}
    done
done
# shellcheck source=scripts/common.sh
source "$scripts/common.sh"
umask 077
kvazar_verify_source "$scripts"
/usr/bin/python3 -I -B -c '
import sys
sys.path.insert(0, sys.argv[1])
from scripts.kvazar_install.web import main
raise SystemExit(main())
' "${scripts%/*}" "$1"
