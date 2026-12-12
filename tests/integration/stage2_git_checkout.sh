#!/bin/bash
set -euo pipefail

[[ ${KVAZAR_STAGE2_DISPOSABLE:-} == yes && $EUID == 0 && $(< /proc/1/comm) == systemd ]] ||
    { echo 'Run only as root in a disposable Debian 13 systemd VM.' >&2; exit 1; }
command -v git >/dev/null || { echo 'Install Git in the test guest first.' >&2; exit 1; }
umask 022

checkout=/opt/kvazar-gateway
runtime=/opt/kvazar-gateway-runtime
config=/etc/kvazar-gateway
for target in "$checkout" "$runtime" "$config" /run/kvazar-gateway /var/lib/kvazar-gateway; do
    [[ ! -e $target && ! -L $target ]] || { echo "Test requires an empty target: $target" >&2; exit 1; }
done

repo=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
work=$(mktemp -d /opt/kvazar-git-test.XXXXXXXX)
author=$work/author
remote=$work/upstream.git
git clone --no-local -- "$repo" "$author"
git -C "$author" switch -C main HEAD
git clone --bare --no-local -- "$author" "$remote"
git clone --no-local --branch main --single-branch --no-tags --no-recurse-submodules \
    --template= -c core.hooksPath=/dev/null -- "$remote" "$checkout"

cd -- "$checkout"
reviewed=$(git -C "$author" rev-parse --verify HEAD)
[[ $(git rev-parse --verify HEAD) == "$reviewed" ]]
unsafe=$(find . \( ! -uid 0 -o ! -gid 0 -o \( \( -type f -o -type d \) -perm /022 \) \) -print -quit)
[[ -z $unsafe ]]
runuser -u nobody -- test ! -w "$checkout"
runuser -u nobody -- test ! -w "$checkout/.git"
runuser -u nobody -- test ! -w "$checkout/install.sh"
runuser -u nobody -- ./install.sh --dry-run
./install.sh
./scripts/doctor.sh

runtime_app=$runtime/app/selection
runtime_core=$runtime/xray/selection
first_app=$(readlink -f "$runtime_app/current")
first_core=$(readlink "$runtime_core")
install -m 0600 "$config/hwid" "$work/hwid-copy"
template=deploy/systemd/kvazar-gateway-xray.service
printf '\n# Synthetic deploy revision\n' >> "$author/$template"
git -C "$author" add -- "$template"
git -C "$author" -c user.name='Kvazar fixture' -c user.email='kvazar@example.invalid' \
    -c commit.gpgsign=false commit -m 'Revise synthetic systemd template'
reviewed_update=$(git -C "$author" rev-parse --verify HEAD)
git -C "$author" push -- "$remote" HEAD:refs/heads/main

changes=$(git status --porcelain=v1 --untracked-files=all --ignored=matching)
[[ -z $changes ]]
git pull --ff-only --no-rebase --no-recurse-submodules origin main
[[ $(git rev-parse --verify HEAD) == "$reviewed_update" ]]
[[ $(readlink -f "$runtime_app/current") == "$first_app" ]]
./install.sh --dry-run
./update.sh
./scripts/doctor.sh
[[ $(readlink -f "$runtime_app/current") != "$first_app" ]]
[[ $(readlink "$runtime_core") == "$first_core" ]]
cmp -s "$config/hwid" "$work/hwid-copy"
cmp "$template" "$runtime_app/current/units/kvazar-gateway-xray.service"
changes=$(git status --porcelain=v1 --untracked-files=all --ignored=matching)
[[ -z $changes ]]

./update.sh --rollback
[[ $(readlink -f "$runtime_app/current") == "$first_app" ]]
[[ $(git rev-parse --verify HEAD) == "$reviewed_update" ]]
./uninstall.sh --purge
printf 'Stage 2 root-owned Git deployment passed with a separate local Git remote.\n'
