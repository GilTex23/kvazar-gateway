#!/usr/bin/env python3
"""Prepare and verify a source release using an operator-controlled SSH signer."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-rc\.[1-9][0-9]*)?"
REVISION = r"(?:[a-f0-9]{40}|[a-f0-9]{64})"
IDENTITY = "kvazar-release"


def filename(version: str) -> str:
    if not re.fullmatch(VERSION, version):
        raise ValueError("Use a version such as 1.0.0 or 1.0.0-rc.1")
    return f"kvazar-gateway-{version}.tar.gz"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(repo: Path, revision: str, version: str, output: Path) -> Path:
    if not re.fullmatch(REVISION, revision):
        raise ValueError("Supply the full reviewed Git commit ID")
    manifest = output / f"kvazar-gateway-{version}.manifest.json"
    archive = output / filename(version)
    if manifest.exists(follow_symlinks=False) or archive.exists(follow_symlinks=False):
        raise ValueError("This release already exists in the output directory")
    with archive.open("xb") as file:
        try:
            with subprocess.Popen(
                [
                    "git",
                    "-C",
                    str(repo),
                    "archive",
                    "--format=tar",
                    f"--prefix=kvazar-gateway-{version}/",
                    revision,
                ],
                stdout=subprocess.PIPE,
            ) as process:
                assert process.stdout is not None
                with gzip.GzipFile(fileobj=file, mode="wb", filename="", mtime=0) as compressed:
                    shutil.copyfileobj(process.stdout, compressed)
                if process.wait():
                    raise ValueError("Could not archive the reviewed commit")
        except BaseException:
            file.close()
            archive.unlink(missing_ok=True)
            raise
    with manifest.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(
            {
                "schema": 1,
                "version": version,
                "revision": revision,
                "artifact": archive.name,
                "sha256": digest(archive),
            },
            file,
            sort_keys=True,
            indent=2,
        )
        file.write("\n")
    return manifest


def verify(manifest: Path, allowed_signers: Path, signature: Path) -> str:
    with manifest.open("rb") as file:
        data = file.read(4097)
    if len(data) > 4096:
        raise ValueError("Oversized release manifest")
    verifier = subprocess.run(
        [
            "ssh-keygen",
            "-Y",
            "verify",
            "-I",
            IDENTITY,
            "-n",
            IDENTITY,
            "-f",
            str(allowed_signers),
            "-s",
            str(signature),
        ],
        input=data,
        capture_output=True,
        check=False,
        timeout=10,
    )
    if verifier.returncode:
        raise ValueError("Release signature verification failed")
    record = json.loads(data)
    if (
        not isinstance(record, dict)
        or record.keys() != {"schema", "version", "revision", "artifact", "sha256"}
        or record["schema"] != 1
        or not all(
            isinstance(record[key], str) for key in ("version", "revision", "artifact", "sha256")
        )
        or record["artifact"] != filename(record["version"])
        or not re.fullmatch(REVISION, record["revision"])
        or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])
    ):
        raise ValueError("Invalid signed release manifest")
    if digest(manifest.parent / record["artifact"]) != record["sha256"]:
        raise ValueError("Release archive checksum verification failed")
    return str(record["revision"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    package = commands.add_parser("build")
    package.add_argument("--version", required=True)
    package.add_argument("--revision", required=True)
    package.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("verify")
    check.add_argument("manifest", type=Path)
    check.add_argument("--allowed-signers", type=Path, required=True)
    check.add_argument("--signature", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "build":
            print(
                build(Path(__file__).resolve().parents[1], args.revision, args.version, args.output)
            )
        else:
            print(
                f"Verified release revision {verify(args.manifest, args.allowed_signers, args.signature)}"
            )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Error: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
