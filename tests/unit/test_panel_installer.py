import ipaddress
import os
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.kvazar_install import panel, panel_address, panel_tls, web
from scripts.kvazar_install.artifacts import InstallError
from scripts.kvazar_install.web_ca import CA_NAME, publish


def test_panel_bridge_avoids_existing_lan_routes() -> None:
    assert (
        str(panel.bridge_subnet([{"dst": "default"}, {"dst": "172.31.240.0/28"}]))
        == "172.31.240.16/28"
    )
    with pytest.raises(InstallError, match="No non-overlapping"):
        panel.bridge_subnet([{"dst": "172.31.240.0/20"}])


def test_panel_address_reads_only_literal_operator_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panel_address, "protected_file", lambda _path: None)
    env = tmp_path / ".env"
    text = "KVAZAR_WEB_HOSTNAME=Panel.Example.invalid\nKVAZAR_WEB_BIND_ADDRESS=192.0.2.2\n"
    env.write_text(
        text + "KVAZAR_WEB_HTTPS_PORT=443\nCOMPOSE_PROJECT_NAME=preserved\n", encoding="utf-8"
    )
    result = panel_address.Address.read(env)
    assert result == panel_address.Address("panel.example.invalid", "192.0.2.2", 443)
    assert result.authority(result.ip) == "192.0.2.2"
    env.write_text(text + "KVAZAR_WEB_HTTPS_PORT=$(echo 443)\n", encoding="utf-8")
    with pytest.raises(InstallError, match="Invalid or repeated KVAZAR_WEB_HTTPS_PORT"):
        panel_address.Address.read(env)


def test_panel_readiness_waits_for_valid_setup_state_and_signed_html(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = "https://192.0.2.2:8443"
    ca = tmp_path / "panel-ca.crt"
    run = Mock(
        side_effect=[
            "<html>",
            '{"state":"starting"}',
            '{"state":"READY"}',
            InstallError("Panel page not ready"),
            '{"state":"READY"}',
            "",
        ]
    )
    monkeypatch.setattr(panel, "run", run)
    monkeypatch.setattr("scripts.kvazar_install.panel.time.sleep", lambda _: None)

    assert panel.wait_for_panel(origin, ca) == "READY"
    assert [call.args[-1] for call in run.call_args_list] == [
        f"{origin}/api/v1/auth/setup",
        f"{origin}/api/v1/auth/setup",
        f"{origin}/api/v1/auth/setup",
        f"{origin}/",
        f"{origin}/api/v1/auth/setup",
        f"{origin}/",
    ]
    assert all("--cacert" in call.args and str(ca) in call.args for call in run.call_args_list)


@pytest.mark.skipif(
    not hasattr(os, "geteuid")
    or (hasattr(os, "geteuid") and os.geteuid() != 0)
    or shutil.which("openssl") is None,
    reason="Root-owned temporary TLS deployment with OpenSSL",
)
def test_panel_ca_verifies_the_selected_address_and_preserves_existing_tls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(panel, "WEB", tmp_path)
    address = ipaddress.IPv4Address("192.0.2.2")
    ca = panel.tls(address)
    original = ca.read_bytes()
    assert panel.tls(address).read_bytes() == original
    assert (ca.parent / "key.pem").stat().st_mode & 0o777 == 0o600
    with pytest.raises(InstallError, match="OpenSSL verification"):
        panel.tls(ipaddress.IPv4Address("192.0.2.3"))


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: 1)() != 0, reason="Root-owned TLS fixture"
)
def test_panel_address_changes_reissue_with_the_same_ca_until_explicit_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panel, "WEB", tmp_path)
    monkeypatch.setattr(web, "WEB_ROOT", tmp_path)
    first = panel.tls(ipaddress.IPv4Address("192.0.2.2"), "first.example.invalid")
    assert first.parent.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "signing" / "ca.key").stat().st_mode & 0o777 == 0o600
    assert not (first.parent / "ca.key").exists()
    old_leaf = (first.parent / "cert.pem").read_bytes()
    port_only = panel_address.Address("first.example.invalid", "192.0.2.2", 443)
    assert panel_address.prepare_tls(port_only, first.parent, first, None, None, None) == (
        first.parent,
        first,
    )
    assert (first.parent / "cert.pem").read_bytes() == old_leaf
    changed = panel_address.Address("other.example.invalid", "192.0.2.3", 8443)
    new_tls, old_ca = panel_address.prepare_tls(changed, first.parent, first, None, None, None)
    assert new_tls != first.parent and old_ca == first
    panel_tls.verify_tls(new_tls, old_ca, changed.ip, changed.hostname)
    with pytest.raises(InstallError, match="OpenSSL verification"):
        panel_tls.verify_tls(first.parent, old_ca, changed.ip, changed.hostname)
    rotation = panel_address.directory("ca-rotations") / ("a" * 24)
    rotation.mkdir(mode=0o700)
    new_ca = panel_tls.make_ca(rotation / "signer")
    publish(rotation / "public", new_ca)
    monkeypatch.setattr(panel_address, "protected_file", lambda path: path.stat())
    rolled_tls, rotated = panel_address.prepare_tls(
        changed, new_tls, first, rotation.name, None, None
    )
    assert rotated == rotation / "public" / CA_NAME
    assert panel_tls.fingerprint(rotated) != panel_tls.fingerprint(first)
    panel_tls.verify_tls(rolled_tls, rotated, changed.ip, changed.hostname)
    with pytest.raises(InstallError, match="OpenSSL verification"):
        panel_tls.verify_tls(rolled_tls, first, changed.ip, changed.hostname)
