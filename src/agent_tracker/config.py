"""Project configuration loading.

This module owns validated JSON project config loading and shared configuration
constants used by command-line and documentation surfaces. Config files remain
the source of project semantics; environment variables only provide CLI default
paths before the normal validation path runs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

SUPPORTED_CONFIG_SCHEMA_VERSION = 1
PROJECT_CONFIG_ENV_VAR = "AGENT_TRACKER_CONFIG"
PROJECT_DB_ENV_VAR = "AGENT_TRACKER_DB"
DEFAULT_COORDINATION_POLICY = {
    "worktree_mode": "one_task_per_worktree",
    "pr_mode": "one_task_per_pr",
}
DEFAULT_TRACKER_AUTHORITY = {"role": "leader"}
COORDINATION_WORKTREE_MODES = {"one_task_per_worktree", "shared_worktree_serial"}
COORDINATION_PR_MODES = {"one_task_per_pr", "batch_pr_allowed"}
TRACKER_AUTHORITY_ROLES = {"leader", "follower"}

_TEXT_FIELDS = {
    "project_id",
    "name",
    "canonical_config_path",
    "state_root",
    "task_source_root",
    "db_path",
    "task_plan_path",
    "importer",
    "prompt_renderer",
    "event_adapter",
    "exporter",
    "pr_notification_setup_checker",
    "export_path",
    "spool_inbox",
    "spool_done",
    "spool_error",
}
_TRACKER_AUTHORITY_TEXT_FIELDS = {
    "role",
    "tracker_id",
    "leader_id",
    "generation",
    "epoch",
    "snapshot_id",
    "snapshot_created_at",
    "source_config_path",
    "source_db_path",
    "promoted_at",
    "promoted_by",
}
_TRACKER_AUTHORITY_FIELDS = _TRACKER_AUTHORITY_TEXT_FIELDS | {"max_snapshot_age_seconds"}
_SPOOL_PATH_FIELDS = {"inbox", "done", "error", "remote_inbox"}
_SPOOL_SSH_TEXT_FIELDS = {"username", "password", "known_hosts"}
_COMMAND_PATH_FIELDS = {"inbox", "processing", "done", "error", "responses"}
_WORKSPACE_TEXT_FIELDS = {
    "kind",
    "path",
    "config_path",
    "spool_outbox",
    "artifacts_path",
    "host",
    "username",
    "password",
    "known_hosts",
    "remote_path",
}
_WORKSPACE_LIST_FIELDS = {"roles", "capabilities", "worker_command", "client_keys"}


@dataclass(frozen=True)
class ProjectConfig:
    """Generic project configuration."""

    project_id: str
    name: str
    root: Path
    db_path: Path
    raw: dict[str, Any] = field(default_factory=dict)
    config_path: Path | None = None
    state_root: Path | None = None
    task_source_root: Path | None = None
    canonical_config_path: Path | None = None
    config_schema_version: int = SUPPORTED_CONFIG_SCHEMA_VERSION
    tracker_authority: dict[str, Any] = field(
        default_factory=lambda: dict(DEFAULT_TRACKER_AUTHORITY)
    )
    coordination_policy: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_COORDINATION_POLICY)
    )

    def resolve_path(self, key: str, default: str = "") -> Path:
        """Resolve a path-valued config key relative to the config directory."""
        return self._resolve_from(self.root, key, default)

    def resolve_state_path(self, key: str, default: str = "") -> Path:
        """Resolve a runtime state path relative to the configured state root."""
        return self._resolve_from(self.effective_state_root, key, default)

    def resolve_task_source_path(self, key: str, default: str = "") -> Path:
        """Resolve a task-definition path relative to the task source root."""
        return self._resolve_from(self.effective_task_source_root, key, default)

    @property
    def effective_config_path(self) -> Path:
        """Return the resolved config path, falling back to the config directory."""
        return self.config_path or self.root

    @property
    def effective_state_root(self) -> Path:
        """Return the base directory for runtime state."""
        return self.state_root or self.root

    @property
    def effective_task_source_root(self) -> Path:
        """Return the base directory for task definition sources."""
        return self.task_source_root or self.root

    def mutation_refusal_reason(self, db_path: str | Path | None = None) -> str:
        """Return a non-empty reason when a mutating operation is not allowed."""
        if self.tracker_authority.get("role", "leader") == "follower":
            leader = self.tracker_authority.get("leader_id") or "configured leader"
            return (
                "mutating commands are refused because this tracker is a "
                f"read-only follower of {leader}; promote it to leader before writing"
            )
        if self.canonical_config_path is not None:
            current = self.effective_config_path.resolve()
            canonical = self.canonical_config_path.resolve()
            if current != canonical:
                return (
                    "mutating commands must use canonical config "
                    f"{canonical}; current config is {current}"
                )
            actual_db_path = Path(db_path or self.db_path).expanduser().resolve()
            configured_db_path = self.db_path.resolve()
            if actual_db_path != configured_db_path:
                return (
                    "mutating commands cannot override the configured canonical "
                    f"database {configured_db_path}; current database is {actual_db_path}"
                )
        return ""

    def path_summary(self, db_path: str | Path | None = None) -> dict[str, str]:
        """Return resolved paths useful for inspection and command reporting."""
        summary = {
            "config_path": str(self.effective_config_path),
            "state_root": str(self.effective_state_root),
            "task_source_root": str(self.effective_task_source_root),
            "db_path": str(Path(db_path or self.db_path).expanduser()),
        }
        if self.canonical_config_path is not None:
            summary["canonical_config_path"] = str(self.canonical_config_path)
        if self.tracker_authority:
            summary["tracker_authority_role"] = str(
                self.tracker_authority.get("role", "leader")
            )
            leader_id = str(self.tracker_authority.get("leader_id", "")).strip()
            if leader_id:
                summary["tracker_authority_leader_id"] = leader_id
        if "task_plan_path" in self.raw:
            summary["task_source_path"] = str(self.resolve_task_source_path("task_plan_path"))
        return summary

    def _resolve_from(self, root: Path, key: str, default: str = "") -> Path:
        value = str(self.raw.get(key, default)).strip()
        if not value:
            return root
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = root / path
        return path


def _resolve(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path


def load_config(path: str | Path) -> ProjectConfig:
    """Load a JSON project config."""
    config_path = Path(path).expanduser().resolve()
    data = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("project config must be a JSON object")
    config_schema_version = _config_schema_version(data)
    _validate_text_fields(data)
    tracker_authority = _tracker_authority(data)
    _validate_spool(data)
    _validate_commands(data)
    _validate_workspaces(data)
    _validate_notifications(data)
    coordination_policy = _coordination_policy(data)
    raw = dict(data)
    raw["config_schema_version"] = config_schema_version
    raw["tracker_authority"] = dict(tracker_authority)
    root = config_path.parent
    project_id = _required_text(data, "project_id")
    name = _optional_text(data, "name") or project_id
    state_root = _resolve(root, _optional_text(data, "state_root", ".") or ".").resolve()
    task_source_root = _resolve(
        root,
        _optional_text(data, "task_source_root", ".") or ".",
    ).resolve()
    db_path = _resolve(
        state_root,
        _optional_text(data, "db_path", ".agent-tracker/state.sqlite")
        or ".agent-tracker/state.sqlite",
    )
    canonical_config_path = None
    canonical_value = _optional_text(data, "canonical_config_path")
    if canonical_value:
        canonical_path = Path(canonical_value).expanduser()
        if not canonical_path.is_absolute():
            raise ValueError("canonical_config_path must be absolute or start with ~")
        canonical_config_path = canonical_path.resolve()
    return ProjectConfig(
        config_schema_version=config_schema_version,
        project_id=project_id,
        name=name,
        root=root,
        db_path=db_path,
        raw=raw,
        config_path=config_path,
        state_root=state_root,
        task_source_root=task_source_root,
        canonical_config_path=canonical_config_path,
        tracker_authority=tracker_authority,
        coordination_policy=coordination_policy,
    )


def _config_schema_version(data: dict[str, Any]) -> int:
    """Return the validated config schema version."""
    value = data.get("config_schema_version", SUPPORTED_CONFIG_SCHEMA_VERSION)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("config_schema_version must be an integer")
    if value != SUPPORTED_CONFIG_SCHEMA_VERSION:
        raise ValueError(
            "unsupported config_schema_version "
            f"{value}; supported version is {SUPPORTED_CONFIG_SCHEMA_VERSION}"
        )
    return value


def _required_text(data: dict[str, Any], key: str) -> str:
    """Return a required non-empty string config field."""
    if key not in data:
        raise ValueError(f"config field {key!r} is required")
    text = _optional_text(data, key)
    if not text:
        raise ValueError(f"config field {key!r} must be non-empty")
    return text


def _optional_text(data: dict[str, Any], key: str, default: str = "") -> str:
    """Return a string config field, treating missing or null as a default."""
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ValueError(f"config field {key!r} must be a string")
    return value.strip()


def _validate_text_fields(data: dict[str, Any]) -> None:
    """Validate known string-valued top-level config fields."""
    for key in _TEXT_FIELDS:
        if key in data:
            _optional_text(data, key)


def _tracker_authority(data: dict[str, Any]) -> dict[str, Any]:
    """Return validated tracker leadership metadata."""
    if "tracker_authority" not in data or data["tracker_authority"] is None:
        return dict(DEFAULT_TRACKER_AUTHORITY)
    authority = data["tracker_authority"]
    if not isinstance(authority, dict):
        raise ValueError("config field 'tracker_authority' must be an object")
    unknown = sorted(set(authority) - _TRACKER_AUTHORITY_FIELDS)
    if unknown:
        joined = ", ".join(unknown)
        raise ValueError(f"unknown tracker_authority field: {joined}")
    result: dict[str, Any] = dict(DEFAULT_TRACKER_AUTHORITY)
    for key in _TRACKER_AUTHORITY_TEXT_FIELDS:
        if key in authority and authority[key] is not None:
            if not isinstance(authority[key], str):
                raise ValueError(f"config field 'tracker_authority.{key}' must be a string")
            result[key] = authority[key].strip()
    role = str(result.get("role") or "leader")
    if role not in TRACKER_AUTHORITY_ROLES:
        joined = ", ".join(sorted(TRACKER_AUTHORITY_ROLES))
        raise ValueError(f"config field 'tracker_authority.role' must be one of: {joined}")
    result["role"] = role
    if role == "follower" and not str(result.get("leader_id") or "").strip():
        raise ValueError("config field 'tracker_authority.leader_id' is required for followers")
    if "snapshot_created_at" in result and result["snapshot_created_at"]:
        _parse_tracker_datetime(
            str(result["snapshot_created_at"]),
            field_name="tracker_authority.snapshot_created_at",
        )
    if "promoted_at" in result and result["promoted_at"]:
        _parse_tracker_datetime(
            str(result["promoted_at"]),
            field_name="tracker_authority.promoted_at",
        )
    if (
        "max_snapshot_age_seconds" in authority
        and authority["max_snapshot_age_seconds"] is not None
    ):
        max_age = authority["max_snapshot_age_seconds"]
        if isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0:
            raise ValueError(
                "config field 'tracker_authority.max_snapshot_age_seconds' "
                "must be a non-negative integer"
            )
        result["max_snapshot_age_seconds"] = max_age
    return result


def _parse_tracker_datetime(value: str, *, field_name: str) -> datetime:
    """Parse a config datetime for validation."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"config field '{field_name}' must be an ISO datetime") from exc


def _validate_spool(data: dict[str, Any]) -> None:
    """Validate the optional local spool config block."""
    if "spool" not in data or data["spool"] is None:
        return
    spool = data["spool"]
    if not isinstance(spool, dict):
        raise ValueError("config field 'spool' must be an object")
    for key in _SPOOL_PATH_FIELDS:
        if key not in spool or spool[key] is None:
            continue
        if not isinstance(spool[key], str):
            raise ValueError(f"config field 'spool.{key}' must be a string")
    if "ssh" in spool and spool["ssh"] is not None:
        ssh = spool["ssh"]
        if not isinstance(ssh, dict):
            raise ValueError("config field 'spool.ssh' must be an object")
        for key in _SPOOL_SSH_TEXT_FIELDS:
            if key in ssh and ssh[key] is not None and not isinstance(ssh[key], str):
                raise ValueError(f"config field 'spool.ssh.{key}' must be a string")
        if "client_keys" in ssh and ssh["client_keys"] is not None:
            client_keys = ssh["client_keys"]
            if isinstance(client_keys, str):
                pass
            elif not isinstance(client_keys, list) or not all(
                isinstance(item, str) for item in client_keys
            ):
                raise ValueError(
                    "config field 'spool.ssh.client_keys' must be a string or list of strings"
                )


def _validate_commands(data: dict[str, Any]) -> None:
    """Validate the optional task-ingest command spool config block."""
    if "commands" not in data or data["commands"] is None:
        return
    commands = data["commands"]
    if not isinstance(commands, dict):
        raise ValueError("config field 'commands' must be an object")
    for key in _COMMAND_PATH_FIELDS:
        if key not in commands or commands[key] is None:
            continue
        if not isinstance(commands[key], str):
            raise ValueError(f"config field 'commands.{key}' must be a string")


def _validate_workspaces(data: dict[str, Any]) -> None:
    """Validate the optional cross-project workspace registry."""
    if "workspaces" not in data or data["workspaces"] is None:
        return
    workspaces = data["workspaces"]
    if not isinstance(workspaces, dict):
        raise ValueError("config field 'workspaces' must be an object")
    for name, value in workspaces.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("workspace names must be non-empty strings")
        if not isinstance(value, dict):
            raise ValueError(f"config field 'workspaces.{name}' must be an object")
        kind = value.get("kind", "local")
        if not isinstance(kind, str) or kind.strip() not in {"local", "ssh"}:
            raise ValueError(f"config field 'workspaces.{name}.kind' must be 'local' or 'ssh'")
        if kind.strip() == "local" and not _optional_text(value, "path"):
            raise ValueError(f"config field 'workspaces.{name}.path' is required")
        if kind.strip() == "ssh":
            if not _optional_text(value, "host"):
                raise ValueError(f"config field 'workspaces.{name}.host' is required")
            if not _optional_text(value, "remote_path"):
                raise ValueError(f"config field 'workspaces.{name}.remote_path' is required")
            if (
                "port" in value
                and value["port"] is not None
                and (isinstance(value["port"], bool) or not isinstance(value["port"], (int, str)))
            ):
                raise ValueError(
                    f"config field 'workspaces.{name}.port' must be an integer or string"
                )
        for key in _WORKSPACE_TEXT_FIELDS:
            if key in value and value[key] is not None and not isinstance(value[key], str):
                raise ValueError(f"config field 'workspaces.{name}.{key}' must be a string")
        for key in _WORKSPACE_LIST_FIELDS:
            if key not in value or value[key] is None:
                continue
            if isinstance(value[key], str):
                continue
            if not isinstance(value[key], list) or not all(
                isinstance(item, str) for item in value[key]
            ):
                raise ValueError(
                    f"config field 'workspaces.{name}.{key}' must be a string or list of strings"
                )


def _coordination_policy(data: dict[str, Any]) -> dict[str, str]:
    """Return validated coordinator workflow policy with conservative defaults."""
    if "coordination_policy" not in data or data["coordination_policy"] is None:
        return dict(DEFAULT_COORDINATION_POLICY)
    policy = data["coordination_policy"]
    if not isinstance(policy, dict):
        raise ValueError("config field 'coordination_policy' must be an object")
    unknown = sorted(set(policy) - {"worktree_mode", "pr_mode"})
    if unknown:
        joined = ", ".join(unknown)
        raise ValueError(f"unknown coordination_policy field: {joined}")
    result = dict(DEFAULT_COORDINATION_POLICY)
    if "worktree_mode" in policy:
        result["worktree_mode"] = _coordination_policy_choice(
            policy["worktree_mode"],
            field_name="coordination_policy.worktree_mode",
            choices=COORDINATION_WORKTREE_MODES,
        )
    if "pr_mode" in policy:
        result["pr_mode"] = _coordination_policy_choice(
            policy["pr_mode"],
            field_name="coordination_policy.pr_mode",
            choices=COORDINATION_PR_MODES,
        )
    return result


def _coordination_policy_choice(
    value: Any,
    *,
    field_name: str,
    choices: set[str],
) -> str:
    """Return one validated coordination policy choice."""
    if not isinstance(value, str):
        raise ValueError(f"config field '{field_name}' must be a string")
    cleaned = value.strip()
    if cleaned not in choices:
        joined = ", ".join(sorted(choices))
        raise ValueError(f"config field '{field_name}' must be one of: {joined}")
    return cleaned


def _validate_notifications(data: dict[str, Any]) -> None:
    """Validate optional notification settings."""
    if "notifications" not in data or data["notifications"] is None:
        return
    notifications = data["notifications"]
    if not isinstance(notifications, dict):
        raise ValueError("config field 'notifications' must be an object")
    github = notifications.get("github")
    if github is None:
        return
    if not isinstance(github, dict):
        raise ValueError("config field 'notifications.github' must be an object")
    if "allow_live" in github and not isinstance(github["allow_live"], bool):
        raise ValueError("config field 'notifications.github.allow_live' must be a boolean")
    if (
        "prepared_payload_path" in github
        and github["prepared_payload_path"] is not None
        and not isinstance(github["prepared_payload_path"], str)
    ):
        raise ValueError(
            "config field 'notifications.github.prepared_payload_path' must be a string"
        )
