#!/bin/bash
set -euo pipefail

[[ ${KVAZAR_UPDATE_SSH_DISPOSABLE:-} == yes && $EUID == 0 ]] ||
    { echo 'Run only in an explicitly disposable Debian test environment.' >&2; exit 1; }
for namespace in mnt net; do
    current=$(readlink "/proc/self/ns/$namespace")
    system=$(readlink "/proc/1/ns/$namespace")
    [[ $current != "$system" ]] || { echo "Missing private $namespace namespace." >&2; exit 1; }
done
for tool in git ip ssh sshd ssh-keygen unshare; do
    command -v "$tool" >/dev/null || { echo "Missing test dependency: $tool" >&2; exit 1; }
done
export PYTHONDONTWRITEBYTECODE=1
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
mount --make-rprivate /
ip link set lo up

work=$(mktemp -d /var/tmp/kvazar-update-ssh.XXXXXXXX)
mounts=()
sshd_pid=
cleanup() {
    if [[ -n $sshd_pid ]]; then
        kill "$sshd_pid" 2>/dev/null || true
        wait "$sshd_pid" 2>/dev/null || true
    fi
    local index
    for (( index=${#mounts[@]}-1; index>=0; index-- )); do
        umount "${mounts[index]}" || return
    done
    rm -rf -- "$work"
}
trap cleanup EXIT

for target in /opt /etc /var/lib /usr/local/bin; do
    layer=$work/${target//\//_}
    mkdir -p "$layer/upper" "$layer/work"
    mount -t overlay overlay -o "lowerdir=$target,upperdir=$layer/upper,workdir=$layer/work" "$target"
    mounts+=("$target")
done
mount -t tmpfs -o mode=0755 tmpfs /run
mounts+=(/run)
for target in /opt/kvazar-gateway-runtime /etc/kvazar-gateway /etc/kvazar-web /var/lib/kvazar-gateway /usr/local/bin/kvazar-gateway; do
    [[ ! -e $target && ! -L $target ]] || { echo 'The test requires an empty deployment.' >&2; exit 1; }
done
mkdir -m 0755 /run/sshd /etc/kvazar-web
if ! getent passwd sshd >/dev/null; then
    useradd --system --no-create-home --home-dir /run/sshd --shell /usr/sbin/nologin sshd
fi
# Use a synthetic account record in the private /etc layer; sshd admits public keys only.
usermod --password 'synthetic-no-login-password' root
fixture=$(mktemp -d /opt/kvazar-ssh-fixture.XXXXXXXX)
for key in host deploy-key wrong-key; do
    ssh-keygen -q -t ed25519 -N '' -f "$fixture/$key"
done
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
printf '[127.0.0.1]:%s %s\n' "$port" "$(cat "$fixture/host.pub")" > "$fixture/known-hosts"
touch "$fixture/empty-known-hosts"
cat > "$fixture/sshd.conf" <<EOF
ListenAddress 127.0.0.1
Port $port
HostKey $fixture/host
PidFile $fixture/sshd.pid
AuthorizedKeysFile $fixture/deploy-key.pub
AllowUsers root
PermitRootLogin prohibit-password
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
EOF
config="$fixture/update ssh.conf"
cat > "$config" <<EOF
Host 127.0.0.1
  IdentitiesOnly yes
  IdentityFile $fixture/deploy-key
  UserKnownHostsFile $fixture/known-hosts
  GlobalKnownHostsFile /dev/null
  StrictHostKeyChecking no
  BatchMode no
EOF
sed 's|/deploy-key$|/wrong-key|' "$config" > "$fixture/auth-fail.conf"
sed 's|/known-hosts$|/empty-known-hosts|' "$config" > "$fixture/host-fail.conf"
chmod 0600 "$config" "$fixture/"*.conf
"$(command -v sshd)" -D -e -f "$fixture/sshd.conf" > "$fixture/sshd.log" 2>&1 &
sshd_pid=$!
for (( attempt=0; attempt<50; attempt++ )); do
    kill -0 "$sshd_pid" || { cat "$fixture/sshd.log" >&2; exit 1; }
    if [[ -s $fixture/sshd.pid ]]; then break; fi
    sleep 0.1
done
[[ -s $fixture/sshd.pid ]]

export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
remote=$fixture/remote.git
source="ssh://root@127.0.0.1:$port$remote"
git init -q --initial-branch=main --object-format=sha256 "$remote"
git -C "$remote" config user.name Fixture
git -C "$remote" config user.email fixture@example.invalid
PYTHONPATH=$repo python3 - "$remote" <<'PY'
import sys
from pathlib import Path
from scripts.kvazar_install.update_source import FORMATS

for name in FORMATS:
    path = Path(sys.argv[1]) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Synthetic installed content\n", encoding="utf-8")
PY
git -C "$remote" add .
git -C "$remote" commit -qm 'Synthetic installed revision'
baseline=$(git -C "$remote" rev-parse HEAD)
PYTHONPATH=$repo python3 - "$repo" "$remote" "$source" "$baseline" <<'PY'
import sys
from dataclasses import asdict
from pathlib import Path

from scripts.kvazar_install.managed_update import Release, Selection, Update, install_cli, install_controller, save
from scripts.kvazar_install.native import Paths
from scripts.kvazar_install.storage import Store, ensure_owned_dir
from scripts.kvazar_install.update_source import formats

repo, remote, source, baseline = sys.argv[1:]
paths = Paths()
for path, mode in paths.managed.items():
    ensure_owned_dir(path, mode)
manager = Update(paths)

def selected_fixture(store: Store) -> str:
    store.prepare()
    release = store.stage(lambda path: (path / "fixture").write_text("Synthetic selection\n", encoding="utf-8"))
    store.select(release, None)
    return release.name

app = selected_fixture(manager.app)
web = selected_fixture(manager.web)
ca = paths.config / "unused-ca.crt"
ca.touch(mode=0o600)
install_controller(Path(repo), paths)
install_cli(Path(repo))
save(manager.state, asdict(Selection(Release(baseline, app, web))))
save(manager.settings, {"source": source, "channel": "main", "ca": str(ca), "formats": formats(Path(remote))})
PY
printf 'Synthetic incompatible release\n' >> "$remote/backend/requirements.txt"
git -C "$remote" commit -qam 'Change a persistent format'
candidate=$(git -C "$remote" rev-parse HEAD)
git -C "$remote" tag v1.0.0
checkout=$fixture/protected-checkout
git init -q --object-format=sha256 "$checkout"
git -C "$checkout" remote add origin "$source"
git -C "$checkout" config core.sshCommand "/usr/bin/ssh -F '$config'"
if [[ $(git -C "$checkout" ls-remote origin refs/heads/main) != "$candidate"$'\t'refs/heads/main ]]; then
    cat "$fixture/sshd.log" >&2
    exit 1
fi

installer=$repo/install.sh
cli=/usr/local/bin/kvazar-gateway
state=/etc/kvazar-gateway/app-deployment.json
settings=/etc/kvazar-gateway/app-update-source.json
cp "$state" "$fixture/expected-deployment.json"
app_link=/opt/kvazar-gateway-runtime/app/selection/current
web_link=/etc/kvazar-web/deployment/selection/current
installed_app=$(readlink -f "$app_link")
installed_web=$(readlink -f "$web_link")
controller=/opt/kvazar-gateway-runtime/update-controller/scripts/kvazar_install/update_source.py
printf '\n# Synthetic older controller copy\n' >> "$controller"

expect_update_failure() {
    local expected=$1
    shift
    if GIT_SSH_COMMAND=false "$cli" update "$@" > "$fixture/update.out" 2>&1; then
        echo 'Update unexpectedly succeeded.' >&2
        exit 1
    fi
    grep -Fq "$expected" "$fixture/update.out" || { cat "$fixture/update.out" >&2; exit 1; }
    if grep -Fq "$fixture" "$fixture/update.out" || grep -Fq "$source" "$fixture/update.out"; then
        echo 'Update exposed the configured transport path.' >&2
        exit 1
    fi
    if grep -Fq '"result": "switching"' "$fixture/update.out"; then
        echo 'Update tried to switch releases before compatibility preflight passed.' >&2
        exit 1
    fi
    cmp "$state" "$fixture/expected-deployment.json"
    [[ $(readlink -f "$app_link") == "$installed_app" ]]
    [[ $(readlink -f "$web_link") == "$installed_web" ]]
}

expect_update_failure 'SSH host-key verification failed'
"$installer" --repair-update-ssh --ssh-config "$fixture/host-fail.conf"
cmp "$controller" "$repo/scripts/kvazar_install/update_source.py"
expect_update_failure 'SSH host-key verification failed'
[[ ! -s $fixture/empty-known-hosts ]]
"$installer" --repair-update-ssh --ssh-config "$fixture/auth-fail.conf"
expect_update_failure 'SSH authentication failed'
"$installer" --repair-update-ssh --ssh-config "$config"
"$installer" --repair-update-ssh --ssh-config "$config"
expect_update_failure 'persistent format outside the live-update compatibility contract'
grep -Fq "$candidate" "$fixture/update.out"
expect_update_failure 'persistent format outside the live-update compatibility contract' v1.0.0
expect_update_failure 'different Git object format' '0000000000000000000000000000000000000000'

PYTHONPATH=$repo python3 - "$settings" "$source" "$config" "$fixture" <<'PY'
import json
import sys
from pathlib import Path

from scripts.kvazar_install.artifacts import InstallError
from scripts.kvazar_install.update_source import git

settings, source, config, fixture = sys.argv[1:]
settings_data = json.loads(Path(settings).read_text(encoding="utf-8"))
assert settings_data["ssh_config"] == config and settings_data["source"] == source
assert settings_data["channel"] == "main"
local = Path(fixture) / "sha1-mismatch"
local.mkdir()
git(local, "init", "--quiet", "--object-format=sha1")
git(local, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
    "commit", "--quiet", "--allow-empty", "-m", "SHA-1 fixture")
try:
    git(local, "fetch", "--", source, "refs/heads/main", ssh_config=Path(config))
except InstallError as error:
    assert str(error) == "Git object-format negotiation failed for the trusted update source", error
else:
    raise RuntimeError("Mismatched object formats unexpectedly succeeded")
PY
printf '%s\n' 'Dedicated SSH config, repair, SHA-256 compatibility preflight and sanitized failures passed.'
