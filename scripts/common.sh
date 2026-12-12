#!/bin/bash

kvazar_error() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

kvazar_verify_source() {
    local scripts=$1 unsafe
    shift
    unsafe=$(/usr/bin/find "$scripts" "${scripts%/*}/deploy" "${scripts%/*}/agent" "$@" \
        \( ! -uid 0 -o -perm /022 -o \( ! -type d ! -type f \) -o -name '*.pyc' \) \
        -print -quit) || kvazar_error 'Could not verify the deployment copy'
    [[ -z $unsafe ]] ||
        kvazar_error "Unsafe installer source at $unsafe. Use a reviewed root-owned deployment copy."
}

kvazar_lock() {
    local path=/run/kvazar-gateway-native.lock owner mode
    owner=$(/usr/bin/stat -c '%u' -- /run)
    mode=$(/usr/bin/stat -c '%a' -- /run)
    [[ -d /run && ! -L /run && $owner == 0 && $(( 8#$mode & 022 )) == 0 ]] ||
        kvazar_error 'Unsafe /run directory'
    if [[ ! -e $path && ! -L $path ]]; then
        (set -o noclobber; : > "$path") 2>/dev/null || true
    fi
    [[ ! -L $path && -f $path && $(/usr/bin/stat -c '%u:%a:%h' -- "$path") == 0:600:1 ]] ||
        kvazar_error 'Unsafe native operation lock'
    exec 9<>"$path"
    /usr/bin/flock -n 9 || kvazar_error 'Another Kvazar native operation holds the lock'
}

kvazar_platform_without_python() {
    local kernel userspace release
    kernel=$(/usr/bin/uname -m)
    userspace=$(/usr/bin/dpkg --print-architecture)
    release=/etc/os-release
    [[ $(/usr/bin/uname -s) == Linux ]] || kvazar_error 'Linux is required'
    if /usr/bin/grep -Eq '^ID="?debian"?$' "$release"; then
        /usr/bin/grep -Eq '^VERSION_ID="?13"?$' "$release" ||
            kvazar_error 'Debian 13 Trixie is required'
        if /usr/bin/grep -q '^VERSION_CODENAME=' "$release"; then
            /usr/bin/grep -Eq '^VERSION_CODENAME="?trixie"?$' "$release" ||
                kvazar_error 'Debian 13 Trixie is required'
        fi
    else
        if ! { /usr/bin/grep -Eq '^ID="?armbian"?$' "$release" &&
            /usr/bin/grep -Eq '^ID_LIKE=.*\bdebian\b' "$release" &&
            /usr/bin/grep -Eq '^VERSION_CODENAME="?trixie"?$' "$release"; }; then
            kvazar_error 'Debian 13 or Armbian based on Trixie is required'
        fi
    fi
    [[ $kernel:$userspace == x86_64:amd64 || $kernel:$userspace == aarch64:arm64 ]] ||
        kvazar_error 'The kernel and userspace must both be ARM64 or both AMD64'
}

kvazar_main() {
    local operation=$1 scripts read_only=0
    shift
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
    unset CDPATH
    umask 077
    scripts=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    case "$operation:${1:-}" in
        *:--help|*:-h|doctor:*|install:--check|install:--dry-run|update:--check|xray:--check) read_only=1 ;;
    esac
    if (( EUID == 0 )) || [[ $operation:${1:-} == install:--check ||
        $operation:${1:-} == install:--dry-run || $operation:${1:-} == update:--check ]]; then
        kvazar_verify_source "$scripts"
    fi
    if (( ! read_only )); then
        [[ $EUID == 0 ]] || kvazar_error 'Run this operation with sudo'
        kvazar_lock
    fi
    if [[ ! -x /usr/bin/python3 ]]; then
        kvazar_platform_without_python
        if (( read_only )); then
            printf '%s\n' 'Platform: supported Debian 13 family; Python: absent.' \
                'Full diagnostics require Python 3.13. Install will prepare the missing dependency.'
            if [[ $operation:${1:-} == install:--dry-run ]]; then
                printf '%s\n' 'Plan: install Python 3.13, then check remaining prerequisites and prepare the native runtime.'
                return 0
            fi
            return 1
        fi
        [[ $operation == install && $# == 0 ]] || kvazar_error 'Install Python 3.13 or run install first'
        [[ -d /run/systemd/system && $(< /proc/1/comm) == systemd ]] ||
            kvazar_error 'Systemd must be running as PID 1'
        local free_kib
        free_kib=$(/usr/bin/df -Pk -- /opt | /usr/bin/awk 'END {print $4}')
        [[ $free_kib =~ ^[0-9]+$ && $free_kib -ge 262144 ]] ||
            kvazar_error 'At least 256 MiB of free space under /opt is required'
        printf '%s\n' 'Preparing missing Debian dependency: python3'
        (
            cd -- / || kvazar_error 'Could not enter the system root'
            /usr/bin/env -i PATH="$PATH" LC_ALL="$LC_ALL" DEBIAN_FRONTEND=noninteractive \
                /usr/bin/apt-get update >/dev/null 2>&1 ||
                kvazar_error 'Could not refresh the Debian package index. Inspect apt locally.'
            /usr/bin/env -i PATH="$PATH" LC_ALL="$LC_ALL" DEBIAN_FRONTEND=noninteractive \
                /usr/bin/apt-get -y --no-install-recommends install python3 >/dev/null 2>&1 ||
                kvazar_error 'Could not install Debian Python'
        ) 9>&-
    fi
    exec /usr/bin/env -i PATH="$PATH" LC_ALL="$LC_ALL" /usr/bin/python3 -I -B -c \
        'import pathlib, runpy, sys; scripts = sys.argv.pop(1); sys.path.extend((scripts, str(pathlib.Path(scripts).parent))); runpy.run_module("kvazar_install", run_name="__main__")' \
        "$scripts" "$operation" "$@"
}
