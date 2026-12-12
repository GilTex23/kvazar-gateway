#!/bin/bash -p
set -euo pipefail
unset CDPATH

entry_dir=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# Guard the project source before loading the common launcher.
if (( EUID == 0 )) || [[ ${1:-} == --check ]]; then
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
kvazar_main update "$@"
