import argparse
import getpass
import json
import os
import stat
import sys
import unicodedata
import warnings
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Never

from .model import GatewayError, Object, canonical, obj, strict_json
from .operations import run_worker
from .runtime import CORE, PATH, Runtime, locked, worker

MODES = ("PROVIDER_PROFILE", "MANUAL", "GATEWAY_AUTO", "DISABLED")
ACTIONS = ("DIRECT", "PROXY", "BLOCK", "DEFAULT")
MATCHES = ("domain", "exact-domain", "ip", "cidr")


class QuietParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.print_usage(sys.stderr)
        self.exit(2, "Error: invalid arguments. See the command's --help output.\n")


def parser() -> argparse.ArgumentParser:
    root = QuietParser(prog="kvazar-gateway", description="Native Kvazar Gateway management")
    root.add_argument("--json", action="store_true", help="machine-readable output")
    groups = root.add_subparsers(dest="command", required=True)
    for action in (
        "status",
        "diagnostics",
        "validate",
        "register",
        "unregister",
        "start",
        "stop",
        "restart",
        "tick",
        "profiles",
    ):
        groups.add_parser(action)
    gateway = groups.add_parser("gateway").add_subparsers(dest="action", required=True)
    enrollment = gateway.add_parser("enable")
    enrollment.add_argument("--interface", required=True)
    enrollment.add_argument("--client", required=True)
    enrollment.add_argument("--mac", required=True)
    lan = gateway.add_parser("enable-lan")
    lan.add_argument("--interface", required=True)
    lan.add_argument("--upstream", required=True)
    gateway.add_parser("direct")
    gateway.add_parser("test")
    dhcp = groups.add_parser("dhcpv4").add_subparsers(dest="action", required=True)
    dhcp.add_parser("status")
    dhcp.add_parser("disable")
    dhcp_enable = dhcp.add_parser("enable")
    for field in ("interface", "start", "end"):
        dhcp_enable.add_argument(f"--{field}", required=True)
    dhcp_enable.add_argument("--dns", action="append", required=True)
    dhcp_enable.add_argument("--lease-seconds", type=int, default=3600)
    dhcp_enable.add_argument("--reservation", action="append", default=[])
    dhcp_enable.add_argument("--router-dhcp-disabled", action="store_true", required=True)
    subs = groups.add_parser("subscription").add_subparsers(dest="action", required=True)
    subs.add_parser("list")
    for action in ("add", "edit", "remove", "enable", "disable", "refresh"):
        entry = subs.add_parser(action)
        if action != "add":
            entry.add_argument("id")
        if action in {"add", "edit"}:
            name = entry.add_mutually_exclusive_group()
            name.add_argument("--name", help="local display name")
            if action == "edit":
                name.add_argument(
                    "--use-provider-name", action="store_true", help="clear the local name"
                )
            entry.add_argument("--provider", choices=("auto", "remnawave", "generic"))
            entry.add_argument("--interval-minutes", type=int)
            entry.add_argument("--cache-hours", type=int)
            url = entry.add_mutually_exclusive_group()
            url.add_argument("--url-stdin", action="store_true", help="read the link from stdin")
            url.add_argument(
                "--url-prompt", action="store_true", help="prompt privately for the link"
            )
            entry.add_argument("--token-prompt", action="store_true")
            entry.add_argument("--clear-token", action="store_true")
            entry.add_argument("--user-agent")
            entry.add_argument("--device-model")
            entry.add_argument("--userinfo-expiry", action=argparse.BooleanOptionalAction)
            entry.add_argument("--provider-interval-hours", action=argparse.BooleanOptionalAction)
    con = groups.add_parser("connection").add_subparsers(dest="action", required=True)
    con.add_parser("show")
    con.add_parser("pool")
    settings = con.add_parser("set")
    settings.add_argument("--mode", choices=MODES)
    settings.add_argument("--sources", nargs="*")
    settings.add_argument("--profile")
    settings.add_argument("--endpoint")
    settings.add_argument("--pool", choices=("ALL", "WHITELIST", "BLACKLIST"))
    settings.add_argument("--whitelist", nargs="*")
    settings.add_argument("--blacklist", nargs="*")
    settings.add_argument("--strategy", choices=("leastPing",))
    server = groups.add_parser("server").add_subparsers(dest="action", required=True)
    server.add_parser("list")
    edit = server.add_parser("edit")
    edit.add_argument("id")
    edit.add_argument("--name")
    edit.add_argument("--enabled", action=argparse.BooleanOptionalAction)
    edit.add_argument("--auto", action=argparse.BooleanOptionalAction)
    edit.add_argument("--purpose")
    edit.add_argument("--notes")
    confirm = server.add_parser("confirm-replacement")
    confirm.add_argument("id", help="full ID of the ambiguous candidate")
    confirm.add_argument("--replaces", help="full ID of the absent endpoint to retain")
    routing = groups.add_parser("routing").add_subparsers(dest="action", required=True)
    routing.add_parser("list")
    for action in ("add", "edit", "remove", "enable", "disable", "move"):
        rule = routing.add_parser(action)
        if action != "add":
            rule.add_argument("id")
        if action in {"add", "edit"}:
            rule.add_argument("--kind", choices=MATCHES, required=action == "add")
            rule.add_argument("--value", required=action == "add")
            rule.add_argument("--target", choices=ACTIONS, required=action == "add")
            rule.add_argument("--name")
        elif action == "move":
            rule.add_argument("position", type=int)
    artifacts = groups.add_parser("artifacts").add_subparsers(dest="action", required=True)
    artifacts.add_parser("show")
    artifacts.add_parser("check-xray")
    artifacts.add_parser("rollback")
    artifacts.add_parser("update-xray").add_argument("--version")
    artifacts.add_parser("update-geo").add_argument(
        "asset", choices=("all", "geoip", "geosite"), default="all", nargs="?"
    )
    return root


def hidden(prompt: str) -> str:
    if not sys.stdin.isatty():
        raise GatewayError("Private prompt requires a terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise GatewayError("Cannot disable terminal echo for the private prompt") from None


def cli_request(args: argparse.Namespace) -> Object:
    result = vars(args).copy()
    if args.command == "subscription" and args.action in {"add", "edit"}:
        if args.url_stdin:
            result["url"] = sys.stdin.readline(4098).rstrip("\r\n")
        elif args.url_prompt or args.action == "add":
            result["url"] = hidden("Subscription HTTPS URL: ")
        if args.token_prompt and args.clear_token:
            raise GatewayError("Choose either token replacement or clearing")
        if args.token_prompt:
            result["token"] = hidden("Subscription bearer token: ")
        elif args.clear_token:
            result["token"] = ""
        if args.interval_minutes is not None:
            result["interval"] = args.interval_minutes * 60
        if args.cache_hours is not None:
            result["cache"] = args.cache_hours * 3600
    return result


def artifact_command(args: argparse.Namespace) -> object:
    if args.action == "show":
        metadata = obj(strict_json((CORE / "release.json").read_text(encoding="utf-8")))
        return {
            key: {"version": item["version"], "sha256": item["sha256"]}
            for key, item in metadata["artifacts"].items()
        }
    name = "update-geoassets.sh" if args.action == "update-geo" else "update-xray.sh"
    path = Path("/opt/kvazar-gateway/scripts") / name
    for target in (path, *path.parents):
        info = target.lstat()
        if info.st_uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise GatewayError("Use the protected deployment checkout for artifact changes")
    flags = []
    if args.action == "check-xray":
        flags = ["--check"]
    elif args.action == "rollback":
        flags = ["--rollback"]
    elif args.action == "update-xray" and args.version:
        flags = ["--version", args.version]
    elif args.action == "update-geo" and args.asset != "all":
        flags = ["--" + args.asset]
    os.execve(path, [str(path), *flags], {"PATH": PATH, "LC_ALL": "C.UTF-8"})


def small(identifier: str | None) -> str:
    return identifier[:8] if identifier else "—"


def date(value: int | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%MZ")
    except (OSError, OverflowError, ValueError):
        return "—"


def text_width(value: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in value
        if not (unicodedata.category(char).startswith("M") or char == "\u200d")
    )


def table(headers: tuple[str, ...], rows: list[tuple[str, ...]], empty: str) -> None:
    if not rows:
        print(empty)
        return
    columns = zip(headers, *rows, strict=True)
    widths = [max(map(text_width, column)) for column in columns]
    for row in (headers, *rows):
        print(
            "  ".join(
                value + " " * (width - text_width(value))
                for value, width in zip(row, widths, strict=True)
            ).rstrip()
        )


def connection_summary(result: Object, *, detailed: bool = True) -> None:
    print(f"Connection mode: {result['mode']}")
    sources = result.get("source_names", {})
    print(
        "Subscriptions: "
        + (", ".join(f"{name} ({small(key)})" for key, name in sources.items()) or "—")
    )
    for field in ("profile", "endpoint"):
        identifier, name = result[field], result.get(field + "_name")
        if field == "profile" and identifier is None:
            identifier = result.get("effective_profile")
        print(
            f"{field.title()}: " + (f"{name} ({small(identifier)})" if name else small(identifier))
        )
    if detailed:
        print(f"Automatic pool: {result['pool']} · {result['strategy']}")
        for field in ("whitelist", "blacklist"):
            if result[field]:
                print(f"{field.title()}: " + ", ".join(map(small, result[field])))


def output(result: object, machine: bool, request: Object) -> None:
    if machine:
        print(json.dumps(result, ensure_ascii=True))
        return
    command, action = request["command"], request.get("action")
    if command == "subscription" and action == "list" and isinstance(result, list):
        table(
            ("ID", "Name", "HTTP mode", "Status", "Usable", "Refresh", "Expires (UTC)"),
            [
                (
                    small(item["id"]),
                    item["name"],
                    item["provider"],
                    item["status"],
                    "yes" if item["usable"] else "no",
                    f"{item['interval_seconds']}s",
                    date(item["expires"]),
                )
                for item in result
            ],
            "No subscriptions. Add one with subscription add --url-prompt.",
        )
    elif command == "profiles" and isinstance(result, list):
        table(
            ("ID", "Profile", "Subscription", "Endpoints", "Transport"),
            [
                (
                    small(item["id"]),
                    item["name"],
                    item["subscription_name"],
                    str(len(item["endpoints"])),
                    ", ".join(item["transports"]) or "—",
                )
                for item in result
            ],
            "No usable profiles. Refresh a subscription to discover profiles.",
        )
    elif command == "server" and action == "list" and isinstance(result, list):
        table(
            ("ID", "Server", "Transport", "State", "Auto", "Profiles"),
            [
                (
                    small(item["id"]),
                    item["name"],
                    item["transport"] or "—",
                    "not usable"
                    if not item["present"]
                    else "AMBIGUOUS"
                    if item.get("ambiguous")
                    else "discovered"
                    if item.get("enabled", True)
                    else "disabled",
                    "yes"
                    if item.get("auto", True) and item.get("provider_eligible", True)
                    else "no",
                    ", ".join(profile["name"] for profile in item["profiles"]) or "—",
                )
                for item in result
            ],
            "No discovered servers.",
        )
    elif command == "routing" and action == "list" and isinstance(result, list):
        table(
            ("Order", "ID", "Name", "Match", "Action", "State"),
            [
                (
                    str(index),
                    small(item["id"]),
                    item.get("name") or "—",
                    f"{item['kind']} {item['value']}",
                    item["action"],
                    "enabled" if item["enabled"] else "disabled",
                )
                for index, item in enumerate(result, start=1)
            ],
            "No local routing rules.",
        )
    elif isinstance(result, dict):
        summary(result, command, action)
    else:
        print(result)


def summary(result: Object, command: str, action: str | None) -> None:
    if command in {"status", "diagnostics"}:
        print(
            f"Gateway: {result['operating_mode']} · Xray "
            + ("active" if result["xray_active"] else "inactive")
        )
        print("Units: " + ("registered" if result["registered"] else "unregistered"))
        print("Run requested: " + ("yes" if result["running_requested"] else "no"))
        if result["operating_mode"] == "GATEWAY":
            print(f"Client protection: {result['client_protection']}")
        if recovery := result.get("recovery"):
            print(
                f"Recovery: {recovery['phase']} · {recovery['reason'] or '-'} · attempts {recovery['attempts']} · next {recovery['next_retry_at'] or '-'}"
            )
            print(
                f"Controller: {recovery['controller']} · last completion {recovery['last_completion'] or '-'} · observer {recovery['observer']}"
            )
            print(
                f"Incident: {recovery['interrupted_at'] or '-'} · {recovery['outcome'] or '-'} · recovered {recovery['recovered_at'] or '-'}"
            )
            print(
                f"Forwarding: {recovery['forwarding']['reason'] or '-'} · panel service {recovery['panel_service']}"
            )
            print(f"DHCP: {recovery['dhcp']['phase']} · {recovery['dhcp']['reason'] or '-'}")
        print(f"Subscriptions configured: {result['subscriptions']}")
        connection_summary(result["connection"], detailed=False)
        if command == "diagnostics":
            print(f"Active configuration SHA-256: {result['configuration_sha256'] or '—'}")
    elif command == "connection" and action == "pool":
        table(
            ("ID", "Server", "Transport", "Membership"),
            [
                (
                    small(item["id"]),
                    item["name"],
                    item["transport"],
                    "selected"
                    if item["selected"]
                    else "eligible"
                    if item["eligible"]
                    else "excluded",
                )
                for item in result.get("members", [])
            ],
            "No endpoints in the selected profile.",
        )
    elif command == "connection":
        connection_summary(result)
    elif command == "artifacts":
        table(
            ("Artifact", "Version", "SHA-256"),
            [(key, item["version"], item["sha256"]) for key, item in result.items()],
            "No installed artifacts.",
        )
    elif command == "subscription" and action == "refresh":
        print(f"{result['name']} ({small(result['id'])}): {result['status']}")
        print(f"Usable profiles: {result['profiles']}")
        print(f"Next refresh (UTC): {date(result['next_refresh'])}")
    elif command == "validate":
        print("Configuration valid. Xray accepted the candidate.")
    else:
        for key, value in result.items():
            print(f"{key.replace('_', ' ').capitalize()}: {value if value is not None else '—'}")


def worker_main() -> int:
    if os.geteuid() == 0:
        raise GatewayError("The native worker must use its service identity")
    try:
        request = obj(strict_json(sys.stdin.buffer.read(32 * 1024).decode("utf-8")))
        sys.stdout.buffer.write(canonical({"result": run_worker(request)}))
        return 0
    except GatewayError as error:
        from .config import ResolverUnavailable

        # The worker may wrap a plan error with private profile context.
        if isinstance(error, ResolverUnavailable) or isinstance(
            error.__context__, ResolverUnavailable
        ):
            sys.stdout.buffer.write(
                canonical({"error": "Host resolver unavailable", "reason": "HOST_DNS_UNAVAILABLE"})
            )
        else:
            sys.stdout.buffer.write(canonical({"error": str(error)}))
        return 1
    except (OSError, UnicodeError, KeyError, TypeError, ValueError):
        sys.stdout.buffer.write(
            canonical({"error": "Native state, policy or input could not be processed"})
        )
        return 1


def dispatch(runtime: Runtime, request: Object) -> object:
    command = request["command"]
    if command in {"status", "diagnostics"}:
        return runtime.inspect()
    if command == "register":
        runtime.register()
        return {"registered": True}
    if command == "dhcpv4":
        from .dhcpv4 import DHCP, Settings

        dhcp = DHCP(runtime)
        if request["action"] == "status":
            return dhcp.status()
        if request["action"] == "disable":
            return dhcp.disable()
        reservations: dict[str, str] = {}
        for value in request["reservation"]:
            mac, separator, address = value.lower().partition("=")
            if not separator or mac in reservations:
                raise GatewayError("Use one --reservation MAC=IPv4 value per device")
            reservations[mac] = address
        return dhcp.enable(
            Settings(
                request["interface"],
                request["start"],
                request["end"],
                request["dns"],
                request["lease_seconds"],
                reservations,
            ),
            confirmed=request["router_dhcp_disabled"],
        )
    if command == "gateway":
        from .netplan_host import PENDING, Preparation

        if Preparation(runtime).read()["state"] in PENDING:
            raise GatewayError("Finish or roll back the host IPv4 preparation first")
        action = request["action"]
        if action == "enable":
            runtime.enable_gateway(request["interface"], request["client"], request["mac"])
        elif action == "enable-lan":
            runtime.enable_gateway(request["interface"], request["upstream"], None)
        elif action == "direct":
            runtime.recover_state()
            worker({"command": "stop"})
            runtime.stop()
            runtime.gateway.clear(direct=True)
        elif action == "test":
            if runtime.gateway.mode() == "GATEWAY":
                raise GatewayError("Select DIRECT before returning to TEST")
            runtime.gateway.clear()
        else:
            raise GatewayError("Unknown GATEWAY operation")
        return {"operating_mode": runtime.gateway.mode()}
    if command == "unregister":
        runtime.recover_state()
        worker({"command": "stop"})
        runtime.unregister()
        return {"registered": False}
    if command == "validate":
        data = runtime.approved(validate=True)
        if data is None:
            raise GatewayError("No effective configuration")
        runtime.validate(data)
        return {"configuration": "valid"}
    if command == "stop":
        runtime.recover_state()
        result = worker(request)
        runtime.stop()
        return result
    if command in {"start", "restart", "tick"}:
        runtime.require_units_for_mutation()
        runtime.recover_state()
        runtime.recover_artifact()
        if command == "tick":
            # Reconcile expired or unsafe state before attempting potentially slow network I/O.
            try:
                runtime.apply()
            except GatewayError:
                print("Proxy runtime unavailable before refresh", file=sys.stderr)
            response = obj(runtime.mutate(request))
            response["runtime"] = runtime.apply()
            return response
        if runtime.gateway.mode() == "DIRECT":
            raise GatewayError("Select TEST or explicitly enable GATEWAY before starting Xray")
        worker({"command": "start"})
        return {"runtime": runtime.apply(force=command == "restart")}
    mutation = command in {"subscription", "connection", "server", "routing"} and request.get(
        "action"
    ) not in {"list", "show", "pool"}
    if mutation:
        runtime.recover_state()
    result = runtime.mutate(request) if mutation else worker(request)
    if mutation and runtime.registered():
        runtime.apply()
    return result


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ["_worker"]:
            return worker_main()
        if argv == ["_watchdog"]:
            from .runtime import NativeLockBusy

            if os.geteuid() != 0:
                raise GatewayError("Controller supervision requires the registered service")
            try:
                with locked():
                    Runtime().watch_controller()
            except NativeLockBusy:
                pass
            return 0
        if argv == ["_api"]:
            from .management_socket import run

            return run()
        if argv == ["_geo-update"]:
            from .runtime import update_geo

            if os.geteuid() != 0:
                raise GatewayError("GeoAssets update requires its privileged service")
            return int(update_geo() not in {"UPDATED", "UNCHANGED", "DEFERRED"})
        if argv in (["_netplan-prepare"], ["_netplan-prepare", "boot"]):
            from .netplan_host import Preparation
            from .runtime import NativeLockBusy

            if os.geteuid() != 0:
                raise GatewayError("Netplan preparation requires its privileged service")
            boot = len(argv) == 2
            try:
                with locked(blocking=boot):
                    Preparation(Runtime()).service(boot=boot)
            except NativeLockBusy:
                pass
            return 0
        if argv == ["_prepare-api-runtime"]:
            from .management_socket import prepare_runtime_directory

            return prepare_runtime_directory()
        if argv == ["_check-state"]:
            if os.geteuid() == 0:
                raise GatewayError("The native worker must use its service identity")
            run_worker({"command": "status"})
            return 0
        if argv == ["_boot-guard"]:
            if os.geteuid() != 0:
                raise GatewayError("The GATEWAY boot guard requires its privileged service")
            with locked():
                Runtime().gateway.boot_guard()
            return 0
        if argv in (["_lan-forwarding", "enable"], ["_lan-forwarding", "disable"]):
            from .gateway import LanEnrollment

            if os.geteuid() != 0:
                raise GatewayError("LAN forwarding requires its privileged service")
            with locked(blocking=True):
                host = Runtime()
                if isinstance(host.gateway.read()[1], LanEnrollment):
                    host.gateway.set_forwarding(argv[1] == "enable")
            return 0
        if argv in (["_dhcpv4-check"], ["_dhcpv4-serve"]):
            from .dhcpv4 import DHCP, LANResolverUnavailable

            if os.geteuid() != 0:
                raise GatewayError("DHCPv4 requires its privileged service")
            service = DHCP(Runtime())
            if argv[0] == "_dhcpv4-check":
                service.check()
            else:
                try:
                    service.serve()
                except LANResolverUnavailable as error:
                    print(str(error), file=sys.stderr)
                    # The native controller owns deferred retries, including during boot.
                    return os.EX_UNAVAILABLE
            return 0
        args = parser().parse_args(argv)
        if os.geteuid() != 0:
            raise GatewayError("Run native management with sudo")
        if args.command == "artifacts":
            output(artifact_command(args), args.json, vars(args))
            return 0
        request = cli_request(args)
        from .management_cli import admit_stop
        from .runtime import NativeLockBusy

        runtime = Runtime()
        stop_job = admit_stop(runtime, request) if request["command"] == "stop" else None
        try:
            with locked():
                result = dispatch_locked(runtime, request, args)
        except NativeLockBusy:
            if stop_job is None:
                raise
            result = {"operation_id": stop_job}
            if not args.json:
                print(f"Stop accepted as {stop_job}. Verify the stopped state with status.")
                return 0
        if args.command == "tick" and os.environ.get("INVOCATION_ID"):
            from scripts.kvazar_install.native import schedule_geo

            schedule_geo(runtime.path)
        output(result, args.json, request)
        return 0
    except GatewayError as error:
        if "args" in locals() and args.json:
            print(json.dumps({"error": str(error)}), file=sys.stderr)
        else:
            print(f"Error: {error}", file=sys.stderr)
    except (OSError, UnicodeError, KeyError, TypeError, ValueError):
        print("Error: protected native operation failed", file=sys.stderr)
    return 1


def dispatch_locked(runtime: Runtime, request: Object, args: argparse.Namespace) -> Any:
    from .management_cli import dispatch_managed

    diagnose_runtime = args.command in {"validate", "start", "restart", "tick"} or (
        args.command in {"subscription", "connection", "server", "routing"}
        and request.get("action") not in {"list", "show", "pool"}
    )
    previous = runtime.current_bytes() if diagnose_runtime else None
    try:
        return dispatch_managed(runtime, request, dispatch)
    except GatewayError as error:
        if diagnose_runtime:
            raise GatewayError(f"{error}\n{runtime_summary(runtime, previous)}") from None
        raise


def runtime_summary(runtime: Runtime, previous: bytes | None) -> str:
    try:
        mode = runtime.gateway.mode()
        if not runtime.registered() or not runtime.active_service():
            return f"{mode} runtime: inactive."
        if previous is not None and runtime.current_bytes() == previous:
            return f"{mode} runtime: previous configuration remains active."
        return f"{mode} runtime: active under a different configuration."
    except (GatewayError, OSError):
        return "Proxy runtime: status unavailable."


if __name__ == "__main__":
    raise SystemExit(main())
