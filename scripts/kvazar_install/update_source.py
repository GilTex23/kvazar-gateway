"""Resolve the protected update channel without changing the operator's checkout."""

import re
import shlex
import subprocess
import tarfile
from pathlib import Path

from .artifacts import InstallError, file_sha256
from .storage import verify_path

REVISION = r"(?:[a-f0-9]{40}|[a-f0-9]{64})"
STABLE = r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
CHANNELS = ("main", "dev", "stable")
SSH = (
    "/usr/bin/ssh",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ControlPath=none",
)
GIT_ENV = {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "LC_ALL": "C.UTF-8",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_SSH_COMMAND": shlex.join(SSH),
    "GIT_SSH_VARIANT": "ssh",
}
# The first live-update protocol does not support changes to persistent formats.
FORMATS = (
    "agent/kvazar_agent/model.py",
    "agent/kvazar_agent/operations.py",
    "agent/kvazar_agent/management_journal.py",
    "backend/auth.py",
    "backend/requirements.txt",
)
# These two implementations use the same schema and HTTPS token digests. The newer
# implementation adds HTTP digests outside the legacy HTTPS token domain.
AUTH_TRANSPORT_COMPATIBLE = {
    "d6e75155fec782a154d3699813e271bf8bedfd1b0513a6a5853eb719fa8e1303",
    "04fa67650189760c5338dc3c97032d942043090863efc58a08817f6134672b34",
}
# Provenance, pause and server probes add optional worker operations while
# preserving the native state and baseline plan.
ROUTING_PLAN_COMPATIBLE = {
    "afaebfb8260450554a9328ba7e56a43259f4f7491271a3e2ebd14f4414da2da9",
    "8d9d7f36c73e0ad35a779a38c9988c93b3e94856d4085d232c38d655f69ec775",
    "d2cf8e1157f72c75d166f50ec9f58874bec1a8b79ef3afc1dd795c1630ad27e0",
    "b841c004ad6331c5c404392957fcba881d6acae0c049fdfade67557b2dcc147f",
}
# Phase reporting uses existing columns. The optional subscription reload
# checkpoint and proxy maintenance settings use additive tables.
JOURNAL_COMPATIBLE = {
    "f6fd7213f17089a8b2c17105715df5e3e2544852c008437a87514b2d27360f8f",
    "4deb7b0192ff12e9ccfaa4f28398f73c0b15dce3a1a3df63b4281df70f1bc434",
    "3497f9db8a856c2e5e3ddd076e1a8dc93f26c68a5bccf2cc4713d53de580e578",
    "6fe044994818881dd8a3504ba514e5f69a459375c97911051c762b4776cf256d",
    "45fd27e5b0559bcc3a9801f55a0dec342dccf91652be8f5d2b3bead91a0fe9cd",
}


def compatible_format(name: str, installed: str | None, candidate: str | None) -> bool:
    reviewed = {
        "backend/auth.py": AUTH_TRANSPORT_COMPATIBLE,
        "agent/kvazar_agent/operations.py": ROUTING_PLAN_COMPATIBLE,
        "agent/kvazar_agent/management_journal.py": JOURNAL_COMPATIBLE,
    }
    return installed == candidate or {installed, candidate} <= reviewed.get(name, set())


def trusted_origin(value: str) -> str:
    if len(value) > 400 or not re.fullmatch(
        r"(?:https://|ssh://(?:[A-Za-z0-9_-]+@)?|git@)"
        r"[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]+)?[/:][A-Za-z0-9_.\-/]+",
        value,
    ):
        raise InstallError(
            "Configure a trusted HTTPS or SSH Git origin without embedded credentials"
        )
    return value


def ssh_config_for(source: str, path: Path | None) -> Path | None:
    if path is None:
        return None
    if not source.startswith(("ssh://", "git@")):
        raise InstallError("An OpenSSH config requires a trusted SSH Git origin")
    if path.anchor != "/" or ".." in path.parts or re.search(r"[\x00-\x1f\x7f]", str(path)):
        raise InstallError("Use an absolute, normalized path to the OpenSSH config")
    try:
        for parent in reversed(path.parents):
            verify_path(parent, directory=True)
        verify_path(path)
    except (OSError, InstallError):
        raise InstallError(
            "The OpenSSH config and its parent directories must be root-owned, protected and free of symlinks"
        ) from None
    return path


def git_error(operation: str, stderr: bytes) -> InstallError:
    diagnostic = stderr.lower()
    if any(
        message in diagnostic
        for message in (
            b"host key verification failed",
            b"remote host identification has changed",
            b"no matching host key type found",
        )
    ):
        return InstallError("SSH host-key verification failed for the trusted update source")
    if any(
        message in diagnostic
        for message in (
            b"permission denied (",
            b"too many authentication failures",
            b"no supported authentication methods available",
        )
    ):
        return InstallError("SSH authentication failed for the trusted update source")
    if any(
        message in diagnostic
        for message in (
            b"object format",
            b"object-format",
            b"mismatched algorithms",
            b"unknown hash algorithm",
        )
    ):
        return InstallError("Git object-format negotiation failed for the trusted update source")
    return InstallError(f"Git {operation} failed for the trusted update source")


def git(repo: Path, *args: str, check: bool = True, ssh_config: Path | None = None) -> str:
    env = GIT_ENV
    if ssh_config is not None:
        env = {**GIT_ENV, "GIT_SSH_COMMAND": shlex.join((*SSH, "-F", str(ssh_config)))}
    try:
        result = subprocess.run(
            ("/usr/bin/git", "-c", "http.followRedirects=false", "-C", str(repo), *args),
            cwd="/",
            env=env,
            capture_output=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise InstallError(f"Git {args[0]} timed out for the trusted update source") from None
    if result.returncode:
        if check:
            raise git_error(args[0], result.stderr)
        return ""
    return result.stdout.decode("utf-8").strip()


def revision(repo: Path, ref: str) -> str:
    value = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    if not re.fullmatch(REVISION, value):
        raise InstallError("Could not verify an exact update revision")
    return value


def is_ancestor(repo: Path, ref: str, tip: str) -> bool:
    return git(repo, "merge-base", ref, tip, check=False) == ref


def resolve(
    repo: Path, source: str, channel: str, target: str | None, *, ssh_config: Path | None = None
) -> str:
    if channel not in CHANNELS:
        raise InstallError("Unknown trusted update channel")
    branch = "dev" if channel == "dev" else "main"
    if target is not None and target != f"origin/{branch}" and not re.fullmatch(REVISION, target):
        if branch == "dev":
            raise InstallError("Select origin/dev or a full commit ID from origin/dev")
        if not re.fullmatch(STABLE, target):
            raise InstallError(
                "Select origin/main, a stable vMAJOR.MINOR.PATCH tag, or a full commit ID"
            )
    ssh_config = ssh_config_for(source, ssh_config)
    # Clone negotiates the origin's object format before initializing the candidate repository.
    git(
        repo,
        "clone",
        "--quiet",
        "--no-checkout",
        "--single-branch",
        "--no-tags",
        "--branch",
        branch,
        "--origin",
        "kvazar",
        "--",
        source,
        ".",
        ssh_config=ssh_config,
    )
    tip = revision(repo, f"refs/remotes/kvazar/{branch}")
    if target == f"origin/{branch}" or (target is None and channel != "stable"):
        return tip
    if target is not None and re.fullmatch(REVISION, target):
        if len(target) != len(tip):
            raise InstallError(
                "The requested commit has a different Git object format from the trusted origin"
            )
        selected = revision(repo, target)
        if not is_ancestor(repo, selected, tip):
            raise InstallError(f"The requested commit is outside the origin/{branch} history")
        return selected
    git(
        repo,
        "fetch",
        "--quiet",
        "--no-tags",
        "--",
        source,
        "refs/tags/v*:refs/tags/v*",
        ssh_config=ssh_config,
    )
    if target is not None:
        selected = revision(repo, f"refs/tags/{target}")
        if not is_ancestor(repo, selected, tip):
            raise InstallError("The requested stable tag is outside protected origin/main history")
        return selected
    for tag in git(repo, "tag", "--list", "--sort=-version:refname").splitlines():
        if re.fullmatch(STABLE, tag):
            selected = revision(repo, f"refs/tags/{tag}")
            if is_ancestor(repo, selected, tip):
                return selected
    raise InstallError("The trusted origin has not published a stable version on origin/main")


def archive(repo: Path, selected: str, destination: Path) -> None:
    output = destination.parent / "release.tar"
    with output.open("xb") as stream:
        result = subprocess.run(
            ("/usr/bin/git", "-C", str(repo), "archive", "--format=tar", selected),
            cwd="/",
            env=GIT_ENV,
            stdout=stream,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=120,
        )
    if result.returncode:
        raise InstallError("Could not extract the selected update revision")
    with tarfile.open(output, "r:") as bundle:
        for item in bundle:
            if not (item.isfile() or item.isdir()):
                raise InstallError("The update source contains a link or a special file")
        bundle.extractall(destination, filter="data")  # nosec B202: filter also rejects path traversal
    output.unlink()


def formats(repo: Path) -> dict[str, str]:
    result = {}
    for name in FORMATS:
        source = repo / name
        verify_path(source)
        result[name] = file_sha256(source)
    return result
