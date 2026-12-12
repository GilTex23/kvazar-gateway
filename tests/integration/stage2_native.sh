#!/bin/bash
set -euo pipefail

[[ ${KVAZAR_STAGE2_DISPOSABLE:-} == yes && $EUID == 0 && $(< /proc/1/comm) == systemd ]] ||
    { echo 'Run only as root in a disposable Debian 13 systemd VM.' >&2; exit 1; }

runtime=/opt/kvazar-gateway-runtime
config=/etc/kvazar-gateway
state=/var/lib/kvazar-gateway
lock=/run/kvazar-gateway-native.lock
unit=/etc/systemd/system/kvazar-gateway-xray.service
drop_in=/etc/systemd/system/kvazar-gateway-.service.d
external_binary=/usr/local/bin/xray
external_assets=/usr/local/share/xray
for target in "$runtime" "$config" "$state" "$unit" "$drop_in" "$external_binary" "$external_assets"; do
    [[ ! -e $target && ! -L $target ]] || { echo "Test requires an empty target: $target" >&2; exit 1; }
done

repo=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
work=$(mktemp -d /opt/kvazar-stage2-test.XXXXXXXX)
chmod 0755 "$work"
cp -r "$repo"/{install.sh,update.sh,uninstall.sh,scripts,agent,deploy,tests/fixtures} "$work/"
cd -- "$work"

expect_failure() {
    if "$@"; then
        printf 'Expected failure from %s\n' "$1" >&2
        exit 1
    fi
}

manifest=deploy/manifests/artifacts.toml
original_lock=$(stat -c '%i %s' "$lock" 2>/dev/null || :)
chmod g+w "$manifest"
expect_failure runuser -u nobody -- ./install.sh --check 2> source-check.log
expect_failure runuser -u nobody -- ./install.sh --dry-run 2> source-plan.log
grep -q 'Unsafe installer source.*artifacts.toml' source-check.log
grep -q 'Unsafe installer source.*artifacts.toml' source-plan.log
chmod g-w "$manifest"
chown nobody -- "$work"
expect_failure runuser -u nobody -- ./install.sh --dry-run 2> source-owner.log
grep -q 'Unsafe installer source' source-owner.log
chown root -- "$work"
runuser -u nobody -- ./install.sh --dry-run > dry-run.log
set +e
runuser -u nobody -- ./install.sh --check > check.log
check_status=$?
set -e
[[ $check_status == 0 || $check_status == 1 ]]
[[ $(stat -c '%i %s' "$lock" 2>/dev/null || :) == "$original_lock" ]]
[[ ! -e $config && ! -e $runtime && ! -e $state ]]

groupadd --system kvazar-agent
expect_failure ./install.sh
[[ ! -e $config && ! -e $runtime && ! -e $state ]]
groupdel kvazar-agent

mkdir -p "$external_assets"
printf 'Foreign installation fixture\n' > "$external_binary"
printf 'Foreign asset fixture\n' > "$external_assets/untouched"
sha256sum "$external_binary" "$external_assets/untouched" > external.sha256
cat /proc/sys/net/ipv4/ip_forward /proc/net/route > network-before

cp "$manifest" original.toml
sed -i 's/^sha256 = "080c7d6b/sha256 = "00000000/' "$manifest"
expect_failure ./install.sh
[[ ! -L $runtime/xray/selection && ! -L $runtime/app/selection ]]
install -m 0600 "$config/hwid" "$config/hwid-test-copy"
mv original.toml "$manifest"

chgrp root -- "$config"
./install.sh --dry-run > partial-state-plan.log
./install.sh
cmp -s "$config/hwid" "$config/hwid-test-copy"
printf 'synthetic settings marker\n' > "$config/user-settings"
printf 'synthetic user profile\n' > "$state/agent/synthetic-profile"
[[ $(stat -c '%a:%U:%G' "$config") == 750:root:kvazar-agent ]]
[[ $(stat -c '%a:%U:%G' "$config/hwid") == 640:root:kvazar-agent ]]
[[ $(stat -c '%a:%U:%G' "$state/agent") == 700:kvazar-agent:kvazar-agent ]]
[[ $(stat -c '%a:%U:%G' "$state/xray") == 750:root:kvazar-xray ]]
runuser -u kvazar-agent -- test -r "$config/hwid"
runuser -u kvazar-agent -- test ! -w "$config/hwid"
runuser -u kvazar-agent -- test ! -x "$state/xray"
runuser -u kvazar-xray -- test ! -r "$config/hwid"
runuser -u kvazar-xray -- test ! -x "$state/agent"
runuser -u kvazar-xray -- test ! -w "$runtime/xray/selection/current/xray"
runuser -u kvazar-agent -- "$runtime/app/selection/current/venv/bin/python" --version
runuser -u nobody -- ./scripts/doctor.sh > unprivileged-doctor.log
./scripts/doctor.sh > doctor.log
grep -q 'HWID: present' doctor.log
chmod o+rx -- "$state/agent"
expect_failure ./scripts/doctor.sh > invalid-data-permissions.log
chmod o-rx -- "$state/agent"
python3 - "$config/hwid" doctor.log unprivileged-doctor.log <<'PY'
import sys
from pathlib import Path

secret = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
assert len(secret) == 64
assert all(secret not in Path(name).read_text(encoding="utf-8") for name in sys.argv[2:])
PY

initial_core=$(readlink "$runtime/xray/selection")
initial_app=$(readlink "$runtime/app/selection")
./install.sh > reinstall.log
[[ $(readlink "$runtime/xray/selection") == "$initial_core" ]]
[[ $(readlink "$runtime/app/selection") == "$initial_app" ]]
cmp -s "$config/hwid" "$config/hwid-test-copy"
grep -q 'synthetic settings marker' "$config/user-settings"
grep -q 'synthetic user profile' "$state/agent/synthetic-profile"
sha256sum --check --quiet external.sha256

flock -x "$lock" /bin/bash -c 'if ./install.sh; then exit 1; fi'
ln -s /dev/null "$unit"
expect_failure ./install.sh
[[ -L $unit ]]
unlink "$unit"
mkdir -- "$drop_in"
printf '[Service]\nNice=1\n' > "$drop_in/10-test.conf"
expect_failure ./scripts/doctor.sh
expect_failure ./update.sh
unlink "$drop_in/10-test.conf"
rmdir -- "$drop_in"

installed_units="$runtime/app/selection/current/units"
SYSTEMD_UNIT_PATH="$installed_units:" systemd-analyze verify "$installed_units"/kvazar-gateway-*
[[ $(systemctl show -p LoadState --value kvazar-gateway-xray.service) == not-found ]]

core="$runtime/xray/selection/current"
runuser -u kvazar-xray -- env XRAY_LOCATION_ASSET="$core" \
    "$core/xray" run -test -config "$work/fixtures/xray-stage2-smoke.json"
./scripts/update-xray.sh --check > release-check.log
grep -q 'Stable:' release-check.log
grep -q 'Pre-release:' release-check.log
./scripts/update-xray.sh --version 26.10.31
[[ $(readlink "$runtime/app/selection") == "$initial_app" ]]
./install.sh > independent-reinstall.log
grep -q 'Retaining installed Xray 26.10.31' independent-reinstall.log

expect_bundle() {
    ./scripts/doctor.sh > bundle.log
    grep -q "^xray: $1," bundle.log
    grep -q "^geoip: $2," bundle.log
    grep -q "^geosite: $3," bundle.log
    [[ $(readlink "$runtime/app/selection") == "$initial_app" ]]
}
expect_bundle 26.10.31 202612012205 202612012205

cp "$manifest" original.toml
sed -i '
/^\[geoip\]/,$ {
    s/202612012205/202611252204/g
    s/9dc8e7de8db8300ce27b606f4a30632265713d2f33bcc568c0d2c44c825c8687/d4ec4c5e5d5a38c1399964ea9fd8c94288426a3b31b483904b67819fc07f4466/
    s/080c7d6bc0244218f978c0cf9f09f170f583ef4929c1b5a35b771b18255e20be/ba10794ee0d5584176b574694ceb508316e9080cd8b9c3e6fd62f441e044f16e/
}' "$manifest"
./scripts/update-geoassets.sh --geoip
expect_bundle 26.10.31 202611252204 202612012205
./scripts/update-geoassets.sh --geosite
expect_bundle 26.10.31 202611252204 202611252204
./scripts/update-xray.sh --rollback > geo-rollback.log
grep -q 'Xray 26.10.31, GeoIP 202611252204, GeoSite 202612012205' geo-rollback.log
expect_bundle 26.10.31 202611252204 202612012205
./scripts/update-xray.sh --rollback
expect_bundle 26.10.31 202611252204 202611252204
printf 'synthetic corruption\n' >> "$core/geosite.dat"
./scripts/update-xray.sh --rollback
expect_bundle 26.10.31 202611252204 202612012205
[[ ! -e $runtime/xray/selection/previous ]]
mv original.toml "$manifest"

cp "$manifest" original.toml
sed -i 's/^sha256 = "9dc8e7de/sha256 = "00000000/' "$manifest"
last_core=$(readlink "$runtime/xray/selection")
expect_failure ./scripts/update-geoassets.sh --geoip
[[ $(readlink "$runtime/xray/selection") == "$last_core" ]]
mv original.toml "$manifest"

template=deploy/systemd/kvazar-gateway-xray.service
cp "$template" original.service
sed -i 's/^ExecStart=.*/ExecStart=/' "$template"
expect_failure ./update.sh
[[ $(readlink "$runtime/app/selection") == "$initial_app" ]]
mv original.service "$template"
printf '\n# Synthetic unit revision\n' >> "$template"
./update.sh
[[ $(readlink "$runtime/app/selection") != "$initial_app" ]]
[[ $(readlink "$runtime/xray/selection") == "$last_core" ]]
printf 'synthetic corruption\n' >> "$runtime/app/selection/current/artifacts.toml"
./update.sh --rollback
cmp "$installed_units/kvazar-gateway-xray.service" "$repo/deploy/systemd/kvazar-gateway-xray.service"

./uninstall.sh
[[ ! -e $runtime ]]
cmp -s "$config/hwid" "$config/hwid-test-copy"
[[ -f $config/user-settings && -f $state/agent/synthetic-profile ]]
sha256sum --check --quiet external.sha256
./install.sh > reinstall-after-uninstall.log
cmp -s "$config/hwid" "$config/hwid-test-copy"
./uninstall.sh --purge
[[ ! -e $config && ! -e $state ]]
for name in kvazar-agent kvazar-xray; do
    if getent passwd "$name" >/dev/null || getent group "$name" >/dev/null; then
        echo 'A managed account or group remained after purge' >&2
        exit 1
    fi
done
sha256sum --check --quiet external.sha256
cat /proc/sys/net/ipv4/ip_forward /proc/net/route | cmp - network-before
printf 'Stage 2 native integration passed. Logs and foreign fixtures retained in the disposable VM.\n'
