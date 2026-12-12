import argparse
import os
from pathlib import Path

from .auth import Auth
from .protocol import APIError


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("bootstrap-issue", "recovery-issue", "recovery-cancel"))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        auth = Auth(Path("/var/lib/kvazar-web/auth.sqlite3"))
        if args.action == "recovery-cancel":
            auth.cancel_recovery()
        else:
            print(auth.issue(args.action.split("-")[0]), flush=True)
    except APIError as error:
        parser.exit(1, error.code + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
