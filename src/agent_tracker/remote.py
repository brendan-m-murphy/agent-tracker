"""Remote tracker operation envelopes and SSH transport."""

from __future__ import annotations

import asyncio
import json
import shlex
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from agent_tracker.db import state_to_dict
from agent_tracker.service import Coordinator

REMOTE_OPERATION_SCHEMA_VERSION = 1

READ_OPERATIONS = {
    "status",
    "overview",
    "task",
    "ready_tasks",
    "render_prompt",
    "completion_integrity",
    "list_proposals",
    "list_interventions",
}

MUTATION_OPERATIONS = {
    "claim",
    "heartbeat",
    "complete",
    "fail",
    "release",
    "submit_review",
    "await_integration",
    "resolve_review",
    "resolve_integration",
    "record_evidence",
    "record_event",
    "record_intake",
    "propose_task",
    "update_proposal",
    "withdraw_proposal",
    "promote_proposal",
    "record_intervention",
    "resolve_intervention",
    "export",
}


@dataclass(frozen=True)
class RemoteSshTarget:
    """Resolved SSH target for a remote tracker leader call."""

    host: str
    remote_path: str
    remote_config: str
    username: str = ""
    port: int = 0
    known_hosts: str = ""
    client_keys: tuple[str, ...] = ()
    agent_tracker_command: str = "agent-tracker"
    timeout_seconds: int = 30


def build_remote_operation_request(
    *,
    project_id: str,
    operation: str,
    actor_id: str,
    payload: dict[str, Any] | None = None,
    request_id: str = "",
    idempotency_key: str = "",
    actor_role: str = "",
    actor_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a versioned remote operation request envelope."""
    actor: dict[str, Any] = {"id": actor_id}
    if actor_role:
        actor["role"] = actor_role
    if actor_metadata:
        actor["metadata"] = dict(actor_metadata)
    return {
        "schema_version": REMOTE_OPERATION_SCHEMA_VERSION,
        "request_id": request_id or f"req-{uuid.uuid4().hex}",
        "idempotency_key": idempotency_key,
        "project_id": project_id,
        "operation": operation,
        "actor": actor,
        "payload": payload or {},
    }


def dispatch_remote_operation(
    coordinator: Coordinator,
    request: dict[str, Any],
    *,
    leader_host: str = "",
) -> dict[str, Any]:
    """Apply one remote tracker operation request against a leader coordinator."""
    base = _base_response(coordinator, request, leader_host=leader_host)
    try:
        schema_version = request.get("schema_version")
        if schema_version != REMOTE_OPERATION_SCHEMA_VERSION:
            return _rejected(
                base,
                "unsupported_schema_version",
                f"unsupported schema_version {schema_version!r}",
            )
        if request.get("project_id") != coordinator.config.project_id:
            return _rejected(
                base,
                "project_mismatch",
                "request project_id does not match leader project",
            )
        actor = request.get("actor")
        if not isinstance(actor, dict) or not str(actor.get("id") or "").strip():
            return _rejected(base, "invalid_payload", "actor.id is required")
        payload = request.get("payload")
        if not isinstance(payload, dict):
            return _rejected(base, "invalid_payload", "payload must be a JSON object")
        operation = str(request.get("operation") or "").strip()
        if operation in MUTATION_OPERATIONS:
            return _rejected(
                base,
                "authority_required",
                (
                    "mutating remote tracker operations require a persisted "
                    "idempotency implementation; this SSH adapter currently "
                    "supports read operations only"
                ),
            )
        if operation not in READ_OPERATIONS:
            return _rejected(base, "unknown_operation", f"unknown operation: {operation}")
        if _stale_recovery_requested(payload):
            return _rejected(
                base,
                "authority_required",
                (
                    "recover_stale_leases mutates leader state and is not "
                    "supported by read-only remote operations"
                ),
            )
        result = _read_operation_result(coordinator, operation, payload)
    except (KeyError, TypeError, ValueError) as exc:
        return _rejected(base, "invalid_payload", str(exc))
    except Exception as exc:  # pragma: no cover - defensive response boundary
        return _failed(base, "internal_error", str(exc))
    return {
        **base,
        "status": "succeeded",
        "result": result,
        "error": None,
    }


def remote_tracker_ssh_operation(
    target: RemoteSshTarget,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Run one remote tracker operation against an SSH leader."""
    try:
        return asyncio.run(_remote_tracker_ssh_operation_async(target, request))
    except Exception as exc:
        return _transport_failed_response(request, str(exc), leader_host=target.host)


async def _remote_tracker_ssh_operation_async(
    target: RemoteSshTarget,
    request: dict[str, Any],
) -> dict[str, Any]:
    asyncssh = _load_asyncssh()
    connect_kwargs: dict[str, Any] = {}
    if target.username:
        connect_kwargs["username"] = target.username
    if target.known_hosts:
        connect_kwargs["known_hosts"] = (
            None if target.known_hosts.lower() in {"none", "off", "false"} else target.known_hosts
        )
    if target.client_keys:
        connect_kwargs["client_keys"] = list(target.client_keys)
    command = _remote_operation_command(target)
    async with asyncssh.connect(
        target.host,
        port=target.port or 22,
        **connect_kwargs,
    ) as conn:
        completed = await conn.run(
            command,
            input=json.dumps(request, sort_keys=True) + "\n",
            check=False,
            timeout=target.timeout_seconds or None,
        )
    stdout = _ssh_text(completed.stdout).strip()
    if stdout:
        try:
            response = json.loads(stdout)
        except json.JSONDecodeError:
            response = _transport_failed_response(
                request,
                "leader returned non-JSON stdout",
                leader_host=target.host,
                detail={"stdout": stdout, "stderr": _ssh_text(completed.stderr)},
            )
    else:
        response = _transport_failed_response(
            request,
            "leader returned no response",
            leader_host=target.host,
            detail={"stderr": _ssh_text(completed.stderr)},
        )
    if int(completed.returncode or 0) != 0 and response.get("status") == "succeeded":
        response["status"] = "failed"
        response["error"] = {
            "code": "leader_unavailable",
            "message": f"leader command exited with {completed.returncode}",
            "retryable": True,
            "detail": {"stderr": _ssh_text(completed.stderr)},
        }
    return response


def _read_operation_result(
    coordinator: Coordinator,
    operation: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if operation == "status":
        return coordinator.status_payload(recover_stale_leases=False)
    if operation == "overview":
        return coordinator.overview_payload(
            recover_stale_leases=False,
            limit=int(payload.get("limit", 5)),
        )
    if operation == "task":
        return coordinator.task_detail_payload(
            _required_text(payload, "task_id"),
            recover_stale_leases=False,
        )
    if operation == "ready_tasks":
        return {
            "tasks": [
                state_to_dict(state)
                for state in coordinator.ready_tasks(
                    limit=int(payload.get("limit", 0)),
                    repo=str(payload.get("repo") or ""),
                    role=str(payload.get("role") or ""),
                    recover_stale_leases=False,
                )
            ]
        }
    if operation == "render_prompt":
        return {
            "prompt": coordinator.render_prompt(
                _required_text(payload, "task_id"),
                markdown=bool(payload.get("markdown", False)),
                recover_stale_leases=False,
            )
        }
    if operation == "completion_integrity":
        return coordinator.completion_integrity_payload()
    if operation == "list_proposals":
        return coordinator.proposed_tasks_payload(
            status=str(payload.get("status") or ""),
            intake_id=str(payload.get("intake_id") or ""),
            limit=int(payload.get("limit", 0)),
        )
    if operation == "list_interventions":
        return coordinator.interventions_payload(
            status=str(payload.get("status") or ""),
            reason=str(payload.get("reason") or ""),
            task_id=str(payload.get("task_id") or ""),
            limit=int(payload.get("limit", 0)),
        )
    raise ValueError(f"unknown operation: {operation}")


def _base_response(
    coordinator: Coordinator | None,
    request: dict[str, Any],
    *,
    leader_host: str = "",
) -> dict[str, Any]:
    leader: dict[str, str] = {"host": leader_host or socket.gethostname()}
    if coordinator is not None:
        leader.update(
            {
                "config_path": str(coordinator.config.effective_config_path),
                "db_path": str(coordinator.path_summary()["db_path"]),
            }
        )
    return {
        "schema_version": REMOTE_OPERATION_SCHEMA_VERSION,
        "request_id": str(request.get("request_id") or ""),
        "project_id": str(request.get("project_id") or ""),
        "operation": str(request.get("operation") or ""),
        "duplicate": False,
        "server_time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "audit_id": None,
        "leader": leader,
    }


def _rejected(base: dict[str, Any], code: str, message: str) -> dict[str, Any]:
    return {
        **base,
        "status": "rejected",
        "result": None,
        "error": {
            "code": code,
            "message": message,
            "retryable": False,
            "detail": {},
        },
    }


def _failed(
    base: dict[str, Any],
    code: str,
    message: str,
    *,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        **base,
        "status": "failed",
        "result": None,
        "error": {
            "code": code,
            "message": message,
            "retryable": True,
            "detail": detail or {},
        },
    }


def _transport_failed_response(
    request: dict[str, Any],
    message: str,
    *,
    leader_host: str = "",
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _failed(
        _base_response(None, request, leader_host=leader_host),
        "leader_unavailable",
        message,
        detail=detail,
    )


def _remote_operation_command(target: RemoteSshTarget) -> str:
    command = target.agent_tracker_command.strip() or "agent-tracker"
    return (
        f"cd {shlex.quote(target.remote_path)} && "
        f"{command} remote-operation --config {shlex.quote(target.remote_config)} --json"
    )


def _required_text(payload: dict[str, Any], key: str) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _stale_recovery_requested(payload: dict[str, Any]) -> bool:
    value = payload.get("recover_stale_leases", False)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


def _ssh_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def _load_asyncssh() -> Any:
    try:
        import asyncssh  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError(
            "SSH remote tracker transport requires the optional 'ssh' extra; "
            "install with `pip install agent-tracker[ssh]` or run `uv run --extra ssh ...`."
        ) from exc
    return asyncssh
