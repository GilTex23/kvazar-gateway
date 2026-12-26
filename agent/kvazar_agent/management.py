import hashlib
import hmac
import sqlite3
import sys
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfoNotFoundError

from . import dhcpv4, local_dns, netplan_host
from .gateway import (
    LanEnrollment,
    LinkUnavailable,
    forwarding,
    nft_inventory,
    set_elements,
    verified_table,
)
from .gateway import command as network_command
from .management_journal import APIError, Journal, generation, json_value, timestamp
from .management_schema import WRITES, params_for, unavailable
from .management_worker import HostMeasurements, Recovery, routing_summary
from .model import GatewayError, Object, atomic, canonical, digest, obj
from .operations import POLICY
from .runtime import (
    CONFIG_LIMIT,
    CORE,
    DHCPV4,
    LAN_FORWARDING,
    SCHEDULE_GRACE_SECONDS,
    DailySchedule,
    NativeLockBusy,
    Runtime,
    RuntimeUnavailable,
    XrayConfigRejected,
    configured_lan_dns,
    locked,
    measure_endpoint,
    proxy_restart_interval,
    worker,
)

PAUSE_METHODS = {"runtime.pause", "runtime.resume"}
RUNTIME_METHODS = ("runtime.start", "runtime.restart", "runtime.stop", *sorted(PAUSE_METHODS))
GATED = {
    "devices.update",
    "device_groups.list",
    "device_groups.create",
    "device_groups.update",
    "device_groups.delete",
}


def observed(value: object, now: str, *, missing: str = "UNOBSERVED") -> Object:
    if value is None:
        return {"state": missing, "value": None, "observed_at": None}
    return {"state": "AVAILABLE", "value": value, "observed_at": now}


def selection_view(data: Object) -> Object:
    mode = data["mode"]
    result: Object = {"mode": mode}
    sources = data["sources"]
    profile = data.get("profile") or data.get("effective_profile")
    if mode == "GATEWAY_AUTO" and sources and profile:
        pool: Object = {"kind": data["pool"]}
        if pool["kind"] in {"WHITELIST", "BLACKLIST"}:
            pool["endpoint_ids"] = data[pool["kind"].lower()]
        return {
            **result,
            "sources": [{"subscription_id": sources[0], "profile_id": profile}],
            "pool": pool,
            "strategy": data["strategy"],
            "fallback": {"kind": "BLOCK"},
        }
    if sources:
        result["subscription_id"] = sources[0]
    if profile:
        result["profile_id"] = profile
    if mode == "MANUAL" and data.get("endpoint"):
        result["endpoint_id"] = data["endpoint"]
    return result


def subscription_view(row: Object, now: str) -> Object:
    status = row["status"].replace("-", "_").upper()
    status = {
        "OK": "READY",
        "ACTIVE": "READY",
        "TEMPORARY_ERROR": "TEMPORARY_FAILURE",
        "ERROR": "TEMPORARY_FAILURE",
    }.get(status, status)
    if status not in {
        "NEW",
        "READY",
        "TEMPORARY_FAILURE",
        "DENIED",
        "EXPIRED",
        "LEASE_EXPIRED",
        "EMPTY",
        "DISABLED",
    }:
        status = "READY" if row["usable"] else "TEMPORARY_FAILURE"
    if not row["enabled"]:
        status = "DISABLED"
    lease = row.get("authorized_at")
    if lease is not None:
        lease += row["cache"]
        if row.get("expires") is not None:
            lease = min(lease, row["expires"])
    quota = row.get("quota")
    quota_view = (
        observed(None, now)
        if not quota
        else observed(
            {
                **{field: quota[field] for field in ("limit_bytes", "used_bytes")},
                "unlimited": quota.get(
                    "unlimited", row["provider"] == "remnawave" and quota["limit_bytes"] == "0"
                ),
            },
            timestamp(quota["observed_at"]),
        )
    )
    if quota and status not in {"READY", "EMPTY"}:
        quota_view["state"] = "STALE"
    return {
        "subscription_id": row["id"],
        "name": row["name"],
        "provider_title": row["provider_title"],
        "provider": row["provider"],
        "enabled": row["enabled"],
        "state": status,
        "eligible": row["usable"],
        "interval_seconds": row["interval_seconds"],
        "cache_hours": row["cache"] // 3600,
        "last_refresh_at": timestamp(row["last_refresh"]) if row.get("last_refresh") else None,
        "next_refresh_at": timestamp(row["next_refresh"]) if row["next_refresh"] else None,
        "authorized_until": timestamp(lease) if lease else None,
        "provider_expiry_at": timestamp(row["expires"]) if row.get("expires") else None,
        "quota": quota_view,
        "last_error_code": {
            "DENIED": "SOURCE_DENIED",
            "EXPIRED": "ENTITLEMENT_UNAVAILABLE",
            "LEASE_EXPIRED": "ENTITLEMENT_UNAVAILABLE",
            "TEMPORARY_FAILURE": "NATIVE_UNAVAILABLE",
        }.get(status),
    }


def rule_view(row: Object) -> Object:
    return {key: row.get(key) for key in ("name", "kind", "value", "action", "enabled")} | {
        "rule_id": row["id"],
        "name": row.get("name") or "Routing rule",
    }


def interfaces() -> tuple[list[Object] | None, Object | None]:
    addresses = upstream = None
    try:
        rows = json_value(network_command("/usr/sbin/ip", "-j", "address", "show"))
        addresses = [
            {
                "name": row["ifname"],
                "up": "UP" in row["flags"],
                "cidrs": sorted(
                    f"{address['local']}/{address['prefixlen']}"
                    for address in row["addr_info"]
                    if address["family"] in {"inet", "inet6"}
                ),
            }
            for row in sorted(rows, key=lambda row: row["ifname"])
        ]
        routes = json_value(network_command("/usr/sbin/ip", "-j", "-4", "route", "show", "default"))
        if len(routes) == 1 and routes[0].get("gateway") and routes[0].get("dev"):
            upstream = {"interface": routes[0]["dev"], "address": routes[0]["gateway"]}
    except (GatewayError, OSError, TypeError, KeyError):
        pass
    return addresses, upstream


class Controller:
    def __init__(self, runtime: Runtime, journal: Journal | None = None) -> None:
        self.runtime = runtime
        self.journal = journal or Journal(runtime.path / "management")
        self.tick_handled = False
        self.boot = "local"
        with suppress(OSError):
            self.boot = netplan_host.boot_id()
        if journal is None or self.journal.path.is_file():
            with self.journal.transaction() as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS service_recovery (component TEXT PRIMARY KEY, data BLOB NOT NULL)"
                )
        self.routing_provenance = runtime.path / "routing-provenance.json"
        self.measurements = HostMeasurements(runtime.path)
        self.monitor_lock = Lock()
        self.monitor_cache: tuple[float, Object] | None = None
        self.probe_lock = Lock()
        self.probes: OrderedDict[str, Object] = OrderedDict()

    def incident(self, component: str = "XRAY") -> Recovery:
        return Recovery(
            self.journal, component, now=time.time(), mono=time.monotonic(), boot=self.boot
        )

    def recovery_view(self, ready: bool) -> Object:
        main = self.incident().view(ready)
        service = dhcpv4.DHCP(self.runtime)
        active = False
        if service.intent.is_file():
            with suppress(GatewayError, OSError):
                active = service.active()
        main["dhcp"] = self.incident("DHCP").view(active)
        enabled = False
        with suppress(GatewayError, OSError):
            _, lan = self.runtime.gateway.read()
            enabled = isinstance(lan, LanEnrollment) and forwarding(lan.interface)
        main["forwarding"] = self.incident("FORWARDING").view(enabled)
        main["pause_requested"] = self.runtime.vpn_paused()
        main.update(self.runtime.controller_health())
        return main

    def supervise_forwarding(self) -> None:
        # ExecStart takes this same lock. Request only the enabled Kvazar unit,
        # then verify the scoped kernel setting on the next tick.
        incident = self.incident("FORWARDING")
        try:
            _, lan = self.runtime.gateway.read()
            if not isinstance(lan, LanEnrollment) or forwarding(lan.interface):
                incident.resolved()
                return
            self.runtime.gateway.check_environment()
            if verified_table(nft_inventory(), lan) is None:
                raise GatewayError("Missing forwarding guard")
            state = self.runtime.unit_properties(LAN_FORWARDING, "UnitFileState", "ActiveState")
            if state[b"UnitFileState"] != b"enabled" or state[b"ActiveState"] == b"active":
                incident.fault("FORWARDING_UNVERIFIED", "NEEDS_OPERATOR")
            elif state[b"ActiveState"] in {b"inactive", b"failed"} and incident.allowed():
                incident.claim("FORWARDING_INACTIVE")
                self.runtime.control("start", "--no-block", LAN_FORWARDING)
                incident.fault("FORWARDING_INACTIVE")
        except LinkUnavailable as error:
            incident.fault(str(error), "WAIT_NETWORK")
        except (GatewayError, OSError):
            incident.fault("FORWARDING_UNVERIFIED", "NEEDS_OPERATOR")

    def supervise_dhcp(self) -> None:
        service = dhcpv4.DHCP(self.runtime)
        incident = self.incident("DHCP")
        if not service.intent.exists(follow_symlinks=False):
            incident.resolved()
            return
        try:
            if service.active():
                service.wait_for_listener()
                incident.resolved()
                return
            if service.conflict.exists(follow_symlinks=False):
                incident.fault("DHCP_CONFLICT", "NEEDS_OPERATOR")
                return
            if (
                self.runtime.unit_properties(DHCPV4, "UnitFileState")[b"UnitFileState"]
                != b"enabled"
            ):
                incident.fault("DHCP_DISABLED", "NEEDS_OPERATOR")
                return
            settings = service.intent_settings()
            enrollment = service.enrollment()
            service.require_lan_dns(settings, enrollment)
            if not incident.allowed():
                return
            # The registered unit runs the full conflict check in ExecStartPre.
            # The refresh sandbox must never acquire raw packet capabilities.
            incident.claim("DHCP_INACTIVE")
            self.runtime.control("start", DHCPV4)
            service.wait_for_listener()
            incident.resolved()
        except (LinkUnavailable, dhcpv4.LANResolverUnavailable):
            incident.fault("DHCP_WAIT_NETWORK", "WAIT_NETWORK")
        except (OSError, GatewayError, ValueError, TypeError):
            if service.conflict.exists(follow_symlinks=False):
                incident.fault("DHCP_CONFLICT", "NEEDS_OPERATOR")
            elif incident.data.get("phase") == "VERIFYING":
                incident.fault("DHCP_START_FAILED")
            else:
                incident.fault("DHCP_UNVERIFIED", "NEEDS_OPERATOR")

    def skip_elapsed_slots(self) -> None:
        daily = self.daily_schedule()
        if daily is not None:
            now = time.time()
            with suppress(ZoneInfoNotFoundError):
                due = max(
                    (slot for slot in daily[0].slots(now) if daily[1] < slot <= now), default=None
                )
                if due is not None:
                    with self.journal.transaction() as db:
                        db.execute(
                            "UPDATE proxy_calendar SET consumed_at=max(consumed_at,?) WHERE id=1",
                            (due,),
                        )

    def defer(
        self, incident: Recovery, reason: str, *, network: bool = False, limited: bool = False
    ) -> str:
        self.tick_handled = True
        self.skip_elapsed_slots()
        try:
            if not self.runtime.verified_stopped() or not self.runtime.gateway.closed():
                self.runtime.management_stop()
            if not self.runtime.verified_stopped() or not self.runtime.gateway.closed():
                raise GatewayError("Closure not verified")
        except (OSError, GatewayError):
            self.cleanup()
            self.incident().fault("GUARD_UNVERIFIED", "NEEDS_OPERATOR")
            return "unverified"
        if not limited:
            incident.fault(reason, "WAIT_NETWORK" if network else "BACKOFF")
        return "stopped"

    def tick(self, request: Object) -> Object:
        self.tick_handled = False
        self.runtime.mark_tick()
        self.runtime.require_units_for_mutation()
        maintenance = netplan_host.Preparation(self.runtime).read()["state"] in netplan_host.PENDING
        artifact = self.runtime.recover_artifact()
        result: Object = {"refreshed": None}
        if artifact or maintenance:
            if not artifact:
                self.reconcile(automatic=True, maintenance=True)
            result["runtime"] = "maintenance"
        else:
            outcome = self.reconcile(automatic=True)
            if not self.tick_handled:
                result = obj(self.mutate(request))
                outcome = "stopped" if self.tick_handled else self.reconcile(scheduled=True)
            result["runtime"] = outcome
            self.supervise_forwarding()
            self.supervise_dhcp()
        self.runtime.mark_tick(completed=True)
        return result

    def worker(self, request: Object) -> Any:
        return worker(request)

    def snapshot(self) -> Object:
        return obj(self.worker({"command": "management-snapshot"}))

    def revision(
        self,
        snapshot: Object | None = None,
        *,
        running: bool | None = None,
        maintenance_settings: Object | None = None,
    ) -> str:
        meta = self.journal.snapshot()
        if running is None:
            running = meta["generation"] is not None
        if maintenance_settings is None:
            maintenance_settings, _ = self.maintenance_settings()
        policy = hashlib.sha256(POLICY.read_bytes()).hexdigest() if POLICY.is_file() else None
        dhcp = dhcpv4.DHCP(self.runtime)
        settings = dhcp.saved()
        return hmac.digest(
            meta["digest_key"],
            canonical(
                [
                    (self.snapshot() if snapshot is None else snapshot)["material"],
                    self.host_intent(),
                    interfaces(),
                    running,
                    self.runtime.vpn_paused(),
                    maintenance_settings.get("daily_schedule")
                    or maintenance_settings["restart_interval_seconds"],
                    str(CORE.resolve()),
                    policy,
                    local_dns.records(),
                    [
                        dhcp.intent.exists(follow_symlinks=False),
                        asdict(settings) if settings else None,
                        netplan_host.Preparation(self.runtime).read(),
                    ],
                ]
            ),
            "sha256",
        ).hex()

    def restart_interval(self) -> int | None:
        with self.journal.transaction(write=False) as db:
            row = db.execute("SELECT restart_interval_seconds FROM proxy_maintenance").fetchone()
        if row is not None:
            return int(row["restart_interval_seconds"])
        with suppress(GatewayError, OSError):
            return proxy_restart_interval()
        return None

    def daily_schedule(self) -> tuple[DailySchedule, int] | None:
        with self.journal.transaction(write=False) as db:
            row = db.execute("SELECT timezone,times,consumed_at FROM proxy_calendar").fetchone()
        if row is None:
            return None
        return DailySchedule(row["timezone"], tuple(json_value(row["times"]))), row["consumed_at"]

    def maintenance_settings(self) -> tuple[Object, tuple[DailySchedule, int] | None]:
        daily = self.daily_schedule()
        if daily is not None:
            schedule, _ = daily
            return {
                "restart_interval_seconds": 0,
                "daily_schedule": {"timezone": schedule.timezone, "times": list(schedule.times)},
            }, daily
        return {"restart_interval_seconds": self.restart_interval() or 0}, None

    def scheduled_restart_due(self) -> bool:
        daily = self.daily_schedule()
        if daily is None:
            interval = self.restart_interval()
            if interval is None:
                print(
                    "Invalid proxy maintenance settings; scheduled restart skipped", file=sys.stderr
                )
            return bool(interval and self.runtime.restart_due(interval))

        schedule, consumed = daily
        now = time.time()
        try:
            slots = schedule.slots(now)
        except ZoneInfoNotFoundError:
            print(
                "Proxy restart timezone is unavailable; scheduled restart skipped", file=sys.stderr
            )
            return False
        due = max(
            (
                slot
                for slot in slots
                if consumed < slot <= now and now - slot <= SCHEDULE_GRACE_SECONDS
            ),
            default=None,
        )
        if due is None:
            return False
        uptime = self.runtime.xray_uptime()
        if uptime is None:
            return False
        # Claim before stopping Xray so a killed controller cannot repeat the same slot.
        with self.journal.transaction() as db:
            db.execute("UPDATE proxy_calendar SET consumed_at=? WHERE id=1", (due,))
        return time.time() - uptime < due

    def maintenance(self) -> Object:
        settings, daily = self.maintenance_settings()
        interval = settings["restart_interval_seconds"]
        meta = self.journal.snapshot()
        next_restart = None
        if (interval or daily is not None) and meta["generation"] and not meta["recovery"]:
            with suppress(GatewayError, OSError, ZoneInfoNotFoundError):
                if self.runtime.gateway.mode() != "DIRECT" and not self.runtime.vpn_paused():
                    uptime = self.runtime.xray_uptime()
                    if uptime is not None:
                        now = time.time()
                        if daily is None:
                            next_restart = timestamp(int(now + max(0, interval - uptime)))
                        else:
                            schedule, consumed = daily
                            after = max(consumed, now - SCHEDULE_GRACE_SECONDS, now - uptime)
                            slot = next(
                                (slot for slot in schedule.slots(now) if slot > after), None
                            )
                            if slot is not None:
                                next_restart = timestamp(slot)
        return {
            "revision": self.revision(maintenance_settings=settings),
            **settings,
            "next_restart_at": next_restart,
        }

    def host_intent(self) -> str | None:
        try:
            return generation(self.runtime.gateway.path.read_bytes())
        except FileNotFoundError:
            return None

    def ready(self) -> bool:
        try:
            return self.runtime.ready_now()
        except (OSError, GatewayError):
            return False

    def status(self, snapshot: Object | None = None, revision: str | None = None) -> Object:
        snapshot = self.snapshot() if snapshot is None else snapshot
        runtime = self.runtime
        meta = self.journal.snapshot()
        now = timestamp()
        with self.journal.transaction(write=False) as db:
            job = db.execute("""
                SELECT id,method,state FROM jobs WHERE state IN ('PENDING','RUNNING')
                ORDER BY CASE method WHEN 'runtime.stop' THEN 0 ELSE 1 END, seq LIMIT 1
                """).fetchone()
            transition = db.execute("""
                SELECT params FROM jobs WHERE method='mode.set' AND state IN ('PENDING','RUNNING')
                ORDER BY seq LIMIT 1
                """).fetchone()
        mode, enrollment = runtime.gateway.read()
        selected = selection_view(snapshot["selection"])
        committed = meta["generation"]
        current = generation(runtime.current_bytes())
        ready = bool(committed and current == committed and self.ready())
        protection = runtime.gateway.protection(ready).upper()
        ready = ready and (mode != "GATEWAY" or protection == "INTERCEPTING")
        verified_stopped = not ready and runtime.verified_stopped()
        runtime_state = "READY" if ready else "STOPPED" if verified_stopped else "DEGRADED"
        if job and job["state"] == "RUNNING" and job["method"] == "runtime.start" and not committed:
            runtime_state = "STARTING"
        degraded = protection == "UNVERIFIED" or bool(meta["recovery"])
        warnings = ["GUARD_UNVERIFIED"] if protection == "UNVERIFIED" else []
        if meta["recovery"]:
            warnings.append("RECOVERY_REQUIRED")
        recovery = self.recovery_view(ready)
        requested = json_value(transition["params"])["target"]["mode"] if transition else mode
        return {
            "revision": revision or self.revision(snapshot),
            "observed_at": now,
            "registered": runtime.registered(),
            "host": {
                "mode": requested,
                "effective_mode": None if degraded else mode,
                "phase": "DEGRADED" if degraded else "TRANSITIONING" if transition else "VERIFIED",
            },
            "selection": selected,
            "requested_running": committed is not None,
            "recovery": observed(recovery, now),
            "runtime": observed(runtime_state, now),
            "protection": observed(protection, now),
            "vpn_paused": observed(
                runtime.vpn_paused() if ready and isinstance(enrollment, LanEnrollment) else None,
                now,
            ),
            "active_selection": observed(
                {"generation_id": committed, "selection": selected} if ready else None, now
            ),
            "observed_endpoint_ids": observed(None, now),
            "health": {
                "agent": "DEGRADED" if degraded else "READY",
                "refresh": "UNKNOWN"
                if recovery["controller"] == "RUNNING"
                else recovery["controller"],
            },
            "traffic": observed(None, now),
            "device_count": observed(
                None if isinstance(enrollment, LanEnrollment) else int(enrollment is not None), now
            ),
            "update_available": observed(None, now),
            "warning_codes": warnings,
            "pending_operation_id": job["id"] if job else None,
        }

    def runtime_receipt(self, committed: str | None) -> Object:
        mode = self.runtime.gateway.mode()
        protection = self.runtime.gateway.protection(committed is not None).upper()
        return {
            "requested_running": committed is not None,
            "effective_mode": mode if protection != "UNVERIFIED" else None,
            "protection": observed(protection, timestamp()),
            "active_generation_id": committed,
        }

    def require_stopped(self, *, except_job: str | None = None) -> None:
        with self.journal.transaction(write=False) as db:
            meta = self.journal.meta(db)
            pending = db.execute(
                """
                SELECT 1 FROM jobs WHERE method IN ('runtime.start','runtime.restart')
                AND state IN ('PENDING','RUNNING') AND id!=?
                """,
                (except_job or "",),
            ).fetchone()
        if meta["generation"] or meta["recovery"] or pending or not self.runtime.verified_stopped():
            raise APIError("RUNTIME_NOT_STOPPED")

    def require_lan_policy(self, policy: str) -> None:
        if not isinstance(self.runtime.gateway.read()[1], LanEnrollment):
            raise unavailable("devices.set_policy", "MODE_RESTRICTED")
        if policy not in {"DIRECT", "ROUTING_RULES"}:
            raise unavailable(f"devices.policy.{policy.lower()}")

    def initialize(self) -> None:
        meta = self.journal.snapshot()
        if meta["initialized"]:
            return
        state = self.snapshot()
        current = self.runtime.current_bytes()
        prior = None
        if (
            state["running"]
            and current is not None
            and current == self.runtime.verified_bytes()
            and self.ready()
            and self.runtime.approved(validate=True) == current
        ):
            prior = generation(current)
        if not prior and current is not None:
            self.runtime.management_stop()
        self.worker({"command": "discard"})
        self.worker({"command": "stop"})
        with self.journal.transaction() as db:
            db.execute("UPDATE meta SET initialized=1,generation=? WHERE id=1", (prior,))

    def submit(self, uid: int, method: str, value: object) -> object:
        params = params_for(method, value)
        if method in GATED:
            raise unavailable(method)
        if method not in WRITES:
            return self.read(method, params)
        previous = self.journal.receipt(uid, method, params)
        if previous is not None:
            return {"operation_id": previous}
        if method == "devices.set_policy":
            self.require_lan_policy(params["policy"])
        self.require_registration(method)
        revision = self.revision() if "expected_revision" in params else ""
        if (
            method == "mode.set"
            and params["confirm"] == "GATEWAY"
            and params["expected_revision"] != revision
        ):
            with self.journal.transaction(write=False) as db:
                matching_plan = db.execute(
                    "SELECT 1 FROM plans WHERE id=? AND uid=? AND context=? AND revision=? AND expires>?",
                    (
                        params["plan_id"],
                        uid,
                        params["session_context"],
                        params["expected_revision"],
                        time.time(),
                    ),
                ).fetchone()
            if matching_plan:
                self.require_stopped()
        job = self.journal.admit(uid, method, params, revision)
        return {"operation_id": job}

    def require_registration(self, method: str) -> None:
        if (
            method in RUNTIME_METHODS
            or method
            in {
                "devices.set_policy",
                "network.prepare",
                "network.apply",
                "connection.switch",
                "servers.probe",
            }
        ) and not self.runtime.registered():
            raise unavailable(method, "HOST_SETUP_REQUIRED")

    def commit_id(self, *, staged: bool = False) -> str | None:
        identity = obj(self.worker({"command": "management-commit-id", "staged": staged}))[
            "commit_id"
        ]
        if identity is not None and not isinstance(identity, str):
            raise GatewayError("Invalid native commit identity")
        return identity

    def pending(self) -> bool:
        with self.journal.transaction(write=False) as db:
            return (
                db.execute(
                    "SELECT 1 FROM jobs WHERE state IN ('PENDING','RUNNING') LIMIT 1"
                ).fetchone()
                is not None
            )

    def boundary(
        self,
        entry: sqlite3.Row,
        deadline: float,
        phase: str,
        *,
        launch: bool = True,
    ) -> None:
        with self.journal.transaction() as db:
            if entry["fence"] != self.journal.meta(db)["fence"]:
                raise APIError("SUPERSEDED")
            if time.monotonic() >= deadline:
                raise APIError("OUTCOME_UNKNOWN")
            if launch:
                self.journal.check_launch(db, job=entry["id"])
            db.execute("UPDATE jobs SET phase=? WHERE id=?", (phase, entry["id"]))

    def stop(self, *, require_guard: bool = True, preserve_pause: bool = False) -> None:
        with self.journal.transaction() as db:
            db.execute("UPDATE meta SET generation=NULL,recovery=1 WHERE id=1")
            db.execute("DELETE FROM subscription_reload")
            db.execute("DELETE FROM service_recovery WHERE component='XRAY'")
        try:
            self.runtime.management_stop()
        except (GatewayError, OSError):
            if (
                self.runtime.gateway.mode() == "GATEWAY"
                and self.runtime.gateway.protection(False) == "unverified"
            ):
                raise APIError("GUARD_UNVERIFIED") from None
            raise APIError("RECOVERY_REQUIRED") from None
        if not self.runtime.verified_stopped():
            raise APIError("RECOVERY_REQUIRED")
        self.runtime.remove_file(self.runtime.verified)
        if not preserve_pause:
            self.runtime.remove_file(self.runtime.pause_intent)
        if (
            require_guard
            and self.runtime.gateway.mode() == "GATEWAY"
            and self.runtime.gateway.protection(False) != "guarded"
        ):
            raise APIError("GUARD_UNVERIFIED")
        with self.journal.transaction() as db:
            db.execute("UPDATE meta SET recovery=0 WHERE id=1")

    def cleanup(self, *, preserve_pause: bool = False) -> bool:
        try:
            self.stop(preserve_pause=preserve_pause)
        except (APIError, GatewayError, OSError):
            return False
        return True

    def approved(
        self, *, staged: bool = False, provenance: list[Object] | None = None
    ) -> bytes | None:
        return self.runtime.approved(validate=True, staged=staged, provenance=provenance)

    def record_routing(self, candidate: bytes, origins: list[Object]) -> None:
        data = canonical({"generation": generation(candidate), "origins": origins})
        try:
            with suppress(FileNotFoundError), self.routing_provenance.open("rb") as stream:
                if stream.read(len(data) + 1) == data:
                    return
            atomic(self.routing_provenance, data)
        except OSError:
            with suppress(OSError):
                self.routing_provenance.unlink(missing_ok=True)

    def activate(
        self, candidate: bytes, boundary: Callable[[str], None], *, staged: bool = False
    ) -> None:
        origins: list[Object] = []
        self.runtime.management_start(
            candidate, boundary, lambda: self.approved(staged=staged, provenance=origins)
        )
        self.record_routing(candidate, origins)

    def start(self, entry: sqlite3.Row, deadline: float) -> None:
        job = entry["id"]
        mode = self.runtime.gateway.mode()
        if mode == "DIRECT":
            raise APIError("HOST_MODE_CONFLICT", mode=mode)
        previous = self.journal.snapshot()["generation"]
        restarting = entry["method"] == "runtime.restart"
        if restarting and not previous:
            raise APIError("VALIDATION_FAILED")
        if not previous and not self.runtime.verified_stopped():
            raise APIError("RUNTIME_NOT_STOPPED")
        backup = self.runtime.verified_bytes()

        def boundary(phase: str) -> None:
            self.boundary(entry, deadline, phase)

        try:
            boundary("VALIDATE")
            self.runtime.gateway.check_environment()
            try:
                origins: list[Object] = []
                candidate = self.approved(provenance=origins)
                if candidate is None:
                    raise APIError("VALIDATION_FAILED")
                self.runtime.validate(candidate)
            except LinkUnavailable:
                raise
            except GatewayError:
                raise APIError("VALIDATION_FAILED") from None
            if not (previous == generation(candidate) and self.ready() and not restarting):
                self.activate(candidate, boundary)
            else:
                self.record_routing(candidate, origins)
            committed = generation(candidate)
            receipt = self.runtime_receipt(committed)
            if mode == "GATEWAY" and receipt["protection"]["value"] != "INTERCEPTING":
                raise APIError("GUARD_UNVERIFIED")
            revision = self.revision(running=True)
            with self.journal.transaction() as db:
                self.journal.check_launch(db, job=job)
                db.execute("UPDATE meta SET generation=?,recovery=0 WHERE id=1", (committed,))
                db.execute("DELETE FROM service_recovery WHERE component='XRAY'")
                self.journal.finish(db, job, revision, result=receipt)
        except (APIError, GatewayError, OSError) as exc:
            error = exc if isinstance(exc, APIError) else APIError("APPLY_FAILED")
            with self.journal.transaction(write=False) as db:
                fenced = self.journal.meta(db)["fence"] != entry["fence"]
            if fenced:
                error = APIError("SUPERSEDED")
            if not fenced and previous and isinstance(exc, LinkUnavailable):
                clean = self.defer(self.incident(), str(exc), network=True) == "stopped"
                self.finish_error(
                    entry, error if clean else APIError("RECOVERY_REQUIRED"), unknown=not clean
                )
                return
            restored, clean = self.restore_committed(
                previous if not fenced and restarting else None, backup, boundary
            )
            self.finish_error(
                entry,
                error if clean else APIError("RECOVERY_REQUIRED"),
                unknown=not clean,
                restored=restored,
            )

    def change_pause(self, entry: sqlite3.Row, deadline: float) -> None:
        runtime = self.runtime
        mode, enrollment = runtime.gateway.read()
        if (
            mode != "GATEWAY"
            or not isinstance(enrollment, LanEnrollment)
            or not enrollment.dns_guard
        ):
            raise unavailable(entry["method"], "MODE_RESTRICTED")
        previous = runtime.verified_bytes()
        committed = self.journal.snapshot()["generation"]
        if (
            previous is None
            or generation(previous) != committed
            or runtime.current_bytes() != previous
            or not runtime.lan_dns_ready(enrollment, previous)
        ):
            raise APIError("VALIDATION_FAILED", reason_code="PAUSE_REQUIRES_READY_LAN_DNS")
        wanted = entry["method"] == "runtime.pause"
        if wanted == runtime.vpn_paused():
            self.complete(entry, self.runtime_receipt(committed) | {"vpn_paused": wanted})
            return

        def boundary(phase: str) -> None:
            self.boundary(entry, deadline, phase)

        try:
            boundary("PAUSE_VALIDATE")
            candidate = runtime.approved(validate=True, paused=wanted)
            if candidate is None or configured_lan_dns(candidate) != enrollment.address:
                raise GatewayError("The transition cannot preserve LAN DNS")
            runtime.validate(candidate)
        except GatewayError:
            raise APIError(
                "VALIDATION_FAILED", reason_code="PAUSE_REQUIRES_READY_LAN_DNS"
            ) from None
        try:
            boundary("PAUSE_SWITCH")
            runtime.gateway.close()
            if wanted:
                atomic(runtime.pause_intent, b"paused\n")
            else:
                runtime.remove_file(runtime.pause_intent)
            self.activate(candidate, boundary)
            if not runtime.lan_dns_ready(enrollment, candidate):
                raise GatewayError("Could not verify LAN DNS after the transition")
            committed = generation(candidate)
            result = self.runtime_receipt(committed) | {"vpn_paused": wanted}
            revision = self.revision(running=True)
            with self.journal.transaction() as db:
                self.journal.check_launch(db, job=entry["id"])
                db.execute("UPDATE meta SET generation=?,recovery=0 WHERE id=1", (committed,))
                db.execute("DELETE FROM service_recovery WHERE component='XRAY'")
                self.journal.finish(db, entry["id"], revision, result=result)
        except (OSError, GatewayError, APIError) as error:
            if not self.cleanup():
                raise APIError("RECOVERY_REQUIRED") from None
            if isinstance(error, APIError):
                raise
            raise APIError("APPLY_FAILED", reason_code="PAUSE_SWITCH_FAILED") from None

    def restore_committed(
        self, previous: str | None, candidate: bytes | None, boundary: Callable[[str], None]
    ) -> tuple[bool, bool]:
        if previous and candidate is not None and generation(candidate) == previous:
            try:
                if self.restore(candidate, boundary, report_transient=True):
                    return True, True
            except (LinkUnavailable, RuntimeUnavailable) as error:
                safe = (
                    self.defer(
                        self.incident(), str(error), network=isinstance(error, LinkUnavailable)
                    )
                    == "stopped"
                )
                return False, safe
        return False, self.cleanup()

    def restore(
        self, candidate: bytes, boundary: Callable[[str], None], *, report_transient: bool = False
    ) -> bool:
        try:
            self.runtime.gateway.check_environment()
            if self.approved() != candidate:
                return False
            boundary("RESTORE")
            self.activate(candidate, boundary)
            boundary("VERIFY_RESTORE")
            return (
                self.runtime.gateway.mode() != "GATEWAY"
                or self.runtime.gateway.protection(True) == "intercepting"
            )
        except (LinkUnavailable, RuntimeUnavailable):
            if report_transient:
                raise
            return False
        except (APIError, GatewayError, OSError):
            return False

    def finish_error(
        self,
        entry: sqlite3.Row,
        error: APIError,
        *,
        unknown: bool = False,
        restored: bool = False,
    ) -> None:
        try:
            revision = self.revision()
        except (GatewayError, OSError):
            revision = None
        with self.journal.transaction() as db:
            state = (
                "UNKNOWN"
                if unknown
                else "SUPERSEDED"
                if error.error["code"] == "SUPERSEDED"
                else "FAILED"
            )
            recovery = "NONE"
            if unknown:
                recovery = "NEEDS_OPERATOR"
            elif restored:
                recovery = "PREVIOUS_APPROVED"
            elif self.runtime.gateway.mode() == "GATEWAY":
                recovery = "GUARDED"
            self.journal.finish(
                db, entry["id"], revision, error=error.error, state=state, recovery=recovery
            )

    def recover(self) -> None:
        self.journal.reap_secret()
        self.initialize()
        entry = self.journal.work(interrupted=True)
        if entry is None:
            return
        method = entry["method"]
        if method in {"runtime.stop", "runtime.maintenance.set"}:
            self.execute(entry)
        elif method in {"runtime.start", "runtime.restart"}:
            previous = self.journal.snapshot()["generation"]
            candidate = self.runtime.verified_bytes()
            deadline = time.monotonic() + 180
            restored, clean = self.restore_committed(
                previous, candidate, lambda phase: self.boundary(entry, deadline, phase)
            )
            fenced = entry["fence"] != self.journal.snapshot()["fence"]
            code = (
                ("SUPERSEDED" if fenced else "START_INTERRUPTED") if clean else "RECOVERY_REQUIRED"
            )
            self.finish_error(entry, APIError(code), unknown=not clean, restored=restored)
        elif method in PAUSE_METHODS:
            clean = self.cleanup()
            self.finish_error(
                entry,
                APIError("OUTCOME_UNKNOWN" if clean else "RECOVERY_REQUIRED"),
                unknown=not clean,
            )
        elif method == "servers.probe":
            self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
        elif method == "mode.set":
            target = json_value(entry["params"])["target"]
            if target["mode"] == "DIRECT":
                self.execute(entry, resuming=True)
            else:
                self.recover_mode(entry, target)
        elif method == "devices.set_policy":
            try:
                self.runtime.gateway.arm()
            except (GatewayError, OSError):
                self.finish_error(entry, APIError("RECOVERY_REQUIRED"), unknown=True)
            else:
                self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
        elif method == "dns.replace":
            if local_dns.load(local_dns.USER) == json_value(entry["params"])["records"]:
                self.execute(entry, resuming=True)
            else:
                self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
        elif method == "network.apply":
            change = json_value(entry["params"])["target"]["change"]
            if change["kind"] == "DHCPV4_HOST":
                preparation = netplan_host.Preparation(self.runtime).read()
                if preparation.get("operation") == entry["id"]:
                    self.complete(entry, {"host_preparation_state": preparation["state"]})
                else:
                    self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
                return
            dhcp = dhcpv4.DHCP(self.runtime)
            try:
                if change["action"] in {"ENABLE", "DISABLE"} and (
                    dhcp.intent.exists() or dhcp.active()
                ):
                    dhcp.disable()
            except (OSError, GatewayError):
                self.finish_error(entry, APIError("RECOVERY_REQUIRED"), unknown=True)
            else:
                self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
        elif entry["checkpoint"] is not None:
            self.recover_checkpoint(entry)
        else:
            self.worker({"command": "discard"})
            fenced = entry["fence"] != self.journal.snapshot()["fence"]
            if fenced:
                clean = self.cleanup()
            else:
                try:
                    self.reconcile()
                    clean = True
                except (APIError, GatewayError, OSError):
                    clean = False
            code = "OUTCOME_UNKNOWN" if clean else "RECOVERY_REQUIRED"
            self.finish_error(entry, APIError(code), unknown=True)
        self.journal.release_secret(entry["id"])

    def recover_mode(self, entry: sqlite3.Row, target: Object) -> None:
        mode, enrollment = self.runtime.gateway.read()
        if mode == target["mode"] == "TEST":
            self.complete(
                entry,
                {
                    "effective_mode": "TEST",
                    "protection": observed("OFF", timestamp()),
                    "client_route_action": "NONE",
                },
            )
            return
        if (
            mode == target["mode"] == "GATEWAY"
            and isinstance(enrollment, LanEnrollment)
            and target.get("lan_gateway")
            == {"interface": enrollment.interface, "upstream_ipv4": enrollment.upstream}
            and self.cleanup()
            and forwarding(enrollment.interface)
        ):
            self.complete(
                entry,
                {
                    "effective_mode": "GATEWAY",
                    "protection": observed("GUARDED", timestamp()),
                    "client_route_action": "NONE",
                },
            )
            return
        if (
            mode == target["mode"] == "GATEWAY"
            and enrollment is not None
            and not isinstance(enrollment, LanEnrollment)
        ):
            expected = target["enrollment"]
            actual = {
                "interface": enrollment.interface,
                "client_ipv4": enrollment.client,
                "client_mac": enrollment.mac,
            }
            if expected == actual and self.cleanup():
                self.complete(
                    entry,
                    {
                        "effective_mode": "GATEWAY",
                        "protection": observed("GUARDED", timestamp()),
                        "client_route_action": "NONE",
                    },
                )
                return
        self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)

    def reconcile(
        self,
        *,
        preserve_intent: bool = False,
        scheduled: bool = False,
        automatic: bool = False,
        maintenance: bool = False,
    ) -> str:
        meta = self.journal.snapshot()
        if meta["recovery"]:
            return "stopped" if self.cleanup() else "unverified"
        if not meta["generation"]:
            if self.runtime.current_bytes() is not None:
                self.stop()
            return "stopped"
        with self.journal.transaction() as db:
            fence = self.journal.check_launch(db)
            pending_reload = db.execute("SELECT * FROM subscription_reload WHERE id=1").fetchone()
        if pending_reload is not None and pending_reload["fence"] != fence:
            return "stopped" if self.cleanup() else "unverified"
        if pending_reload is not None and pending_reload["commit_id"] != self.commit_id():
            # The worker never committed the refresh. Recover the previous approved state.
            self.worker({"command": "discard"})
            with self.journal.transaction() as db:
                db.execute("DELETE FROM subscription_reload")
            pending_reload = None
        expected = meta["generation"] if pending_reload is None else pending_reload["generation"]

        def boundary(phase: str) -> None:
            with self.journal.transaction() as db:
                if fence != self.journal.check_launch(db):
                    raise APIError("SUPERSEDED")
                db.execute("UPDATE meta SET controller_phase=? WHERE id=1", (phase,))

        automatic = scheduled or automatic
        incident = self.incident()

        def stop_failed_activation(reason: str = "APPROVAL_FAILED") -> str:
            if preserve_intent:
                self.runtime.management_stop()
                return "stopped" if self.runtime.verified_stopped() else "unverified"
            clean = self.cleanup()
            if automatic:
                self.tick_handled = True
                self.incident().fault(reason, "NEEDS_OPERATOR")
            return "stopped" if clean else "unverified"

        try:
            self.runtime.gateway.check_environment()
            origins: list[Object] = []
            candidate = self.approved(provenance=origins)
        except LinkUnavailable as error:
            if automatic:
                return self.defer(incident, str(error), network=True)
            return stop_failed_activation("HOST_UNAVAILABLE")
        except (GatewayError, OSError):
            return stop_failed_activation("PREFLIGHT_REJECTED")
        if candidate is None or generation(candidate) != expected:
            return stop_failed_activation()

        matches = self.runtime.current_bytes() == candidate == self.runtime.verified_bytes()
        ready = matches and self.ready()
        intercepted = (
            self.runtime.gateway.mode() != "GATEWAY"
            or self.runtime.gateway.protection(ready) == "intercepting"
        )
        dns_failed = False
        retry_probe = incident.data.get("outcome") == "PENDING" and incident.data.get("reason") in {
            "LAN_DNS_UNREADY",
            "LISTENER_UNREADY",
        }
        if automatic and not scheduled and ready and (intercepted or retry_probe):
            try:
                dns_failed = not self.runtime.check_lan_dns(candidate)
            except (GatewayError, OSError):
                return stop_failed_activation("GUARD_UNVERIFIED")
            ready = not dns_failed
            if ready and not intercepted and retry_probe and not maintenance:
                try:
                    if not self.runtime.gateway.closed() or self.approved() != candidate:
                        return stop_failed_activation()
                    boundary("OPEN_ADMISSION")
                    self.runtime.gateway.open()
                    boundary("VERIFY_RESTORE")
                    intercepted = self.runtime.gateway.protection(self.ready()) == "intercepting"
                except LinkUnavailable as error:
                    return self.defer(incident, str(error), network=True)
                except APIError:
                    self.runtime.management_stop()
                    raise
                except (GatewayError, OSError):
                    return stop_failed_activation("GUARD_UNVERIFIED")
        healthy = ready and intercepted
        if maintenance:
            self.skip_elapsed_slots()
            if not healthy:
                return self.defer(incident, "MAINTENANCE", network=True)
            return "ready"
        preventive = (
            healthy
            and scheduled
            and pending_reload is None
            and not self.runtime.vpn_paused()
            and self.scheduled_restart_due()
        )
        if healthy and not preventive:
            self.record_routing(candidate, origins)
            incident.resolved()
        elif not automatic:
            if not self.restore(candidate, boundary):
                return stop_failed_activation()
        else:
            self.tick_handled = True
            if not healthy:
                self.skip_elapsed_slots()
            if not incident.allowed():
                if not healthy:
                    return self.defer(incident, incident.data["reason"], limited=True)
                return "ready"
            reason = "SCHEDULED_RESTART" if preventive else "XRAY_INACTIVE"
            if matches and not ready and self.runtime.active_service():
                reason = "LAN_DNS_UNREADY" if dns_failed else "LISTENER_UNREADY"
                if not retry_probe and incident.data.get("phase") != "VERIFYING":
                    try:
                        self.runtime.gateway.close()
                        if not self.runtime.gateway.closed():
                            raise GatewayError("Closure not verified")
                    except (OSError, GatewayError):
                        return stop_failed_activation("GUARD_UNVERIFIED")
                    incident.fault(reason)
                    return "stopped"
            elif ready and not intercepted:
                reason = "INTERCEPTION_LOST"
            elif pending_reload is not None:
                reason = "SUBSCRIPTION_RELOAD"
            boundary("RECOVERY_VALIDATE")
            try:
                self.runtime.gateway.check_environment()
                if self.approved() != candidate:
                    return stop_failed_activation()
                boundary("RECOVERY_START")
                incident.claim(reason)
                self.activate(candidate, boundary)
                boundary("VERIFY_RESTORE")
                if not self.ready() or (
                    self.runtime.gateway.mode() == "GATEWAY"
                    and self.runtime.gateway.protection(True) != "intercepting"
                ):
                    raise RuntimeUnavailable("READINESS_FAILED")
            except LinkUnavailable as error:
                return self.defer(incident, str(error), network=True)
            except RuntimeUnavailable as error:
                return self.defer(incident, str(error))
            except APIError:
                self.runtime.management_stop()
                raise
            except (GatewayError, OSError):
                return stop_failed_activation("ACTIVATION_REJECTED")
            self.incident().resolved()
            if preventive:
                return "restarted"
        if pending_reload is not None:
            with self.journal.transaction() as db:
                if fence != self.journal.check_launch(db):
                    raise APIError("SUPERSEDED")
                db.execute("UPDATE meta SET generation=? WHERE id=1", (expected,))
                if incident.data:
                    # Carry the bounded budget across a committed subscription reload.
                    saved = db.execute(
                        "SELECT data FROM service_recovery WHERE component='XRAY'"
                    ).fetchone()
                    if saved:
                        db.execute(
                            "UPDATE service_recovery SET data=? WHERE component='XRAY'",
                            (canonical({**json_value(saved["data"]), "generation": expected}),),
                        )
                db.execute("DELETE FROM subscription_reload")
        return "ready"

    def recover_checkpoint(self, entry: sqlite3.Row) -> None:
        checkpoint = json_value(entry["checkpoint"])
        identity = checkpoint.get("commit_id")
        if identity is None:
            self.worker({"command": "discard"})
            self.cleanup()
            self.finish_error(entry, APIError("OUTCOME_UNKNOWN"), unknown=True)
            return
        if self.commit_id() != identity:
            self.worker({"command": "discard"})
            recorded = self.journal.snapshot()
            if recorded["fence"] != entry["fence"]:
                clean = self.cleanup()
                self.finish_error(
                    entry,
                    APIError("SUPERSEDED" if clean else "RECOVERY_REQUIRED"),
                    unknown=not clean,
                )
            elif recorded["generation"] and self.reconcile() != "ready":
                self.finish_error(entry, APIError("RECOVERY_REQUIRED"), unknown=True)
            else:
                self.finish_error(entry, APIError("APPLY_FAILED"))
            return
        committed = checkpoint["generation"]
        if committed is not None:
            try:
                candidate = self.approved()
                if (
                    generation(candidate) != committed
                    or not self.ready()
                    or self.runtime.current_bytes() != candidate
                ):
                    raise APIError("RECOVERY_REQUIRED")
                with self.journal.transaction() as db:
                    self.journal.check_launch(db, job=entry["id"])
                    db.execute("UPDATE meta SET generation=? WHERE id=1", (committed,))
            except (GatewayError, APIError, OSError):
                clean = self.cleanup()
                recovery = "NONE" if clean else "NEEDS_OPERATOR"
                if clean and self.runtime.gateway.mode() == "GATEWAY":
                    recovery = "GUARDED"
                self.complete(entry, checkpoint["result"], recovery=recovery)
                return
        self.complete(entry, checkpoint["result"])

    def complete(self, entry: sqlite3.Row, result: Object, *, recovery: str = "NONE") -> None:
        revision = self.revision()
        with self.journal.transaction() as db:
            self.journal.finish(db, entry["id"], revision, result=result, recovery=recovery)

    def execute(self, entry: sqlite3.Row, *, resuming: bool = False) -> None:
        method = entry["method"]
        params = json_value(entry["params"])
        deadline = time.monotonic() + (
            30
            if method
            in {"connection.validate", "routing.validate", "mode.prepare", "network.prepare"}
            else 180
        )
        try:
            self.require_registration(method)
            if method == "runtime.stop":
                self.stop()
                self.complete(entry, self.runtime_receipt(None))
                return
            if method == "mode.prepare" and params["target"] == "GATEWAY":
                self.require_stopped()
            if method == "mode.set" and params["target"]["mode"] == "GATEWAY":
                self.require_stopped()
            if not resuming and entry["expires"] is not None and time.time() >= entry["expires"]:
                raise APIError("PLAN_EXPIRED")
            if not resuming and "expected_revision" in params:
                revision = self.revision()
                if params["expected_revision"] != revision:
                    raise APIError("REVISION_CONFLICT", current_revision=revision)
            if method == "runtime.maintenance.set":
                interval = params.get("restart_interval_seconds", 0)
                daily = params.get("daily_schedule")
                settings: Object = {"restart_interval_seconds": interval}
                if daily is not None:
                    settings["daily_schedule"] = daily
                revision = self.revision(maintenance_settings=settings)
                with self.journal.transaction() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO proxy_maintenance VALUES (1, ?)", (interval,)
                    )
                    if daily is None:
                        db.execute("DELETE FROM proxy_calendar")
                    else:
                        db.execute(
                            """INSERT INTO proxy_calendar VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                            timezone=excluded.timezone,times=excluded.times,consumed_at=excluded.consumed_at
                            WHERE timezone!=excluded.timezone OR times!=excluded.times""",
                            (daily["timezone"], canonical(daily["times"]), int(time.time())),
                        )
                    self.journal.finish(db, entry["id"], revision, result=settings)
                return
            if method in {"runtime.start", "runtime.restart"}:
                self.start(entry, deadline)
                return
            if method in PAUSE_METHODS:
                self.change_pause(entry, deadline)
                return
            if method.startswith("mode."):
                result = self.mode(entry, params, deadline, resuming=resuming)
            elif method in {"network.prepare", "network.apply"}:
                result = self.network_settings(entry, params, deadline)
            elif method == "devices.set_policy":
                self.require_lan_policy(params["policy"])
                self.boundary(entry, deadline, "DEVICE_POLICY_APPLY", launch=False)
                try:
                    result = self.runtime.gateway.set_device_policy(
                        params["device_id"], params["policy"], params.get("ipv4")
                    )
                except LookupError:
                    raise APIError("NOT_FOUND") from None
                except GatewayError:
                    raise APIError("NETWORK_CONFLICT") from None
            elif method.startswith(("connection.", "routing.")):
                result = self.change_candidate(entry, params, deadline)
            elif method == "servers.probe":
                result = self.probe_servers(entry, params, min(deadline, time.monotonic() + 40))
            elif method == "dns.replace":
                result = self.replace_dns(entry, params, deadline)
            else:
                result = self.resources(entry, params, deadline)
            self.complete(entry, result)
        except CompletedError:
            pass
        except APIError as error:
            self.finish_error(entry, error, unknown=error.error["code"] == "RECOVERY_REQUIRED")
        except (OSError, GatewayError):
            code = "VALIDATION_FAILED" if method.endswith(".validate") else "APPLY_FAILED"
            self.finish_error(entry, APIError(code))
        finally:
            if params.get("sealed"):
                self.journal.release_secret(entry["id"])

    def mode(
        self,
        entry: sqlite3.Row,
        params: Object,
        deadline: float,
        *,
        resuming: bool,
    ) -> Object:
        runtime = self.runtime

        def boundary(phase: str) -> None:
            self.boundary(entry, deadline, phase, launch=False)

        boundary("MODE_PREFLIGHT")
        if netplan_host.Preparation(runtime).read()["state"] in netplan_host.PENDING:
            raise APIError("NETWORK_CONFLICT", reason_code="HOST_PREPARATION_PENDING")
        if entry["method"] == "mode.prepare":
            target: Object = {
                key: params[key]
                for key in ("target", "enrollment", "lan_gateway", "upstream_restored")
                if key in params
            }
            if target["target"] == "DIRECT" and not self.check_lan_teardown(target):
                target.pop("upstream_restored", None)
            if target["target"] == "GATEWAY":
                if runtime.gateway.mode() == "GATEWAY":
                    raise APIError("HOST_MODE_CONFLICT", mode="GATEWAY")
                lan = target.get("lan_gateway")
                lan_dns = None
                try:
                    if lan is not None:
                        subnet = runtime.gateway.preview_lan(lan["interface"], lan["upstream_ipv4"])
                        if isinstance(subnet, LanEnrollment) and subnet.dns_guard:
                            lan_dns = subnet.address
                        target["lan_gateway"] = {
                            "interface": subnet.interface,
                            "upstream_ipv4": subnet.upstream,
                        }
                    else:
                        client = target["enrollment"]
                        normalized = runtime.gateway.preview(
                            client["interface"], client["client_ipv4"], client["client_mac"]
                        )
                        target["enrollment"] = {
                            "interface": normalized.interface,
                            "client_ipv4": normalized.client,
                            "client_mac": normalized.mac,
                        }
                except (GatewayError, OSError, ValueError):
                    raise APIError("NETWORK_CONFLICT") from None
                boundary("MODE_VALIDATE_PROFILE")
                try:
                    candidate = runtime.approved(validate=True, transparent=True, lan_dns=lan_dns)
                except (GatewayError, OSError):
                    raise APIError(
                        "VALIDATION_FAILED", reason_code="CANDIDATE_BUILD_FAILED"
                    ) from None
                if candidate is None:
                    raise APIError("ENTITLEMENT_UNAVAILABLE")
                try:
                    runtime.validate(candidate)
                except XrayConfigRejected as error:
                    raise APIError("VALIDATION_FAILED", reason_code=error.reason_code) from None
                except (GatewayError, OSError):
                    raise APIError(
                        "VALIDATION_FAILED", reason_code="CANDIDATE_CHECK_FAILED"
                    ) from None
            if target["target"] == "TEST" and runtime.gateway.mode() == "GATEWAY":
                raise APIError("HOST_MODE_CONFLICT", mode="GATEWAY")
            if target["target"] == "GATEWAY":
                self.require_stopped()
            stored: Object = {"mode": target["target"]}
            stored.update(
                {
                    key: target[key]
                    for key in ("enrollment", "lan_gateway", "upstream_restored")
                    if key in target
                }
            )
            boundary("MODE_PUBLISH_PLAN")
            plan, expiry = self.journal.plan(
                params["uid"], params["session_context"], params["expected_revision"], stored
            )
            return {
                "plan_id": plan,
                "target": target,
                "expected_revision": params["expected_revision"],
                "expires_at": expiry,
                "warning_codes": ["IPV4_ONLY"] if target["target"] == "GATEWAY" else [],
            }
        planned = params["target"]
        mode = planned["mode"]
        if mode == "GATEWAY":
            try:
                if "lan_gateway" in planned:
                    lan = planned["lan_gateway"]
                    runtime.enable_gateway(
                        lan["interface"], lan["upstream_ipv4"], None, boundary=boundary
                    )
                    boundary("MODE_ENABLE_SCOPED_FORWARDING")
                    runtime.enable_lan_forwarding()
                else:
                    client = planned["enrollment"]
                    runtime.enable_gateway(
                        client["interface"],
                        client["client_ipv4"],
                        client["client_mac"],
                        boundary=boundary,
                    )
            except GatewayError:
                raise APIError("NETWORK_CONFLICT") from None
            if runtime.gateway.protection(False) != "guarded":
                raise APIError("GUARD_UNVERIFIED")
        elif mode == "DIRECT":
            lan_teardown = self.check_lan_teardown(planned)
            intent = self.host_intent()
            if resuming and entry["checkpoint"] is not None:
                checkpoint = json_value(entry["checkpoint"])
                if runtime.gateway.mode() != "DIRECT" and checkpoint["original_intent"] != intent:
                    raise APIError("RECOVERY_REQUIRED")
            elif resuming:
                raise APIError("RECOVERY_REQUIRED")
            else:
                with self.journal.transaction() as db:
                    db.execute(
                        "UPDATE jobs SET checkpoint=? WHERE id=?",
                        (
                            canonical({"original_intent": intent}),
                            entry["id"],
                        ),
                    )
            boundary("DIRECT_QUIESCE")
            self.stop(require_guard=False)
            boundary("DIRECT_REMOVE_GUARD")
            try:
                if lan_teardown:
                    runtime.gateway.set_forwarding(False)
                runtime.gateway.clear(direct=True)
            except GatewayError:
                raise APIError("OWNERSHIP_CONFLICT") from None
        else:
            if runtime.gateway.mode() == "GATEWAY":
                raise APIError("HOST_MODE_CONFLICT", mode="GATEWAY")
            boundary("MODE_APPLY_TEST")
            runtime.gateway.clear()
        return {
            "effective_mode": runtime.gateway.mode(),
            "protection": observed(runtime.gateway.protection(False).upper(), timestamp()),
            "client_route_action": "RESTORE_UPSTREAM"
            if mode == "DIRECT" and not planned.get("upstream_restored")
            else "NONE",
        }

    def check_lan_teardown(self, target: Object) -> bool:
        if not isinstance(self.runtime.gateway.read()[1], LanEnrollment):
            return False
        if (self.runtime.path / "dhcpv4" / "intent.json").exists(
            follow_symlinks=False
        ) or self.runtime.control("is-active", "--quiet", DHCPV4, check=False).returncode == 0:
            raise APIError(
                "NETWORK_CONFLICT", resource_id="dhcpv4", reason_code="DHCPV4_MUST_BE_DISABLED"
            )
        if target.get("upstream_restored") is not True:
            raise APIError(
                "CONFIRMATION_REQUIRED",
                resource_id="lan_gateway",
                reason_code="RESTORE_UPSTREAM_FIRST",
            )
        return True

    def network_settings(self, entry: sqlite3.Row, params: Object, deadline: float) -> Object:
        dhcp = dhcpv4.DHCP(self.runtime)
        prepare = entry["method"] == "network.prepare"
        change = dict(params["change"] if prepare else params["target"]["change"])
        action = change["action"]
        if change["kind"] == "DHCPV4_HOST":
            return self.host_preparation(entry, params, deadline, change, prepare=prepare)
        self.boundary(entry, deadline, "DHCPV4_PREFLIGHT", launch=False)
        if not isinstance(self.runtime.gateway.read()[1], LanEnrollment):
            raise unavailable("network.dhcpv4", "MODE_RESTRICTED")
        try:
            if action != "DISABLE":
                enrollment = dhcp.enrollment()
                if dhcp.active() or dhcp.intent.exists(follow_symlinks=False):
                    raise APIError(
                        "NETWORK_CONFLICT",
                        resource_id="dhcpv4",
                        reason_code="DHCPV4_MUST_BE_DISABLED",
                    )
                if action == "CONFIGURE":
                    settings = dhcpv4.Settings(**change["settings"])
                else:
                    netplan_host.Preparation(self.runtime).require_static_for_dhcp(
                        enrollment.interface
                    )
                    if not Path(dhcpv4.DNSMASQ).is_file():
                        raise unavailable("network.dhcpv4", "DHCPV4_PACKAGE_REQUIRED")
                    saved = dhcp.saved()
                    if saved is None:
                        raise APIError(
                            "VALIDATION_FAILED",
                            resource_id="dhcpv4",
                            reason_code="DHCPV4_CONFIGURATION_REQUIRED",
                        )
                    settings = saved
                    settings.render(enrollment, dhcp.leases)
                    if prepare:
                        dhcp.require_lan_dns(settings, enrollment)
                        dhcpv4.check_conflicts(settings.interface)
                        change["settings"] = asdict(settings)
                    elif change["settings"] != asdict(settings):
                        raise APIError("REVISION_CONFLICT", current_revision=self.revision())
                settings.render(enrollment, dhcp.leases)
                self.boundary(
                    entry, deadline, "DHCPV4_APPLY" if not prepare else "DHCPV4_PLAN", launch=False
                )
                if not prepare:
                    if action == "CONFIGURE":
                        dhcp.configure(settings)
                    else:
                        dhcp.enable(settings, confirmed=change["router_dhcp_disabled"] is True)
            elif not prepare:
                dhcp.disable()
        except dhcpv4.DHCPHostPreparationRequired:
            raise APIError(
                "NETWORK_CONFLICT", resource_id="dhcpv4", reason_code="HOST_PREPARATION_PENDING"
            ) from None
        except dhcpv4.LANResolverUnavailable:
            raise unavailable("network.dhcpv4", "DHCPV4_LAN_DNS_UNAVAILABLE") from None
        except dhcpv4.DHCPServiceError as error:
            if error.rollback_reason_code:
                raise APIError(
                    "APPLY_FAILED",
                    resource_id="dhcpv4",
                    reason_code=error.reason_code,
                    rollback_reason_code=error.rollback_reason_code,
                ) from None
            raise APIError(
                "APPLY_FAILED",
                resource_id="dhcpv4",
                reason_code=error.reason_code,
            ) from None
        except dhcpv4.DHCPConflict:
            raise APIError(
                "NETWORK_CONFLICT", resource_id="dhcpv4", reason_code="DHCPV4_SERVER_CONFLICT"
            ) from None
        except (ValueError, TypeError):
            raise APIError(
                "VALIDATION_FAILED",
                resource_id="dhcpv4",
                reason_code="DHCPV4_INVALID_CONFIGURATION",
            ) from None
        except (GatewayError, OSError):
            code = "VALIDATION_FAILED" if action == "CONFIGURE" else "APPLY_FAILED"
            raise APIError(code, resource_id="dhcpv4", reason_code="DHCPV4_CHECK_HOST") from None
        if not prepare:
            return self.dhcp_status(self.revision(), timestamp())
        self.boundary(entry, deadline, "DHCPV4_PUBLISH_PLAN", launch=False)
        plan, expiry = self.journal.plan(
            params["uid"],
            params["session_context"],
            params["expected_revision"],
            {"change": change},
        )
        return {
            "plan_id": plan,
            "change": change,
            "expected_revision": params["expected_revision"],
            "expires_at": expiry,
        }

    def host_preparation(
        self, entry: sqlite3.Row, params: Object, deadline: float, change: Object, *, prepare: bool
    ) -> Object:
        def boundary() -> None:
            self.boundary(entry, deadline, "HOST_NETWORK_PREPARATION", launch=False)

        host = netplan_host.Preparation(self.runtime)
        boundary()
        action = change["action"]
        try:
            state = host.read()
            if prepare:
                if action == "PREPARE":
                    if state["state"] not in {"IDLE", "ROLLED_BACK", "FAILED"}:
                        raise GatewayError("A host preparation already exists")
                    change["plan"] = host.plan(change["values"])
                else:
                    if state["state"] not in (
                        {"AWAITING_CONFIRMATION"}
                        if action == "COMMIT"
                        else {"AWAITING_CONFIRMATION", "COMMITTED"}
                    ):
                        raise GatewayError("Host preparation is not ready for this operation")
                    change["attempt"] = state["operation"]
            elif action == "PREPARE":
                result = host.queue(change["plan"], entry["id"], boundary=boundary)
                return {"host_preparation_state": result["state"]}
            else:
                if state.get("operation") != change["attempt"]:
                    raise GatewayError("Host preparation has changed")
                result = (
                    host.confirm(entry["id"], boundary=boundary)
                    if action == "COMMIT"
                    else host.restore(entry["id"], boundary=boundary)
                )
                return {"host_preparation_state": result["state"]}
        except (GatewayError, OSError, ValueError, TypeError, KeyError):
            raise APIError(
                "VALIDATION_FAILED" if prepare else "APPLY_FAILED",
                reason_code="HOST_PREPARATION_FAILED",
            ) from None
        boundary()
        plan_id, expiry = self.journal.plan(
            params["uid"],
            params["session_context"],
            params["expected_revision"],
            {"change": change},
        )
        public = {
            key: change[key] for key in ("kind", "action", "values", "provider") if key in change
        }
        return {
            "plan_id": plan_id,
            "change": public,
            "expected_revision": params["expected_revision"],
            "expires_at": expiry,
        }

    def dhcp_status(self, revision: str, now: str) -> Object:
        dhcp = dhcpv4.DHCP(self.runtime)
        status = dhcp.status()
        settings = dhcp.saved()
        leases: Object = observed(None, now)
        truncated = False
        if status["active"]:
            try:
                items, truncated = dhcp.active_leases(dhcp.enrollment())
                leases = observed(items, now)
            except (OSError, GatewayError):
                pass
        return {
            **status,
            "revision": revision,
            "package_available": Path(dhcpv4.DNSMASQ).is_file(),
            "configuration": asdict(settings) if settings else None,
            "leases": leases,
            "leases_truncated": truncated,
            "host_preparation": netplan_host.Preparation(self.runtime).status(
                lan.interface
                if isinstance(lan := self.runtime.gateway.read()[1], LanEnrollment)
                else None
            ),
        }

    def change_candidate(self, entry: sqlite3.Row, params: Object, deadline: float) -> Object:
        method = entry["method"]
        is_selection = method.startswith("connection.")
        changed = not method.endswith(".validate")
        if method == "connection.set":
            self.require_stopped()
        if method == "connection.switch":
            previous_selection = self.snapshot()["selection"]
            if previous_selection["mode"] == "GATEWAY_AUTO" and not params.get("confirm_auto_exit"):
                raise APIError("CONFIRMATION_REQUIRED")
            self.boundary(entry, deadline, "VALIDATE", launch=False)
        attribute = "selection" if is_selection else "change"
        mode, enrollment = self.runtime.gateway.read()
        request = {
            "command": "management-selection" if is_selection else "management-rules",
            attribute: params[attribute],
            "build": True,
            "paused": self.runtime.vpn_paused(),
            "persist": changed,
            "transparent": mode == "GATEWAY",
            "lan_dns": enrollment.address
            if isinstance(enrollment, LanEnrollment) and enrollment.dns_guard
            else None,
        }
        try:
            candidate = obj(self.worker(request))
            config = canonical(candidate["config"]) if "config" in candidate else None
            if config is not None:
                self.runtime.validate(config)
            elif method == "connection.validate":
                raise APIError("VALIDATION_FAILED")
        except (GatewayError, APIError, OSError):
            if changed:
                self.worker({"command": "discard"})
            raise APIError("VALIDATION_FAILED") from None
        if not changed:
            return {
                "valid": True,
                "revision": params["expected_revision"],
                "checked_at": timestamp(),
            }
        result = (
            {"selection": selection_view(candidate)}
            if is_selection
            else {"rule_ids": candidate["rule_ids"]}
        )
        previous = self.journal.snapshot()["generation"]
        backup = self.runtime.verified_bytes()
        identity = self.commit_id(staged=True)
        if identity is None:
            raise APIError("RECOVERY_REQUIRED")

        def boundary(phase: str) -> None:
            self.boundary(entry, deadline, phase, launch=bool(previous))

        try:
            if previous:
                if config is None:
                    raise APIError("VALIDATION_FAILED")
                self.activate(config, boundary, staged=True)
            boundary("COMMIT_CANDIDATE")
            committed = generation(config) if previous else None
            with self.journal.transaction() as db:
                if previous:
                    self.journal.check_launch(db, job=entry["id"])
                db.execute(
                    "UPDATE jobs SET checkpoint=? WHERE id=?",
                    (
                        canonical(
                            {
                                "commit_id": identity,
                                "generation": committed,
                                "result": result,
                            }
                        ),
                        entry["id"],
                    ),
                )
            self.worker({"command": "commit", "commit_id": identity})
            with self.journal.transaction() as db:
                if self.journal.meta(db)["fence"] != entry["fence"] and previous:
                    raise APIError("SUPERSEDED")
                db.execute("UPDATE meta SET generation=? WHERE id=1", (committed,))
            return result
        except (GatewayError, APIError, OSError) as exc:
            checkpoint = self.commit_id() == identity
            self.worker({"command": "discard"})
            if previous:
                restored = (
                    not checkpoint
                    and backup is not None
                    and generation(backup) == previous
                    and self.restore(backup, boundary)
                )
                if not restored and not self.cleanup(
                    preserve_pause=method == "connection.switch" and request["paused"]
                ):
                    raise APIError("RECOVERY_REQUIRED") from None
                if not checkpoint:
                    error = exc if isinstance(exc, APIError) else APIError("APPLY_FAILED")
                    self.finish_error(entry, error, restored=restored)
                    raise CompletedError from None
            if checkpoint:
                return result
            raise

    def probe_servers(self, entry: sqlite3.Row, params: Object, deadline: float) -> Object:
        method = params["method"]
        self.boundary(entry, deadline, "PROBE_ADMISSION", launch=False)
        try:
            if method.startswith("HTTPS_"):
                self.runtime.verify_identities()
            plans = self.worker(
                {
                    "command": "management-probes",
                    **{
                        field: params[field]
                        for field in ("subscription_id", "endpoint_ids", "method")
                    },
                }
            )
        except (GatewayError, OSError):
            plans = [
                {"endpoint_id": identifier, "reason_code": "PROBE_ADMISSION_UNAVAILABLE"}
                for identifier in params["endpoint_ids"]
            ]
        self.boundary(entry, deadline, "PROBE_MEASUREMENT", launch=False)
        results: list[Object] = []
        concurrency = 2

        def measure(plan: Object) -> Object:
            return {**measure_endpoint(plan, method), "observed_at": timestamp()}

        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            for index in range(0, len(plans), concurrency):
                results.extend(executor.map(measure, plans[index : index + concurrency]))
                self.boundary(entry, deadline, "PROBE_MEASUREMENT", launch=False)
        with self.probe_lock:
            for row in results:
                identifier = row["endpoint_id"]
                self.probes[identifier] = row
                self.probes.move_to_end(identifier)
                if len(self.probes) > 256:
                    self.probes.popitem(last=False)
        return {"results": results}

    def resources(self, entry: sqlite3.Row, params: Object, deadline: float) -> Object:
        name, action = str(entry["method"]).split(".")
        if params.get("sealed"):
            sealed = json_value(self.journal.secret_input.read_bytes())
            if sealed["job"] != entry["id"]:
                raise APIError("RECOVERY_REQUIRED")
            params.update(sealed["data"])
        if name == "servers":
            return obj(
                self.mutate(
                    {
                        "command": "server",
                        "action": "edit",
                        "id": params["endpoint_id"],
                        "exact": True,
                        **{
                            key: params[key]
                            for key in ("name", "enabled", "labels", "category")
                            if key in params
                        },
                        "auto": params.get("auto_eligible"),
                    },
                    entry=entry,
                    deadline=deadline,
                    project=lambda reply: {"endpoint_id": reply["id"]},
                )
            )
        actions = {
            "create": "add",
            "update": "edit",
            "delete": "remove",
            "refresh": "refresh",
        }
        request: Object = {"command": "subscription", "exact": True, "action": actions[action]}
        if action != "create":
            request["id"] = params["subscription_id"]
            if not any(row["id"] == request["id"] for row in self.snapshot()["subscriptions"]):
                raise APIError("NOT_FOUND")
        for key in (
            "name",
            "url",
            "provider",
            "user_agent",
            "device_model",
            "enabled",
            "userinfo_expiry",
            "provider_interval_hours",
        ):
            if key in params:
                request[key] = params[key]
        if "name" in params and params["name"] is None:
            request["use_provider_name"] = True
        if "cache_hours" in params:
            request["cache"] = params["cache_hours"] * 3600
        if "interval_seconds" in params:
            request["interval"] = params["interval_seconds"]
        if "credential" in params:
            if params["credential"]["action"] == "CLEAR":
                request["clear_token"] = True
            else:
                request["token"] = params["credential"]["token"]

        def summarize(reply: Object) -> Object:
            result: Object = {"subscription_id": reply["id"]}
            if action == "delete":
                result["removed"] = True
            if action == "refresh":
                staged = obj(self.worker({"command": "management-snapshot", "staged": True}))
                row = next(item for item in staged["subscriptions"] if item["id"] == reply["id"])
                view = subscription_view(row, timestamp())
                result.update(
                    state=view["state"],
                    eligible=view["eligible"],
                    profile_count=reply["profiles"],
                    next_refresh_at=view["next_refresh_at"],
                )
            return result

        return obj(self.mutate(request, entry=entry, deadline=deadline, project=summarize))

    def mutate(
        self,
        request: Object,
        *,
        entry: sqlite3.Row | None = None,
        deadline: float = float("inf"),
        project: Callable[[Object], Object] | None = None,
    ) -> Any:
        def boundary(phase: str) -> None:
            if entry is not None:
                self.boundary(entry, deadline, phase, launch=False)

        boundary("RESOURCE_PREPARE")
        staged = obj(self.worker({**request, "prepare": True}))
        result = staged["result"]
        if not staged["prepared"]:
            boundary("RESOURCE_FINISH")
            return result
        identity = None
        try:
            boundary("RESOURCE_APPROVE")
            previous = self.journal.snapshot()["generation"]
            if previous:
                try:
                    candidate = self.approved(staged=True)
                except LinkUnavailable as error:
                    if request["command"] != "tick":
                        raise
                    self.defer(self.incident(), str(error), network=True)
                    self.worker({"command": "discard"})
                    return {"refreshed": None}
                except GatewayError:
                    candidate = None
                if candidate is None or candidate != self.runtime.verified_bytes():
                    boundary("RESOURCE_QUIESCE")
                    if request["command"] == "tick" and candidate is not None:
                        identity = self.prepare_subscription_reload(candidate)
                    else:
                        self.stop()
                        if request["command"] == "tick":
                            self.incident().fault("APPROVAL_FAILED", "NEEDS_OPERATOR")
            if entry is not None and project is not None:
                result = project(result)
                identity = self.commit_id(staged=True)
                if identity is None:
                    raise APIError("RECOVERY_REQUIRED")
                boundary("RESOURCE_RECORD_COMMIT")
                with self.journal.transaction() as db:
                    db.execute(
                        "UPDATE jobs SET checkpoint=? WHERE id=?",
                        (
                            canonical(
                                {
                                    "commit_id": identity,
                                    "result": result,
                                    "generation": self.journal.meta(db)["generation"],
                                }
                            ),
                            entry["id"],
                        ),
                    )
            boundary("RESOURCE_COMMIT")
            self.worker({"command": "commit", **({"commit_id": identity} if identity else {})})
        except (APIError, GatewayError, OSError):
            self.worker({"command": "discard"})
            if identity is not None and self.commit_id() == identity:
                return result
            raise
        return result

    def prepare_subscription_reload(self, candidate: bytes) -> str:
        identity = self.commit_id(staged=True)
        if identity is None:
            raise APIError("RECOVERY_REQUIRED")
        # Record the exact pending worker snapshot before closing admission.
        with self.journal.transaction() as db:
            fence = self.journal.check_launch(db)
            db.execute(
                "INSERT INTO subscription_reload(id,commit_id,generation,fence) VALUES (1, ?, ?, ?)",
                (identity, generation(candidate), fence),
            )
        self.runtime.management_stop()
        if not self.runtime.verified_stopped():
            raise APIError("RECOVERY_REQUIRED")
        return identity

    def replace_dns(self, entry: sqlite3.Row, params: Object, deadline: float) -> Object:
        records = params["records"]
        if records.keys() & local_dns.load(local_dns.PANEL).keys():
            raise APIError("NETWORK_CONFLICT")
        previous = local_dns.load(local_dns.USER)
        intent = self.journal.snapshot()["generation"]
        backup = self.runtime.verified_bytes() if intent else None

        def boundary(phase: str) -> None:
            self.boundary(entry, deadline, phase, launch=bool(intent))

        boundary("DNS_PUBLISH")
        local_dns.store(local_dns.USER, records)
        try:
            if intent:
                candidate = self.approved()
                if candidate is None:
                    raise APIError("VALIDATION_FAILED")
                if candidate != self.runtime.current_bytes() or not self.ready():
                    self.activate(candidate, boundary)
                boundary("DNS_VERIFY")
                with self.journal.transaction() as db:
                    self.journal.check_launch(db, job=entry["id"])
                    db.execute("UPDATE meta SET generation=? WHERE id=1", (generation(candidate),))
        except (APIError, GatewayError, OSError) as exc:
            local_dns.store(local_dns.USER, previous)
            restored = bool(
                backup and generation(backup) == intent and self.restore(backup, boundary)
            )
            if intent and not restored and not self.cleanup():
                raise APIError("RECOVERY_REQUIRED") from None
            self.finish_error(
                entry,
                exc if isinstance(exc, APIError) else APIError("APPLY_FAILED"),
                restored=restored,
            )
            raise CompletedError from None
        return {"record_count": len(records)}

    def service_observation(self, unit: str, now: str) -> Object:
        try:
            if self.runtime.managed_unit(unit):
                state = self.runtime.observe_unit(unit, "-p", "ActiveState", "--value").strip()
                if state in {b"active", b"inactive", b"failed", b"activating", b"deactivating"}:
                    return observed(state.decode("ascii").upper(), now)
        except (OSError, GatewayError):
            pass
        return observed(None, now)

    def capture_metrics(self) -> None:
        interface = None
        with suppress(OSError, GatewayError):
            _, enrolled = self.runtime.gateway.read()
            interface = enrolled.interface if enrolled else self.measurements.default_interface()
        self.measurements.sample(interface)

    def monitoring(self) -> Object:
        metrics, interface, history = self.measurements.snapshot()
        now = timestamp()
        sampled_at = history["points"][-1]["observed_at"] if history["points"] else now

        def metric(value: object) -> Object:
            result = observed(value, sampled_at)
            if value is not None and history["stale"]:
                result["state"] = "STALE"
            return result

        network = None
        if metrics is not None and interface and metrics["traffic"] is not None:
            up = None
            with suppress(OSError, ValueError):
                flags = self.measurements.network / interface / "flags"
                up = bool(int(flags.read_text(encoding="ascii"), 16) & 1)
            network = [{"name": interface, "up": up, "traffic": metrics["traffic"]}]

        with self.monitor_lock:
            tick = time.monotonic()
            if self.monitor_cache is None or tick - self.monitor_cache[0] >= 15:
                recovery = self.runtime.controller_health()
                services = {
                    "agent": "READY",
                    "refresh": "UNKNOWN"
                    if recovery["controller"] == "RUNNING"
                    else recovery["controller"],
                    "xray": self.service_observation(self.runtime.xray_unit(), now),
                    "dhcpv4": self.service_observation(DHCPV4, now),
                }
                self.monitor_cache = tick, services
            services = self.monitor_cache[1]
        return {
            "observed_at": sampled_at,
            **{
                name: metric(metrics[name] if metrics is not None else None)
                for name in ("cpu_pct", "memory", "disk", "uptime_seconds")
            },
            "temperature_c": observed(None, now, missing="UNSUPPORTED"),
            "interfaces": metric(network),
            "services": services,
            "endpoints": observed(None, now, missing="UNSUPPORTED"),
            "history": history,
        }

    def read(self, method: str, params: Object) -> object:
        if method == "runtime.maintenance.get":
            return self.maintenance()
        if method == "monitoring.get":
            return self.monitoring()
        if method == "updates.get":
            from scripts.kvazar_install.artifacts import InstallError
            from scripts.kvazar_install.native import Paths, update_observation

            try:
                return update_observation(Paths())
            except (InstallError, OSError, TypeError, ValueError, KeyError):
                raise unavailable(method, "HOST_SETUP_REQUIRED") from None
        if method == "artifacts.list":
            return self.artifacts(params)
        if method == "operations.get":
            return self.journal.operation(params["operation_id"])
        if method == "capabilities.list":
            return capabilities(
                registered=self.runtime.registered(),
                lan=isinstance(self.runtime.gateway.read()[1], LanEnrollment),
                host_prep=netplan_host.Preparation(self.runtime).supported(),
            )
        snapshot = self.snapshot()
        revision = self.revision(snapshot)
        now = timestamp()
        if method == "status.get":
            return self.status(snapshot, revision)
        if method == "dhcpv4.get":
            return self.dhcp_status(revision, now)
        if method == "dns.records":
            return {
                "revision": revision,
                "records": local_dns.load(local_dns.USER),
                "managed": local_dns.load(local_dns.PANEL),
            }
        if method == "diagnostics.get":
            if params.get("view", "health") != "health":
                raise unavailable(method, "LATER_STAGE")
            status = self.status(snapshot, revision)
            return {
                key: status[key]
                for key in ("observed_at", "revision", "runtime", "protection", "warning_codes")
            } | {"services": status["health"]}
        if method == "connection.get":
            return {"revision": revision, "selection": selection_view(snapshot["selection"])}
        if method == "network.get":
            _, enrollment = self.runtime.gateway.read()
            client = (
                None
                if enrollment is None or isinstance(enrollment, LanEnrollment)
                else {
                    "interface": enrollment.interface,
                    "client_ipv4": enrollment.client,
                    "client_mac": enrollment.mac,
                }
            )
            address_rows, upstream = interfaces()
            host_path = netplan_host.Preparation(self.runtime).host_path(
                enrollment if isinstance(enrollment, LanEnrollment) else None
            )
            return {
                "revision": revision,
                "enrollment": client,
                "interfaces": observed(address_rows, now),
                "upstream": observed(upstream, now),
                "host_path": observed(host_path, now),
                "dns_resolvers": observed(host_path["dns"] if host_path else None, now),
                "warning_codes": ["IPV4_ONLY"] if enrollment else [],
                **(
                    {
                        "lan_gateway": {
                            "interface": enrollment.interface,
                            "subnet": enrollment.lan,
                            "upstream_ipv4": enrollment.upstream,
                            "gateway_ipv4": enrollment.address,
                            "forwarding": self.lan_forwarding(enrollment, now),
                            "dns_listener": self.lan_dns_listener(enrollment, now),
                            "dhcpv4_configured": dhcpv4.DHCP(self.runtime).intent.exists(
                                follow_symlinks=False
                            ),
                        }
                    }
                    if isinstance(enrollment, LanEnrollment)
                    else {}
                ),
            }
        if method == "routing.export":
            return {
                "format_version": 1,
                "rules": [
                    {key: value for key, value in rule_view(row).items() if key != "rule_id"}
                    for row in snapshot["rules"]
                ],
            }
        rows = self.list_items(method, params, snapshot, now)
        return self.page(method, params, revision, rows)

    def lan_forwarding(self, enrollment: LanEnrollment, now: str) -> Object:
        try:
            inventory = nft_inventory()
            if verified_table(inventory, enrollment) is not None:
                self.runtime.gateway.verify_environment(enrollment, inventory)
                return observed("ENABLED" if forwarding(enrollment.interface) else "DISABLED", now)
        except (OSError, GatewayError):
            pass
        return observed("UNVERIFIED", now)

    def lan_dns_listener(self, enrollment: LanEnrollment, now: str) -> Object:
        if not enrollment.dns_guard:
            return observed(None, now, missing="UNSUPPORTED")
        try:
            config = self.runtime.current_bytes()
            if config is not None and generation(config) == self.journal.snapshot()["generation"]:
                if configured_lan_dns(config) is None:
                    return observed(None, now, missing="UNSUPPORTED")
                if self.runtime.lan_dns_ready(enrollment, config):
                    return observed({"address": enrollment.address, "port": 53}, now)
        except (OSError, GatewayError):
            pass
        return observed(None, now)

    def list_items(self, method: str, params: Object, snapshot: Object, now: str) -> list[Object]:
        if method == "subscriptions.list":
            return [
                subscription_view(row, now)
                for row in sorted(snapshot["subscriptions"], key=lambda row: row["id"])
            ]
        if method == "profiles.list":
            return [
                {
                    "profile_id": row["id"],
                    "subscription_id": row["source"],
                    "name": row["name"],
                    "transports": row["transports"],
                    "endpoint_ids": row["endpoints"],
                    "eligible": True,
                    "reason_code": None,
                }
                for row in sorted(snapshot["profiles"], key=lambda row: row["id"])
                if params.get("subscription_id", row["source"]) == row["source"]
            ]
        if method == "servers.list":
            result = []
            with self.probe_lock:
                latest = self.probes.copy()
            sources = {row["id"]: row["source"] for row in snapshot["profiles"]}
            for row in sorted(snapshot["servers"], key=lambda row: row["id"]):
                profiles = [item["id"] for item in row["profiles"]]
                source = next(
                    (sources[key] for key in profiles if key in sources), row.get("source")
                )
                if params.get("subscription_id", source) != source:
                    continue
                if "profile_id" in params and params["profile_id"] not in profiles:
                    continue
                probe = latest.get(row["id"]) if row["present"] else None
                result.append(
                    {
                        "endpoint_id": row["id"],
                        "subscription_id": source,
                        "profile_ids": profiles,
                        "name": row["name"],
                        "labels": row.get("labels", []),
                        "category": row.get("category"),
                        "transport": row["transport"],
                        "country_code": row.get("country_code"),
                        "present": row["present"],
                        "reason_code": "AMBIGUOUS" if row.get("ambiguous") else None,
                        "enabled": row.get("enabled", True),
                        "auto_eligible": row.get("auto", True),
                        "reachability": observed(None, now),
                        "latency_ms": observed(
                            probe["latency_ms"] if probe else None,
                            probe["observed_at"] if probe else now,
                        ),
                        "latest_probe": probe,
                    }
                )
            return result
        if method == "connection.pool":
            if snapshot["selection"]["mode"] != "GATEWAY_AUTO":
                raise unavailable(method, "MODE_RESTRICTED")
            pool = self.worker({"command": "connection", "action": "pool"})
            return [
                {
                    "endpoint_id": row["id"],
                    "selected": row["selected"],
                    "eligible": row["eligible"],
                    "reason_code": None,
                    "reachability": observed(None, now),
                    "latency_ms": observed(None, now),
                }
                for row in sorted(pool.get("members", []), key=lambda row: row["id"])
            ]
        if method == "routing.list":
            return [rule_view(row) for row in snapshot["rules"]]
        if method == "routing.view":
            return self.routing_view(params)
        if method == "devices.list":
            _, enrollment = self.runtime.gateway.read()
            if not enrollment:
                return []
            active = self.runtime.gateway.protection(self.ready()) == "intercepting"
            if isinstance(enrollment, LanEnrollment):
                return self.lan_devices(enrollment, now, active)
            return [
                {
                    "device_id": digest([enrollment.interface, enrollment.client, enrollment.mac])[
                        :24
                    ],
                    "name": "Enrolled client",
                    "group_id": None,
                    "ipv4": enrollment.client,
                    "mac": enrollment.mac,
                    "enrolled": True,
                    "last_seen_at": None,
                    "requested_policy": "ROUTING_RULES",
                    "effective_policy": observed("ROUTING_RULES" if active else None, now),
                    "traffic": observed(None, now),
                }
            ]
        raise unavailable(method)

    def lan_devices(self, enrollment: LanEnrollment, now: str, active: bool) -> list[Object]:
        direct: set[bytes] = set()
        try:
            inventory = nft_inventory()
            if verified_table(inventory, enrollment) is not None and forwarding(
                enrollment.interface
            ):
                self.runtime.gateway.verify_environment(enrollment, inventory)
                direct = {canonical(item) for item in set_elements(inventory, "direct")}
        except (OSError, GatewayError):
            pass
        hostnames: dict[str, str | None] = {}
        leased_addresses: dict[str, set[str]] = {}
        with suppress(OSError, GatewayError, UnicodeError):
            for lease in dhcpv4.DHCP(self.runtime).device_leases(enrollment):
                mac = lease["mac"]
                leased_addresses.setdefault(mac, set()).add(lease["ipv4"])
                if hostname := lease.get("hostname"):
                    hostnames[mac] = None if mac in hostnames else hostname
        devices = []
        for item in self.runtime.gateway.devices(enrollment):
            confirmed_age = item.get("confirmed_age_seconds")
            direct_ipv4 = enrollment.direct.get(item["mac"])
            addresses = item["observed_ipv4"]
            binding_seen = direct_ipv4 is not None and direct_ipv4 in addresses
            policy = "DIRECT" if direct_ipv4 is not None else "ROUTING_RULES"
            effective = (
                "DIRECT"
                if binding_seen and canonical({"concat": [item["mac"], direct_ipv4]}) in direct
                else "ROUTING_RULES"
                if active and addresses
                else None
            )
            reason = None
            if policy == "DIRECT" and effective != "DIRECT":
                reason = (
                    "DEVICE_BINDING_UNVERIFIED" if not binding_seen else "DIRECT_PATH_UNVERIFIED"
                )
            hostname = hostnames.get(item["mac"].lower())
            devices.append(
                {
                    **{key: value for key, value in item.items() if key != "confirmed_age_seconds"},
                    **({"hostname": hostname} if hostname else {}),
                    "name": "LAN device",
                    "group_id": None,
                    "enrolled": True,
                    "last_seen_at": timestamp(time.time() - confirmed_age)
                    if confirmed_age is not None
                    else None,
                    "requested_policy": policy,
                    "direct_ipv4": direct_ipv4,
                    "dhcp_ipv4": sorted(leased_addresses.get(item["mac"], set())),
                    "effective_policy": observed(effective, now),
                    "effective_policy_reason_code": reason,
                    "traffic": observed(None, now),
                }
            )
        return devices

    def routing_view(self, params: Object) -> list[Object]:
        view = params.get("view")
        if view == "source" and "profile_id" in params:
            try:
                rows: list[Object] = self.worker(
                    {"command": "management-source-rules", "profile_id": params["profile_id"]}
                )
                return rows
            except GatewayError:
                raise APIError("NOT_FOUND") from None
        elif view == "effective" and "profile_id" not in params:
            if self.journal.snapshot()["generation"] is None:
                return []
            try:
                with locked():
                    return self.effective_routing()
            except NativeLockBusy:
                raise APIError("NATIVE_BUSY") from None
        else:
            raise APIError("INVALID_REQUEST", field="view", reason="UNSUPPORTED")

    def effective_routing(self) -> list[Object]:
        config = self.runtime.verified_bytes()
        committed = self.journal.snapshot()["generation"]
        if (
            config is None
            or generation(config) != committed
            or self.runtime.current_bytes() != config
            or not self.ready()
            or (
                self.runtime.gateway.mode() == "GATEWAY"
                and self.runtime.gateway.protection(True) != "intercepting"
            )
        ):
            return []
        try:
            with self.routing_provenance.open("rb") as stream:
                # The private sidecar describes only rule origins and local rule IDs.
                data = stream.read(CONFIG_LIMIT + 1)
            if len(data) > CONFIG_LIMIT:
                return []
            metadata = obj(json_value(data))
        except (OSError, ValueError, UnicodeError, GatewayError):
            return []
        if metadata.get("generation") != committed or not isinstance(
            origins := metadata.get("origins"), list
        ):
            return []
        active = json_value(config)
        return routing_summary(
            active.get("routing", {}).get("rules", []),
            {row["tag"]: row["protocol"] for row in active.get("outbounds", [])},
            provenance=origins,
            generation_id=committed,
        )

    def artifacts(self, params: Object) -> Object:
        from scripts.kvazar_install import host
        from scripts.kvazar_install.artifacts import InstallError, load_manifest
        from scripts.kvazar_install.native import Paths, geo_observation, read_core

        paths = Paths()
        try:
            arch = host.inspect_platform()
            app, _ = paths.app.selected()
            if app is None:
                raise InstallError("No selected app")
            manifest = load_manifest(app / "artifacts.toml")
            current, previous = paths.core.selected()
            if current is None:
                raise InstallError("No selected artifact bundle")

            def bundle(directory: Path) -> Object:
                installed = read_core(directory, arch)
                return {
                    "bundle_id": directory.name,
                    "xray": installed.artifacts["xray"].version,
                    "geoip": installed.artifacts["geoip"].version,
                    "geosite": installed.artifacts["geosite"].version,
                }

            targets = {
                "XRAY": manifest.xray[arch],
                "GEOIP": manifest.geo["geoip"],
                "GEOSITE": manifest.geo["geosite"],
            }
            return {
                "current": bundle(current),
                "previous": bundle(previous) if previous is not None else None,
                "geo_update": geo_observation(self.runtime.path),
                "targets": self.page(
                    "artifacts.list",
                    params,
                    digest(
                        [
                            current.name,
                            previous.name if previous else None,
                            [
                                (name, asset.version, asset.sha256)
                                for name, asset in targets.items()
                            ],
                        ]
                    ),
                    [
                        {
                            "target_id": name.lower(),
                            "artifact": name,
                            "version": artifact.version,
                            "eligible": True,
                            "reason_code": None,
                        }
                        for name, artifact in targets.items()
                    ],
                ),
            }
        except (InstallError, TypeError, OSError, ValueError, KeyError):
            raise unavailable("artifacts.list", "HOST_SETUP_REQUIRED") from None

    def page(self, method: str, params: Object, revision: str, rows: list[Object]) -> Object:
        limit = params.get("limit", 50)
        key = self.journal.snapshot()["digest_key"]
        filters = {name: value for name, value in params.items() if name not in {"limit", "cursor"}}

        binding = rows[0].get("generation_id") if rows and method == "routing.view" else None

        def cursor(offset: int) -> str:
            context = [method, filters, revision, offset]
            if params.get("view") == "effective" and method == "routing.view":
                context.append(binding)
            signature = hmac.digest(key, canonical(context), "sha256").hex()
            return f"{offset}.{signature}"

        offset = 0
        if "cursor" in params:
            head = params["cursor"].partition(".")[0]
            if (
                len(head) > 10
                or not head.isascii()
                or not head.isdigit()
                or cursor(int(head)) != params["cursor"]
            ):
                raise APIError("REVISION_CONFLICT", current_revision=revision)
            offset = int(head)
        end = offset + limit
        return {
            "items": rows[offset:end],
            "next_cursor": cursor(end) if end < len(rows) else None,
            "revision": revision,
        }


class CompletedError(Exception):
    """The terminal native receipt was already written."""


def capabilities(*, registered: bool, lan: bool = False, host_prep: bool = False) -> list[Object]:
    available = [
        "status.get",
        "monitoring.get",
        "updates.get",
        "artifacts.list",
        "diagnostics.get",
        "subscriptions.list",
        "subscriptions.create",
        "subscriptions.update",
        "subscriptions.delete",
        "subscriptions.refresh",
        "profiles.list",
        "servers.list",
        "servers.update",
        "servers.probe",
        "connection.get",
        "connection.pool",
        "connection.set",
        "connection.switch",
        "connection.validate",
        *RUNTIME_METHODS,
        "runtime.maintenance.get",
        "runtime.maintenance.set",
        "routing.list",
        "routing.view",
        "routing.update",
        "routing.validate",
        "routing.export",
        "devices.list",
        "network.get",
        "mode.prepare",
        "mode.set",
        "dhcpv4.get",
        "dns.records",
        "dns.replace",
    ]
    if not registered:
        available = [
            identifier
            for identifier in available
            if identifier not in {*RUNTIME_METHODS, "connection.switch", "servers.probe"}
        ]
    if not lan:
        available = [identifier for identifier in available if identifier not in PAUSE_METHODS]
    if registered:
        available.append("network.lan_gateway")
    if lan and registered:
        available += [
            "devices.set_policy",
            "devices.discovery",
            "devices.policy.direct",
            "devices.policy.routing_rules",
            "network.dhcpv4",
        ]
    if registered and (lan or host_prep):
        available += ["network.prepare", "network.apply"]
    return [
        {
            "id": identifier,
            "availability": "AVAILABLE",
            "modes": ["GATEWAY"]
            if identifier in PAUSE_METHODS
            else ["TEST", "GATEWAY"]
            if identifier in {"runtime.start", "runtime.restart"}
            else ["GATEWAY"]
            if identifier.startswith("devices.policy.")
            or identifier in {"devices.set_policy", "devices.discovery"}
            else ["TEST", "GATEWAY", "DIRECT"],
            "reason_code": None,
        }
        for identifier in available
    ] + [
        {"id": identifier, "availability": "UNAVAILABLE", "modes": [], "reason_code": reason}
        for identifiers, reason in (
            (
                [
                    *RUNTIME_METHODS,
                    "network.lan_gateway",
                    "network.dhcpv4",
                    "network.prepare",
                    "network.apply",
                ]
                if not registered
                else [],
                "HOST_SETUP_REQUIRED",
            ),
            (
                [
                    name
                    for name in (
                        "network.dhcpv4",
                        "network.prepare",
                        "network.apply",
                        *sorted(PAUSE_METHODS),
                    )
                    if name not in available
                ]
                if registered and not lan
                else [],
                "MODE_RESTRICTED",
            ),
            (
                sorted(
                    (
                        GATED
                        | {
                            "connection.auto.advanced",
                            "devices.discovery",
                            "devices.traffic",
                            "devices.set_policy",
                            "devices.policy.vpn_only",
                        }
                    )
                    - set(available)
                ),
                "NATIVE_GAP",
            ),
            (
                ["monitoring", "logs", "updates", "settings", "analytics", "automation"],
                "LATER_STAGE",
            ),
        )
        for identifier in identifiers
    ]
