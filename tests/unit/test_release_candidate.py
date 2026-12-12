import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.kvazar_agent import local_dns, management_worker, runtime
from agent.kvazar_agent.management_worker import HostMeasurements
from agent.kvazar_agent.model import Object, canonical, empty_state
from agent.kvazar_agent.subscription import quota
from backend.auth import Auth
from scripts import release
from scripts.kvazar_install import backup, storage
from scripts.kvazar_install.artifacts import InstallError


def test_host_samples_distinguish_zero_rate_reset_and_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    link = tmp_path / "net/lan0"
    proc.mkdir()
    (link / "statistics").mkdir(parents=True)
    (link / "ifindex").write_text("7\n", encoding="utf-8")
    (proc / "meminfo").write_text("MemTotal: 1024 kB\nMemAvailable: 256 kB\n", encoding="utf-8")
    (proc / "uptime").write_text("416.02 300.99\n", encoding="utf-8")
    ticks = iter([70, 71, 75, 80, 135])
    monkeypatch.setattr(management_worker, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    samples = HostMeasurements(tmp_path, proc, tmp_path / "net")

    def counters(cpu: str, rx: int, tx: int) -> None:
        (proc / "stat").write_text(cpu + "\n", encoding="utf-8")
        for key, value in (("rx_bytes", rx), ("tx_bytes", tx)):
            (link / f"statistics/{key}").write_text(str(value), encoding="utf-8")

    counters("cpu 10 0 10 80 0 0 0 0", 40, 100)
    first, _ = samples.sample("lan0")
    assert first["cpu_pct"] is None and first["traffic"]["rx_bps"] is None
    assert first["memory"] == {"used_bytes": "786432", "total_bytes": "1048576"}
    assert first["uptime_seconds"] == 416
    counters("cpu 20 0 20 160 0 0 0 0", 40, 150)
    assert samples.sample("lan0") == (first, 1)
    second, _ = samples.sample("lan0")
    assert second["cpu_pct"] == 20
    assert (second["traffic"]["rx_bps"], second["traffic"]["tx_bps"]) == (0, 80)
    counters("cpu 25 0 25 210 0 0 0 0", 1, 2)
    reset, _ = samples.sample("lan0")
    assert reset["traffic"]["rx_bytes"] == "1" and reset["traffic"]["rx_bps"] is None
    (proc / "meminfo").unlink()
    stale, _ = samples.sample("lan0")
    assert stale["cpu_pct"] is None and stale["memory"] is None
    assert stale["traffic"]["tx_bytes"] == "2" and stale["traffic"]["tx_bps"] is None


def test_history_is_shared_bounded_and_stale_without_advancing_sample_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = SimpleNamespace(now=60.0)
    monkeypatch.setattr(management_worker, "time", SimpleNamespace(monotonic=lambda: clock.now))
    samples = HostMeasurements(tmp_path, tmp_path, tmp_path)
    _, _, empty = samples.snapshot()
    assert empty["age_seconds"] is None and not empty["stale"] and not empty["points"]
    monkeypatch.setattr(samples, "link", lambda interface: (5, 2**64 - 1, 0))
    for _ in range(samples.CAPACITY + 5):
        samples.sample("lan0")
        clock.now += samples.INTERVAL
    latest, _, history = samples.snapshot()
    _, _, second = samples.snapshot()
    assert history == second
    assert len(history["points"]) == history["capacity"] == 180
    assert not history["stale"]
    assert latest is not None and latest["traffic"]["rx_bytes"] == str(2**64 - 1)
    clock.now += 12
    assert samples.snapshot()[2]["stale"]
    monkeypatch.setattr(samples, "link", lambda interface: (5, 0, 0))
    samples.sample("lan0")
    point = samples.snapshot()[2]["points"][-1]
    assert point["gap_before"] and point["counter_reset"] and point["rx_bps"] is None
    assert not list(tmp_path.iterdir())


def test_quota_preserves_zero_unlimited_unknown_and_large_integer_totals() -> None:
    def unpack(value: str, provider: str = "generic") -> Object:
        result = quota({"subscription-userinfo": value}, 100, provider)
        assert result is not None
        return result

    assert unpack("total=0")["limit_bytes"] == "0"
    assert not unpack("total=0")["unlimited"]
    assert unpack("total=0", "remnawave")["unlimited"]
    assert unpack("total=unlimited")["unlimited"]
    measured = unpack(f"upload={2**64 - 1}; download={2**64 - 1}")
    assert measured["used_bytes"] == str(2 * (2**64 - 1))
    assert measured["limit_bytes"] is None and not measured["unlimited"]


@pytest.mark.parametrize("method", ["ICMP", "TCP", "HTTPS_HEAD", "HTTPS_GET"])
def test_probe_dispatch_and_timeout(method: str, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = {
        "endpoint_id": "test-node",
        "address": "192.0.2.2",
        "port": 443,
        "outbound": {"tag": "fixture"},
        "target": {"host": "probe.example.invalid"},
    }
    invocations = []

    def latency(*arguments: object) -> float:
        invocations.append(arguments[:-1])
        return 2.125

    monkeypatch.setattr(runtime, "icmp_latency", latency)
    monkeypatch.setattr(runtime, "tcp_latency", latency)
    monkeypatch.setattr(runtime, "proxied_latency", latency)
    result = runtime.measure_endpoint(plan, method)
    assert result["status"] == "OK" and result["latency_ms"] == 2.1
    assert invocations == [
        {
            "ICMP": ("192.0.2.2",),
            "TCP": ("192.0.2.2", 443),
            "HTTPS_HEAD": (plan["outbound"], plan["target"], "HEAD"),
            "HTTPS_GET": (plan["outbound"], plan["target"], "GET"),
        }[method]
    ]

    def timeout(*_: object) -> float:
        raise TimeoutError

    monkeypatch.setattr(runtime, "icmp_latency", timeout)
    monkeypatch.setattr(runtime, "tcp_latency", timeout)
    monkeypatch.setattr(runtime, "proxied_latency", timeout)
    assert runtime.measure_endpoint(plan, method)["status"] == "TIMEOUT"
    rejected = {**plan, "reason_code": "UNSUPPORTED_TRANSPORT"}
    assert runtime.measure_endpoint(rejected, method)["status"] == "UNAVAILABLE"


@pytest.mark.skipif(os.name != "posix", reason="Native ownership and fsync")
def test_portable_restore_on_fresh_state_and_safe_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    source, target = (tmp_path / name for name in ("source", "target"))
    for folder in (source, target):
        folder.mkdir(mode=0o700)
    auth = Auth(source / "auth.sqlite3")
    password = "Synthetic portable fixture"
    auth.redeem("bootstrap", auth.issue("bootstrap"), password, "operator")
    old_session, _ = auth.login("operator", password, None)
    state = empty_state()
    state["running"] = True
    state["overrides"] = [
        {
            "id": "a" * 24,
            "name": "Fixture",
            "kind": "domain",
            "value": "example.invalid",
            "enabled": True,
            "action": "BLOCK",
        }
    ]
    original_hwid = source / "hwid"
    original_hwid.write_text("a" * 64 + "\n", encoding="utf-8")
    (source / "gateway.json").write_bytes(canonical(state))
    data = backup.capture(
        source / "gateway.json", original_hwid, auth.path, {"printer.example": "192.0.2.3"}
    )
    assert data["state"]["running"] is False
    assert old_session.encode() not in canonical(data)

    destination = Auth(target / "auth.sqlite3")
    destination.issue("bootstrap")
    hwid = target / "hwid"
    hwid.write_text("b" * 64 + "\n", encoding="utf-8")
    os.chmod(hwid, 0o640)
    records: dict[str, str] = {}
    monkeypatch.setattr(local_dns, "store", lambda _name, saved: records.update(saved))
    for _ in range(2):
        backup.restore_data(
            data,
            target / "gateway.json",
            hwid,
            destination.path,
            os.getuid(),
            os.getgid(),
            dict(records),
            {},
        )
    assert hwid.read_text(encoding="utf-8").strip() == "a" * 64
    assert records == {"printer.example": "192.0.2.3"}
    assert destination.setup() == "READY"
    with sqlite3.connect(destination.path) as db:
        assert db.execute("SELECT COUNT(*) FROM credential").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)
    destination.login("operator", password, None)
    with pytest.raises(InstallError, match="fresh native"):
        backup.restore_data(
            {**data, "state": empty_state()},
            target / "gateway.json",
            hwid,
            destination.path,
            os.getuid(),
            os.getgid(),
            dict(records),
            {},
        )


@pytest.mark.skipif(
    not all(shutil.which(executable) for executable in ("git", "ssh-keygen")),
    reason="Git and SSH signer",
)
def test_versioned_source_manifest_signature_and_archive_integrity(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "README.md").write_text("# Synthetic release\n", encoding="utf-8")
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
    ]
    subprocess.run([*git, "add", "README.md"], check=True)
    subprocess.run([*git, "commit", "-qm", "Fixture"], check=True)
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], encoding="utf-8").strip()
    manifest = release.build(repo, revision, "1.0.0-rc.1", tmp_path)
    signer = tmp_path / "signer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(signer)], check=True)
    allowed = tmp_path / "allowed"
    allowed.write_text(
        f"{release.IDENTITY} {signer.with_suffix('.pub').read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(signer), "-n", release.IDENTITY, str(manifest)],
        check=True,
    )
    signature = manifest.with_suffix(".json.sig")
    assert release.verify(manifest, allowed, signature) == revision
    archive = tmp_path / release.filename("1.0.0-rc.1")
    archive.write_bytes(b"tampered archive")
    with pytest.raises(ValueError, match="checksum"):
        release.verify(manifest, allowed, signature)
    manifest.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="signature"):
        release.verify(manifest, allowed, signature)
