import time
import uuid
from collections.abc import Callable

from .management import Controller
from .management_journal import APIError, Journal
from .model import GatewayError, Object, obj
from .runtime import Runtime


def uuid7() -> str:
    milliseconds = time.time_ns() // 1_000_000
    random_bits = uuid.uuid4().int
    return str(
        uuid.UUID(
            int=(
                (milliseconds << 80)
                | (7 << 76)
                | (random_bits & (0xFFF << 64))
                | (2 << 62)
                | (random_bits & ((1 << 62) - 1))
            )
        )
    )


def dispatch_managed(
    runtime: Runtime,
    request: Object,
    legacy: Callable[[Runtime, Object], object],
) -> object:
    command = request["command"]
    if command in {"status", "diagnostics", "validate"}:
        result = legacy(runtime, request)
        if (
            command in {"status", "diagnostics"}
            and (runtime.path / "management/operations.sqlite3").is_file()
        ):
            state = Journal(runtime.path / "management", initialize=False).snapshot()
            if state["initialized"]:
                obj(result)["running_requested"] = state["generation"] is not None
        return result
    if command == "register":
        return legacy(runtime, request)
    if command in {"start", "restart"}:
        runtime.require_units_for_mutation()
    controller = Controller(runtime)
    try:
        if command in {"start", "restart", "stop"}:
            params: Object = {"idempotency_key": request.get("management_key", uuid7())}
            if command != "stop":
                controller.recover()
                runtime.recover_artifact()
                params["expected_revision"] = controller.revision()
            job = obj(controller.submit(0, f"runtime.{command}", params))["operation_id"]
            controller.recover()
            while (entry := controller.journal.work()) is not None:
                controller.execute(entry)
                if entry["id"] == job:
                    break
            receipt = controller.journal.operation(job)
            if receipt["state"] != "SUCCEEDED":
                raise GatewayError(receipt.get("error", {}).get("code", "Native operation failed"))
            if command == "stop":
                return {"running_requested": False}
            return {"runtime": "ready"}
        if command == "gateway" and request.get("action") == "direct":
            context = uuid.uuid4().hex
            revision = controller.revision()
            plan, _ = controller.journal.plan(0, context, revision, {"mode": "DIRECT"})
            job = obj(
                controller.submit(
                    0,
                    "mode.set",
                    {
                        "idempotency_key": uuid7(),
                        "expected_revision": revision,
                        "plan_id": plan,
                        "confirm": "DIRECT",
                        "session_context": context,
                    },
                )
            )["operation_id"]
            controller.recover()
            while (entry := controller.journal.work()) is not None:
                controller.execute(entry)
                if entry["id"] == job:
                    break
            receipt = controller.journal.operation(job)
            if receipt["state"] != "SUCCEEDED":
                raise GatewayError(receipt.get("error", {}).get("code", "Native operation failed"))
            return {"operating_mode": runtime.gateway.mode()}
        controller.recover()
        while (entry := controller.journal.work()) is not None:
            controller.execute(entry)
        if command == "tick":
            runtime.require_units_for_mutation()
            runtime.recover_artifact()
            controller.reconcile()
            result = obj(controller.mutate(request))
            result["runtime"] = controller.reconcile(scheduled=True)
            return result
        if command == "unregister":
            controller.stop()
        if command == "gateway" and request.get("action") == "enable":
            controller.require_stopped()
        if command in {"connection", "subscription", "routing", "server"} and request.get(
            "action"
        ) not in {"show", "list", "pool"}:
            return controller.mutate(request)
        return legacy(runtime, request)
    except APIError as error:
        raise GatewayError(error.error["code"]) from None


def admit_stop(runtime: Runtime, request: Object) -> str:
    key = request["management_key"] = uuid7()
    try:
        reply = obj(Controller(runtime).submit(0, "runtime.stop", {"idempotency_key": key}))
        return str(reply["operation_id"])
    except APIError as error:
        raise GatewayError(error.error["code"]) from None
