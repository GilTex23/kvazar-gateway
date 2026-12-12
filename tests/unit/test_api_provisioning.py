from pathlib import Path

import pytest

from scripts.kvazar_install import api, host
from scripts.kvazar_install.artifacts import InstallError
from scripts.kvazar_install.native import Identity


@pytest.mark.parametrize("existing", [(True, True), (False, True), (True, False)])
def test_existing_api_user_or_group_needs_ownership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing: tuple[bool, bool],
) -> None:
    monkeypatch.setattr(api, "account_exists", lambda _: existing)
    monkeypatch.setattr(host, "query", lambda *_args, **_kwargs: pytest.fail("Changed accounts"))
    with pytest.raises(InstallError, match="outside Kvazar ownership"):
        api.managed_identity(tmp_path)


def test_owned_api_uid_and_gid_must_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "api-account.json").touch()
    monkeypatch.setattr(api, "read_json", lambda *_, **_options: {"uid": 999, "gid": 999})
    monkeypatch.setattr(api, "account_identity", lambda _: Identity(998, 999))
    with pytest.raises(InstallError, match="UID or GID changed"):
        api.managed_identity(tmp_path)


@pytest.mark.parametrize("wrong_fragment,override", [(True, False), (False, True)])
def test_api_unit_rejects_replaced_fragment_and_drop_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wrong_fragment: bool,
    override: bool,
) -> None:
    unit = "kvazar-gateway-api.socket"
    expected = tmp_path / unit
    discovered = tmp_path / "managed-by-other-package.socket" if wrong_fragment else expected
    dropins = str(tmp_path / "override.conf") if override else ""
    output = f"LoadState=loaded\nFragmentPath={discovered}\nDropInPaths={dropins}\n"
    monkeypatch.setattr(host, "query", lambda *_args, **_options: (0, output))
    with pytest.raises(InstallError, match="Unexpected"):
        api.verify_loaded(unit, expected, allow_missing=False)


def test_api_unit_accepts_verified_fragment_but_not_unreadable_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unit = "kvazar-gateway-api.service"
    expected = tmp_path / unit
    reply = (0, f"LoadState=loaded\nFragmentPath={expected}\nDropInPaths=\n")
    monkeypatch.setattr(host, "query", lambda *_args, **_options: reply)
    api.verify_loaded(unit, expected, allow_missing=False)
    reply = (1, "")
    with pytest.raises(InstallError, match="Unexpected"):
        api.verify_loaded(unit, expected, allow_missing=True)
