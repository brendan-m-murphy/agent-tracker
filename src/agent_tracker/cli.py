"""Command-line interface for agent-tracker."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sqlite3
import sys
from pathlib import Path
from typing import Any

import click
import typer

from agent_tracker.config import (
    PROJECT_CONFIG_ENV_VAR,
    PROJECT_DB_ENV_VAR,
    SUPPORTED_CONFIG_SCHEMA_VERSION,
    load_config,
)
from agent_tracker.db import (
    intake_to_dict,
    intervention_to_dict,
    notebook_to_dict,
    proposed_task_to_dict,
    state_to_dict,
)
from agent_tracker.models import (
    INTAKE_STATES,
    INTEGRATION_STATES,
    INTERVENTION_REASONS,
    INTERVENTION_STATES,
)
from agent_tracker.remote import (
    RemoteSshTarget,
    build_remote_operation_request,
    dispatch_remote_operation,
    remote_tracker_ssh_operation,
)
from agent_tracker.rendering import HumanOutputRenderer
from agent_tracker.service import STRUCTURED_INTAKE_KINDS, Coordinator

BOOTSTRAP_GITIGNORE_LINES = (
    ".agent-tracker/",
    "spool/",
    "exports/*.json",
)


def coordinator(args: argparse.Namespace) -> Coordinator:
    """Build a coordinator from CLI args."""
    config_path = _resolve_config_arg(args)
    config = load_config(config_path)
    db_value = _resolve_db_arg(args)
    db_path = Path(db_value).expanduser() if db_value else None
    return Coordinator(config, db_path=db_path)


def _resolve_config_arg(args: argparse.Namespace) -> str:
    """Return the explicit or environment-provided project config path."""
    config_path = str(getattr(args, "config", "") or "").strip()
    if config_path:
        return config_path
    env_config_path = os.environ.get(PROJECT_CONFIG_ENV_VAR, "").strip()
    if env_config_path:
        return env_config_path
    raise ValueError(
        f"Project config JSON path is required; pass --config or set {PROJECT_CONFIG_ENV_VAR}"
    )


def _resolve_db_arg(args: argparse.Namespace) -> str:
    """Return the explicit or environment-provided SQLite database path."""
    db_path = str(getattr(args, "db", "") or "").strip()
    if db_path:
        return db_path
    return os.environ.get(PROJECT_DB_ENV_VAR, "").strip()


def print_json(payload: Any) -> None:
    """Print JSON."""
    print(json.dumps(payload, indent=2))


def human_renderer(args: argparse.Namespace | None = None) -> HumanOutputRenderer:
    """Return a human output renderer bound to the current stdout stream."""
    color = False if getattr(args, "no_color", False) else None
    return HumanOutputRenderer(color=color)


def print_overview(payload: dict[str, Any]) -> None:
    """Print a grouped project overview."""
    human_renderer().overview(payload)


def print_plain_overview(payload: dict[str, Any]) -> None:
    """Print a line-oriented grouped project overview."""
    human_renderer().overview_plain(payload)


def print_wide_overview(payload: dict[str, Any]) -> None:
    """Print a grouped project overview with targeted wide-terminal context."""
    human_renderer().overview_wide(payload)


def print_overview_item(group: str, item: dict[str, Any]) -> None:
    """Print one overview item."""
    human_renderer().overview_item(group, item)


def print_path_report(coord: Coordinator) -> None:
    """Report resolved paths before a mutating command."""
    paths = coord.path_summary()
    print("agent-tracker paths:", file=sys.stderr)
    for key in (
        "config_path",
        "canonical_config_path",
        "state_root",
        "task_source_root",
        "task_source_path",
        "db_path",
    ):
        if key in paths:
            print(f"  {key}: {paths[key]}", file=sys.stderr)


def command_init_project(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser()
    created = bootstrap_project(
        root,
        project_id=args.project_id,
        name=args.name,
        task_id=args.task_id,
        task_title=args.task_title,
        canonical_config=args.canonical_config,
        force=args.force,
        write_gitignore=not args.no_gitignore,
    )
    config_path = root.resolve() / "project.json"
    print(f"Created plugin-free agent-tracker project at {root.resolve()}")
    for path in created:
        print(f"  {path}")
    print("Next commands:")
    print(f"  agent-tracker init --config {config_path}")
    print(f"  agent-tracker import --config {config_path}")
    print(f"  agent-tracker next --config {config_path} --limit 1")
    return 0


def bootstrap_project(
    root: Path,
    *,
    project_id: str,
    name: str,
    task_id: str,
    task_title: str,
    canonical_config: bool,
    force: bool,
    write_gitignore: bool,
) -> list[Path]:
    """Create a conventional plugin-free tracker project layout."""
    if root.exists() and not root.is_dir():
        raise ValueError(f"project path is not a directory: {root}")
    root.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    project_id = project_id.strip() or _default_project_id(root)
    name = name.strip() or _default_project_name(project_id)
    task_id = task_id.strip() or "first-task"
    task_title = task_title.strip() or "Write the first task"
    config_path = root / "project.json"
    task_plan_path = root / "tasks.json"
    if not force:
        for path in (config_path, task_plan_path):
            if path.exists():
                raise ValueError(f"refusing to overwrite existing file: {path}")

    for directory in (
        root / ".agent-tracker",
        root / "spool" / "inbox",
        root / "spool" / "done",
        root / "spool" / "error",
        root / "exports",
        root / "notebooks" / "repos",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    config_payload: dict[str, Any] = {
        "config_schema_version": SUPPORTED_CONFIG_SCHEMA_VERSION,
        "project_id": project_id,
        "name": name,
        "db_path": ".agent-tracker/state.sqlite",
        "task_plan_path": "tasks.json",
        "export_path": "exports/snapshot.json",
        "spool": {
            "inbox": "spool/inbox",
            "done": "spool/done",
            "error": "spool/error",
        },
    }
    if canonical_config:
        config_payload["canonical_config_path"] = str(config_path)
        config_payload["state_root"] = str(root)
        config_payload["task_source_root"] = str(root)

    task_payload = {
        "tasks": [
            {
                "id": task_id,
                "title": task_title,
                "status": "pending",
                "priority": 10,
                "summary": "Replace this starter task with the first real tracker task.",
                "validation_checks": [
                    "Manual check: the task description is specific enough to claim."
                ],
                "next_action": "Edit tasks.json with your real task plan, then run import.",
                "metadata": {
                    "roles": ["maintainer"],
                    "write_scopes": ["tasks.json"],
                },
            }
        ]
    }

    created = [
        _write_json(config_path, config_payload, force=force),
        _write_json(task_plan_path, task_payload, force=force),
    ]
    if write_gitignore:
        gitignore = _update_gitignore(root)
        if gitignore is not None:
            created.append(gitignore)
    return created


def _write_json(path: Path, payload: dict[str, Any], *, force: bool) -> Path:
    """Write a JSON file unless overwrite protection blocks it."""
    if path.exists() and not force:
        raise ValueError(f"refusing to overwrite existing file: {path}")
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _update_gitignore(root: Path) -> Path | None:
    path = root / ".gitignore"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    existing = {line.strip() for line in text.splitlines()}
    missing = [line for line in BOOTSTRAP_GITIGNORE_LINES if line not in existing]
    if not missing:
        return None
    if text and not text.endswith("\n"):
        text += "\n"
    text += "\n".join(missing) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _default_project_id(root: Path) -> str:
    chars: list[str] = []
    previous_separator = False
    for char in root.name.lower():
        if char.isalnum():
            chars.append(char)
            previous_separator = False
        elif not previous_separator:
            chars.append("-")
            previous_separator = True
    return "".join(chars).strip("-") or "tracker"


def _default_project_name(project_id: str) -> str:
    return (
        " ".join(part for part in project_id.replace("_", "-").split("-") if part).title()
        or "Tracker"
    )


def command_init(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.init()
    print(f"Initialized {coord.config.project_id} at {coord.store.path}")
    return 0


def command_import(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    count = coord.import_tasks(reconcile_runtime_state=args.reconcile_runtime_state)
    policy = (
        "with runtime-state reconciliation" if args.reconcile_runtime_state else "definitions only"
    )
    print(f"Imported {count} task definitions for {coord.config.project_id} ({policy})")
    return 0


def command_status(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.status_payload(recover_stale_leases=args.recover_stale_leases)
    if args.json:
        print_json(payload)
        return 0
    human_renderer(args).status(payload)
    return 0


def command_overview(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.overview_payload(
        recover_stale_leases=args.recover_stale_leases,
        limit=args.limit,
    )
    if args.json:
        print_json(payload)
        return 0
    if args.plain:
        print_plain_overview(payload)
        return 0
    if args.wide:
        human_renderer(args).overview_wide(payload)
        return 0
    human_renderer(args).overview(payload)
    return 0


def command_next(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    ready = coord.ready_tasks(
        limit=args.limit,
        repo=args.repo,
        role=args.role,
        recover_stale_leases=args.recover_stale_leases,
    )
    if args.json:
        print_json([state_to_dict(state) for state in ready])
        return 0
    human_renderer(args).next_tasks(ready)
    return 0


def command_task(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    state = coord.get_task(args.task_id, recover_stale_leases=args.recover_stale_leases)
    if args.json:
        print_json(state_to_dict(state))
        return 0
    print(
        coord.render_prompt(
            args.task_id,
            markdown=args.markdown,
            recover_stale_leases=args.recover_stale_leases,
        ),
        end="",
    )
    return 0


def command_show(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.task_detail_payload(
        args.task_id,
        recover_stale_leases=args.recover_stale_leases,
    )
    if args.json:
        print_json(payload)
        return 0
    human_renderer(args).task_detail(payload)
    return 0


def command_claim(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    claim = coord.claim(
        agent_id=args.agent,
        task_id=args.task_id,
        repo=args.repo,
        role=args.role,
        lease_seconds=args.lease_seconds,
    )
    print_json(claim.__dict__)
    return 0


def command_heartbeat(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    claim = coord.heartbeat(
        args.task_id,
        lease_token=args.lease_token,
        lease_seconds=args.lease_seconds,
        agent_id=args.agent,
    )
    print_json(claim.__dict__)
    return 0


def command_complete(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.complete(
        args.task_id,
        lease_token=args.lease_token,
        evidence=args.evidence,
        agent_id=args.agent,
        direct_merge=args.direct_merge,
    )
    print(f"Completed {args.task_id}")
    return 0


def command_release(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    payload = coord.release(
        args.task_id,
        lease_token=args.lease_token,
        reason=args.reason,
        agent_id=args.agent,
        status=args.status,
    )
    if args.json:
        print_json(payload)
        return 0
    print(f"Released {args.task_id} to {payload['status']}")
    return 0


def command_record_evidence(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    inserted = coord.record_evidence(args.task_id, args.uri, actor=args.actor)
    if args.json:
        print_json({"task_id": args.task_id, "uri": args.uri, "inserted": inserted})
        return 0
    verb = "Recorded" if inserted else "Evidence already recorded"
    print(f"{verb} for {args.task_id}: {args.uri}")
    return 0


def command_check_completion_integrity(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.completion_integrity_payload()
    if args.json:
        print_json(payload)
        return 0 if payload["ok"] else 1
    if payload["ok"]:
        print("Completion integrity OK")
        return 0
    human_renderer().completion_integrity(payload)
    return 1


def command_check_follower(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    leader_status = _load_optional_json(args.leader_json)
    payload = coord.follower_check_payload(leader_status=leader_status)
    if args.json:
        print_json(payload)
        return 0 if payload["consistency"]["ok"] else 1
    consistency = payload["consistency"]
    print(f"Follower consistency: {consistency['status']}")
    print(f"  reason: {consistency['reason']}")
    print(f"  role: {payload['tracker_authority']['role']}")
    print(f"  snapshot: {payload['local_snapshot']['fingerprint']}")
    return 0 if consistency["ok"] else 1


def _load_optional_json(path: str) -> dict[str, Any] | None:
    """Load optional JSON from a file path or stdin."""
    cleaned = path.strip()
    if not cleaned:
        return None
    raw = sys.stdin.read() if cleaned == "-" else Path(cleaned).read_text(encoding="utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("leader JSON payload must be an object")
    return payload


def command_submit_review(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.submit_review(
        args.task_id,
        lease_token=args.lease_token,
        evidence=args.evidence,
        agent_id=args.agent,
    )
    print(f"Submitted {args.task_id} for review")
    return 0


def command_await_integration(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.await_integration(
        args.task_id,
        lease_token=args.lease_token,
        status=args.status,
        evidence=args.evidence,
        agent_id=args.agent,
    )
    print(f"Set {args.task_id} to {args.status}")
    return 0


def command_resolve_review(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.resolve_review(
        args.task_id,
        status=args.status,
        evidence=args.evidence,
        agent_id=args.agent,
        reason=args.reason,
        direct_merge=args.direct_merge,
    )
    print(f"Resolved review for {args.task_id} as {args.status}")
    return 0


def command_resolve_integration(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.resolve_integration(
        args.task_id,
        status=args.status,
        evidence=args.evidence,
        agent_id=args.agent,
        reason=args.reason,
        direct_merge=args.direct_merge,
    )
    print(f"Resolved integration for {args.task_id} as {args.status}")
    return 0


def command_fail(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    coord.fail(args.task_id, lease_token=args.lease_token, reason=args.reason, agent_id=args.agent)
    print(f"Failed {args.task_id}")
    return 0


def command_ingest_event(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    inserted = coord.ingest_event_file(args.event_json, actor=args.actor)
    print("inserted" if inserted else "duplicate")
    return 0


def command_ingest_spool(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    print_json(coord.ingest_spool(actor=args.actor))
    return 0


def command_pull_spool(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    print_json(coord.pull_spool(dry_run=args.dry_run))
    return 0


def command_process_task_ingest(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    result = coord.process_task_ingest_commands(actor=args.actor, limit=args.limit)
    if args.json:
        print_json(result)
        return 0
    human_renderer().task_ingest(result)
    return 0


def command_remote_operation(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    raw = sys.stdin.read()
    try:
        request = json.loads(raw)
    except json.JSONDecodeError as exc:
        request = {
            "schema_version": 1,
            "request_id": "",
            "project_id": coord.config.project_id,
            "operation": "",
            "payload": {},
        }
        response = dispatch_remote_operation(coord, request)
        response["status"] = "rejected"
        response["error"] = {
            "code": "invalid_payload",
            "message": str(exc),
            "retryable": False,
            "detail": {},
        }
        response["result"] = None
    else:
        if not isinstance(request, dict):
            request = {
                "schema_version": 1,
                "request_id": "",
                "project_id": coord.config.project_id,
                "operation": "",
                "payload": {},
            }
            response = dispatch_remote_operation(coord, request)
            response["status"] = "rejected"
            response["error"] = {
                "code": "invalid_payload",
                "message": "remote operation request must be a JSON object",
                "retryable": False,
                "detail": {},
            }
            response["result"] = None
        else:
            response = dispatch_remote_operation(coord, request)
    print_json(response)
    return 0 if response.get("status") == "succeeded" else 1


def command_remote_ssh(args: argparse.Namespace) -> int:
    payload = parse_json_object(args.payload_json, "payload-json")
    project_id = args.project_id.strip()
    if not project_id and args.config:
        project_id = load_config(args.config).project_id
    if not project_id:
        raise ValueError("project id is required; pass --project-id or --config")
    request = build_remote_operation_request(
        project_id=project_id,
        operation=args.operation,
        actor_id=args.actor,
        actor_role=args.role,
        request_id=args.request_id,
        idempotency_key=args.idempotency_key,
        payload=payload,
    )
    response = remote_tracker_ssh_operation(
        RemoteSshTarget(
            host=args.host,
            username=args.username,
            port=args.port,
            known_hosts=args.known_hosts,
            client_keys=tuple(args.client_key or []),
            remote_path=args.remote_path,
            remote_config=args.remote_config,
            agent_tracker_command=args.remote_command,
            timeout_seconds=args.timeout_seconds,
        ),
        request,
    )
    print_json(response)
    return 0 if response.get("status") == "succeeded" else 1


def command_list_workspaces(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.workspace_payload()
    if args.json:
        print_json(payload)
        return 0
    human_renderer().workspaces(payload)
    return 0


def command_launch_worker(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    prompt_text = args.prompt
    if args.prompt_file:
        prompt_text = Path(args.prompt_file).expanduser().read_text(encoding="utf-8")
    command = list(args.command)
    if args.command_string:
        command = shlex.split(args.command_string)
    result = coord.launch_worker(
        args.workspace,
        task_id=args.task_id,
        prompt_text=prompt_text,
        agent_id=args.agent,
        role=args.role,
        lease_seconds=args.lease_seconds,
        claim_task=args.claim_task,
        markdown=args.markdown,
        execute=args.execute,
        command=command or None,
        dry_run=args.dry_run,
        timeout_seconds=args.timeout_seconds,
        branch=args.branch,
        base_ref=args.base_ref,
        worktree_path=args.worktree_path,
    )
    if args.json:
        print_json(result)
        return 0
    human_renderer().worker_launch(result)
    return 0


def command_record_intervention(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    metadata = parse_json_object(args.metadata_json, "metadata-json")
    intervention = coord.record_intervention(
        reason=args.reason,
        task_id=args.task_id,
        summary=args.summary,
        metadata=metadata,
        intervention_id=args.id,
        actor=args.actor,
    )
    print_json(intervention_to_dict(intervention))
    return 0


def command_list_interventions(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.interventions_payload(
        status=args.status,
        reason=args.reason,
        task_id=args.task_id,
        limit=args.limit,
    )
    if args.json:
        print_json(payload)
        return 0
    renderer = human_renderer()
    if not payload["interventions"]:
        renderer.raw_line("No interventions.")
        return 0
    for item in payload["interventions"]:
        renderer.line(f"{item['id']}: {item['summary']}", subsequent_indent="  ")
        rows: list[tuple[str, object]] = [
            ("status", item["status"]),
            ("reason", item["reason"]),
        ]
        if item["task_id"]:
            rows.append(("task", item["task_id"]))
        if item.get("resolution"):
            rows.append(("resolution", item["resolution"]))
        if item.get("evidence"):
            rows.append(("evidence", ", ".join(item["evidence"])))
        renderer.kv_table(rows, label_width=10)
    return 0


def command_resolve_intervention(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    intervention = coord.resolve_intervention(
        args.intervention_id,
        resolution=args.reason,
        evidence=args.evidence,
        actor=args.actor,
    )
    print_json(intervention_to_dict(intervention))
    return 0


def command_check_pr_notification_setup(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.pr_notification_setup_payload(
        workspace=args.workspace,
        repo_path=args.repo_path,
        remote=args.remote,
        timeout_seconds=args.timeout_seconds,
    )
    if args.json:
        print_json(payload)
        return 0
    renderer = human_renderer()
    renderer.section("PR notification setup")
    renderer.kv_table(
        [
            ("status", payload["status"]),
            ("ok", str(payload["ok"]).lower()),
            ("posting", payload["posting"]["mode"]),
            ("workspace", payload["workspace"].get("name") or "(config root)"),
            ("path", payload["workspace"]["path"]),
        ],
        label_width=10,
    )
    remote = payload["repo"].get("remote")
    if remote:
        renderer.kv_table(
            [
                ("remote", f"{remote['name']} {remote['url']}"),
                ("branch", payload["repo"].get("branch") or "(none)"),
            ],
            label_width=10,
        )
    target = payload.get("target")
    if target:
        renderer.kv_table(
            [("pr", target["url"]), ("auth", payload["auth"]["method"])],
            label_width=10,
        )
    if payload["issues"]:
        renderer.section("Issues")
        for issue in payload["issues"]:
            renderer.line(
                f"{issue['severity']} {issue['code']}: {issue['message']}",
                initial_indent="  ",
                subsequent_indent="  ",
            )
            renderer.line(
                f"remediation: {issue['remediation']}",
                initial_indent="    ",
                subsequent_indent="    ",
            )
    else:
        renderer.raw_line("No setup issues detected.")
    return 0


def command_export_pr_notifications(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.export_pr_notifications(
        workspace=args.workspace,
        repo_path=args.repo_path,
        remote=args.remote,
        timeout_seconds=args.timeout_seconds,
        prepared_payload_path=args.prepared_payload_path,
        dry_run=args.dry_run,
        actor=args.actor,
    )
    if args.json:
        print_json(payload)
        return 0 if payload["ok"] else 1
    print_path_report(coord)
    renderer = human_renderer()
    renderer.section("PR notification export")
    rows: list[tuple[str, object]] = [
        ("status", payload["status"]),
        ("action", payload["action"]),
        ("ok", str(payload["ok"]).lower()),
    ]
    if payload.get("target_key"):
        rows.append(("target", payload["target_key"]))
    if payload.get("prepared_payload_path"):
        rows.append(("payload", payload["prepared_payload_path"]))
    delivery = payload.get("delivery")
    if isinstance(delivery, dict) and delivery.get("comment_id"):
        rows.append(("comment", delivery["comment_id"]))
    renderer.kv_table(rows, label_width=10)
    if payload.get("issues"):
        renderer.section("Issues")
        for issue in payload["issues"]:
            renderer.line(
                f"{issue['severity']} {issue['code']}: {issue['message']}",
                initial_indent="  ",
                subsequent_indent="  ",
            )
            renderer.line(
                f"remediation: {issue['remediation']}",
                initial_indent="    ",
                subsequent_indent="    ",
            )
    return 0 if payload["ok"] else 1


def command_record_intake(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    metadata = parse_intake_metadata(args.metadata_json, getattr(args, "metadata", []))
    intake = coord.record_intake(
        args.text,
        kind=args.kind,
        source=args.source,
        repo=args.repo,
        tags=args.tag,
        metadata=metadata,
        intake_id=args.id,
        actor=args.actor,
    )
    print_json(intake_to_dict(intake))
    return 0


def command_capture_intake(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    metadata = parse_intake_metadata(args.metadata_json, args.metadata)
    intake = coord.record_structured_intake(
        args.text,
        kind=args.kind,
        source=args.source,
        repo=args.repo,
        tags=args.tag,
        metadata=metadata,
        intake_id=args.id,
        actor=args.actor,
    )
    print_json(intake_to_dict(intake))
    return 0


def command_list_intake(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.intake_payload(
        status=args.status,
        kind=args.kind,
        repo=args.repo,
        limit=args.limit,
    )
    if args.json:
        print_json(payload)
        return 0
    human_renderer(args).intake(payload)
    return 0


def command_update_intake(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    intake = coord.update_intake_status(
        args.intake_id,
        status=args.status,
        actor=args.actor,
    )
    print_json(intake_to_dict(intake))
    return 0


def command_propose_task(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    metadata = parse_json_object(args.metadata_json, "metadata-json")
    proposal = coord.propose_task_from_intake(
        args.intake_id,
        task_id=args.task_id,
        title=args.title,
        repo=args.repo,
        summary=args.summary,
        next_action=args.next_action,
        role=args.role,
        write_scopes=args.write_scope,
        validation_checks=args.validation_check,
        requirements=[parse_dependency(value) for value in args.dependency],
        authority=args.authority,
        intervention_needs=args.intervention_need,
        notebook_paths=args.notebook_path,
        notebook_updates=args.notebook_update,
        metadata=metadata,
        proposal_id=args.proposal_id,
        actor=args.actor,
    )
    print_json(proposed_task_to_dict(proposal))
    return 0


def command_plan_task(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    intake_metadata = parse_intake_metadata(
        args.intake_metadata_json,
        args.intake_metadata,
        label="intake-metadata-json",
    )
    metadata = parse_json_object(args.metadata_json, "metadata-json")
    proposal = coord.plan_task_from_text(
        args.text,
        task_id=args.task_id,
        title=args.title,
        kind=args.kind,
        source=args.source,
        intake_repo=args.intake_repo,
        tags=args.tag,
        intake_metadata=intake_metadata,
        repo=args.repo,
        summary=args.summary,
        next_action=args.next_action,
        role=args.role,
        write_scopes=args.write_scope,
        validation_checks=args.validation_check,
        requirements=[parse_dependency(value) for value in args.dependency],
        authority=args.authority,
        intervention_needs=args.intervention_need,
        notebook_paths=args.notebook_path,
        notebook_updates=args.notebook_update,
        metadata=metadata,
        proposal_id=args.proposal_id,
        intake_id=args.intake_id,
        actor=args.actor,
    )
    print_json(proposed_task_to_dict(proposal))
    return 0


def command_promote_proposal(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    proposal = coord.promote_proposed_task(args.proposal_id, actor=args.actor)
    print_json(proposed_task_to_dict(proposal))
    return 0


def command_update_proposal(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    metadata = (
        parse_json_object(args.metadata_json, "metadata-json")
        if args.metadata_json is not None
        else None
    )
    proposal = coord.update_proposed_task(
        args.proposal_id,
        task_id=args.task_id,
        title=args.title,
        repo=args.repo,
        summary=args.summary,
        next_action=args.next_action,
        role=args.role,
        write_scopes=args.write_scope,
        validation_checks=args.validation_check,
        requirements=parse_dependencies(args.dependency),
        authority=args.authority,
        notebook_paths=args.notebook_path,
        metadata=metadata,
        actor=args.actor,
    )
    print_json(proposed_task_to_dict(proposal))
    return 0


def command_withdraw_proposal(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    proposal = coord.withdraw_proposed_task(args.proposal_id, actor=args.actor)
    print_json(proposed_task_to_dict(proposal))
    return 0


def command_list_proposals(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.proposed_tasks_payload(
        status=args.status,
        intake_id=args.intake_id,
        limit=args.limit,
    )
    if args.json:
        print_json(payload)
        return 0
    human_renderer(args).proposals(payload)
    return 0


def command_notebook_list(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    payload = coord.notebook_payload()
    if args.json:
        print_json(payload)
        return 0
    notebooks = payload["notebooks"]
    if not notebooks:
        print("No notebooks.")
        return 0
    for notebook in notebooks:
        title = f" - {notebook['title']}" if notebook.get("title") else ""
        print(f"{notebook['id']}: {notebook['path']}{title}")
    return 0


def command_notebook_show(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print(coord.read_notebook(_notebook_path_arg(args)), end="")
    return 0


def command_notebook_append(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    notebook_path, text = _notebook_append_args(args)
    record = coord.append_notebook(
        notebook_path,
        text,
        actor=args.actor,
    )
    print_json(notebook_to_dict(record))
    return 0


def command_export(args: argparse.Namespace) -> int:
    coord = coordinator(args)
    print_path_report(coord)
    for path in coord.export():
        print(path)
    return 0


def add_common(parser: argparse.ArgumentParser) -> None:
    """Add common project args."""
    parser.add_argument(
        "--config",
        default="",
        help=f"Project config JSON path. Defaults to ${PROJECT_CONFIG_ENV_VAR}.",
    )
    parser.add_argument(
        "--db",
        default="",
        help=f"Override SQLite DB path. Defaults to ${PROJECT_DB_ENV_VAR}.",
    )


def add_human_output_arguments(parser: argparse.ArgumentParser) -> None:
    """Add common human-rendering controls."""
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colour in human output. JSON and plain modes are unchanged.",
    )


def parse_json_object(value: str, label: str) -> dict[str, Any]:
    """Parse a JSON object CLI argument."""
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError(f"{label} must be a JSON object")
    return parsed


def parse_key_value_metadata(values: list[str]) -> dict[str, str]:
    """Parse repeatable metadata KEY=VALUE CLI arguments."""
    metadata: dict[str, str] = {}
    for value in values:
        key, separator, raw = value.partition("=")
        key = key.strip()
        if not separator or not key:
            raise ValueError("metadata entries must use KEY=VALUE")
        metadata[key] = raw.strip()
    return metadata


def parse_intake_metadata(
    metadata_json: str,
    metadata_entries: list[str],
    *,
    label: str = "metadata-json",
) -> dict[str, Any]:
    """Parse intake metadata from JSON plus repeatable KEY=VALUE entries."""
    metadata = parse_json_object(metadata_json, label)
    metadata.update(parse_key_value_metadata(metadata_entries))
    return metadata


def parse_dependency(value: str) -> dict[str, str]:
    """Parse a proposed task dependency argument."""
    task_id, separator, description = value.partition(":")
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("dependency must start with a task id")
    return {
        "kind": "task",
        "task": task_id,
        "description": description.strip() if separator else "",
    }


def parse_dependencies(values: list[str] | None) -> list[dict[str, str]] | None:
    """Parse optional proposed task dependency arguments."""
    if values is None:
        return None
    if not any(value.strip() for value in values):
        return []
    return [parse_dependency(value) for value in values]


def add_record_intake_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for commands that record raw intake."""
    add_common(parser)
    parser.add_argument("text", help="Raw intake text to preserve for triage.")
    parser.add_argument("--id", default="", help="Optional stable intake id.")
    parser.add_argument(
        "--kind", default="idea", help="Intake kind, such as idea, feature, check, or note."
    )
    parser.add_argument(
        "--source", default="", help="Where the intake came from, such as user, thread, or review."
    )
    parser.add_argument("--repo", default="", help="Repository or component this intake concerns.")
    parser.add_argument("--tag", action="append", default=[], help="Repeatable triage tag.")
    parser.add_argument(
        "--metadata",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Repeatable structured metadata entry merged into metadata-json.",
    )
    parser.add_argument(
        "--metadata-json", default="{}", help="JSON object for structured metadata."
    )
    parser.add_argument("--actor", default="system", help="Actor recorded in audit history.")
    parser.set_defaults(func=command_record_intake)


def add_capture_intake_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for the guided structured intake helper."""
    add_common(parser)
    parser.add_argument("text", help="Raw intake text to preserve exactly for triage.")
    parser.add_argument("--id", default="", help="Optional stable intake id.")
    parser.add_argument(
        "--kind",
        required=True,
        help=f"Required intake kind: {', '.join(STRUCTURED_INTAKE_KINDS)}.",
    )
    parser.add_argument(
        "--source",
        required=True,
        help="Required source, such as user, thread URL, review, or agent id.",
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="Required repository or component this intake concerns.",
    )
    parser.add_argument("--tag", action="append", default=[], help="Repeatable triage tag.")
    parser.add_argument(
        "--metadata",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Repeatable structured metadata entry merged into metadata-json.",
    )
    parser.add_argument(
        "--metadata-json", default="{}", help="JSON object for structured metadata."
    )
    parser.add_argument("--actor", default="system", help="Actor recorded in audit history.")
    parser.set_defaults(func=command_capture_intake)


def add_list_intake_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for commands that list raw intake."""
    add_common(parser)
    parser.add_argument("--json", action="store_true")
    add_human_output_arguments(parser)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--status", default="")
    parser.add_argument("--kind", default="")
    parser.add_argument("--repo", default="")
    parser.set_defaults(func=command_list_intake)


def add_update_intake_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for commands that update raw intake status."""
    add_common(parser)
    parser.add_argument("intake_id")
    parser.add_argument("--status", required=True, choices=sorted(INTAKE_STATES))
    parser.add_argument("--actor", default="system")
    parser.set_defaults(func=command_update_intake)


def add_proposal_contract_arguments(parser: argparse.ArgumentParser) -> None:
    """Add proposed task contract arguments shared by planning commands."""
    parser.add_argument("--proposal-id", default="", help="Optional stable proposal id.")
    parser.add_argument("--task-id", required=True, help="Stable proposed task id.")
    parser.add_argument("--title", required=True, help="Human-readable proposed task title.")
    parser.add_argument("--repo", default="", help="Repository or component for the task.")
    parser.add_argument("--summary", default="", help="Short proposed task summary.")
    parser.add_argument("--next-action", default="", help="Immediate proposed task next action.")
    parser.add_argument("--role", default="", help="Role allowed to claim the promoted task.")
    parser.add_argument(
        "--write-scope",
        action="append",
        default=[],
        help="Repeatable file or directory expected to change.",
    )
    parser.add_argument(
        "--validation-check",
        action="append",
        default=[],
        help="Repeatable validation command or manual check.",
    )
    parser.add_argument(
        "--dependency",
        action="append",
        default=[],
        metavar="TASK[:DESCRIPTION]",
        help="Repeatable live task dependency for the proposed task.",
    )
    parser.add_argument("--authority", default="", help="Authority note for the assignee.")
    parser.add_argument(
        "--intervention-need",
        action="append",
        default=[],
        help="Repeatable human-intervention note.",
    )
    parser.add_argument(
        "--notebook-update",
        action="append",
        default=[],
        help="Repeatable notebook update note or config-relative path.",
    )
    parser.add_argument(
        "--notebook-path",
        action="append",
        default=[],
        help="Repeatable config-relative notebook path to include in task prompts.",
    )
    parser.add_argument(
        "--metadata-json",
        default="{}",
        help="JSON object for proposed task metadata.",
    )
    parser.add_argument("--actor", default="system", help="Actor recorded in audit history.")


def add_plan_task_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for the readable project-planning task command."""
    add_common(parser)
    add_proposal_contract_arguments(parser)
    parser.add_argument(
        "--intake-id",
        default="",
        help="Optional stable intake id for the raw planning record.",
    )
    parser.add_argument(
        "--kind",
        default="idea",
        choices=STRUCTURED_INTAKE_KINDS,
        help="Planning intake kind.",
    )
    parser.add_argument(
        "--source",
        default="agent-tracker plan task",
        help="Where the planning intake came from.",
    )
    parser.add_argument(
        "--intake-repo",
        default="",
        help="Repository or component for intake when different from --repo.",
    )
    parser.add_argument("--tag", action="append", default=[], help="Repeatable intake tag.")
    parser.add_argument(
        "--intake-metadata",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Repeatable intake metadata entry.",
    )
    parser.add_argument(
        "--intake-metadata-json",
        default="{}",
        help="JSON object for intake metadata.",
    )
    parser.add_argument("text", help="Raw planning request or note to preserve as intake.")
    parser.set_defaults(func=command_plan_task)


def add_promote_proposal_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for commands that promote a proposed task."""
    add_common(parser)
    parser.add_argument("proposal_id")
    parser.add_argument("--actor", default="system")
    parser.set_defaults(func=command_promote_proposal)


def add_list_proposals_arguments(parser: argparse.ArgumentParser) -> None:
    """Add arguments for commands that list proposed task contracts."""
    add_common(parser)
    parser.add_argument("--json", action="store_true")
    add_human_output_arguments(parser)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--status", default="")
    parser.add_argument("--intake-id", default="")
    parser.set_defaults(func=command_list_proposals)


def add_notebook_target_arguments(parser: argparse.ArgumentParser) -> None:
    """Add a conventional notebook target selector."""
    parser.add_argument(
        "target",
        choices=["project", "repo", "path"],
        help="Notebook target: project, repo, or path.",
    )
    parser.add_argument(
        "name",
        nargs="?",
        default="",
        help=("Repo name for target repo, or a notebooks/ path for target path. Omit for project."),
    )


def _notebook_path_arg(args: argparse.Namespace) -> str:
    """Return the notebook path selected by CLI target arguments."""
    if args.target == "project":
        if args.name:
            raise ValueError("project notebook target does not take a name")
        return "notebooks/project.md"
    if args.target == "repo":
        repo = _notebook_repo_name_arg(args.name)
        return f"notebooks/repos/{repo}.md"
    path = str(args.name or "").strip()
    if not path:
        raise ValueError("path notebook target requires a notebooks/ path")
    return path


def _notebook_append_args(args: argparse.Namespace) -> tuple[str, str]:
    """Return notebook path and append text from compact target arguments."""
    target = str(args.target)
    name = str(getattr(args, "name", "") or "").strip()
    text = str(getattr(args, "text", "") or "").strip()
    if target == "project":
        if text:
            raise ValueError("project notebook append takes only the note text")
        return "notebooks/project.md", name
    if not text:
        raise ValueError(f"{target} notebook append requires a target name and note text")
    if not name:
        raise ValueError(f"{target} notebook append requires a target name")
    if target == "repo":
        return f"notebooks/repos/{_notebook_repo_name_arg(name)}.md", text
    if target == "path":
        return name, text
    raise ValueError(f"unknown notebook target: {target}")


def _notebook_repo_name_arg(value: str) -> str:
    """Return a safe conventional repo notebook stem."""
    repo = str(value or "").strip()
    if not repo:
        raise ValueError("repo notebook target requires a repo name")
    requested = Path(repo)
    if repo.startswith("~") or requested.is_absolute() or len(requested.parts) != 1:
        raise ValueError("repo notebook target must be a simple repo name")
    if repo in {".", ".."}:
        raise ValueError("repo notebook target must be a simple repo name")
    return repo


intake_typer_app = typer.Typer(
    help="Record, list, and update raw project intake.",
    context_settings={"help_option_names": ["-h", "--help"]},
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    add_completion=False,
)


@intake_typer_app.callback()
def _typer_intake_callback(
    ctx: typer.Context,
    config: str = typer.Option(
        "",
        "--config",
        help=f"Project config JSON path. Defaults to ${PROJECT_CONFIG_ENV_VAR}.",
    ),
    db: str = typer.Option(
        "",
        "--db",
        help=f"Override SQLite DB path. Defaults to ${PROJECT_DB_ENV_VAR}.",
    ),
    no_color: bool = typer.Option(
        False,
        "--no-color",
        help="Disable ANSI colour in human output.",
    ),
) -> None:
    """Share common options with grouped intake subcommands."""
    ctx.obj = {"config": config, "db": db, "no_color": no_color}


def _typer_common_value(ctx: typer.Context, value: str, key: str) -> str:
    """Return a leaf option value, falling back to a Typer group option."""
    if value:
        return value
    if isinstance(ctx.obj, dict):
        return str(ctx.obj.get(key) or "")
    return ""


def _typer_common_bool(ctx: typer.Context, value: bool, key: str) -> bool:
    """Return a leaf boolean option value, falling back to a Typer group option."""
    if value:
        return value
    if isinstance(ctx.obj, dict):
        return bool(ctx.obj.get(key))
    return False


@intake_typer_app.command("record")
def _typer_record_intake(
    ctx: typer.Context,
    text: str = typer.Argument(..., help="Intake text."),
    config: str = typer.Option("", "--config"),
    db: str = typer.Option("", "--db"),
    id_: str = typer.Option("", "--id"),
    kind: str = typer.Option(
        "idea", "--kind", help="Intake kind, such as idea, feature, check, or note."
    ),
    source: str = typer.Option(
        "", "--source", help="Where the intake came from, such as user, thread, or review."
    ),
    repo: str = typer.Option("", "--repo", help="Repository or component this intake concerns."),
    tag: list[str] | None = typer.Option(None, "--tag", help="Repeatable triage tag."),
    metadata: list[str] | None = typer.Option(
        None,
        "--metadata",
        help="Repeatable structured metadata entry as KEY=VALUE.",
    ),
    metadata_json: str = typer.Option(
        "{}", "--metadata-json", help="JSON object for structured metadata."
    ),
    actor: str = typer.Option("system", "--actor"),
) -> None:
    """Record raw project intake without creating a task."""
    args = argparse.Namespace(
        config=_typer_common_value(ctx, config, "config"),
        db=_typer_common_value(ctx, db, "db"),
        text=text,
        id=id_,
        kind=kind,
        source=source,
        repo=repo,
        tag=tag or [],
        metadata=metadata or [],
        metadata_json=metadata_json,
        actor=actor,
    )
    code = command_record_intake(args)
    if code:
        raise typer.Exit(code)


@intake_typer_app.command("capture")
def _typer_capture_intake(
    ctx: typer.Context,
    text: str = typer.Argument(..., help="Raw intake text to preserve exactly."),
    config: str = typer.Option("", "--config"),
    db: str = typer.Option("", "--db"),
    id_: str = typer.Option("", "--id"),
    kind: str = typer.Option(
        ...,
        "--kind",
        help=f"Required intake kind: {', '.join(STRUCTURED_INTAKE_KINDS)}.",
    ),
    source: str = typer.Option(
        ...,
        "--source",
        help="Required source, such as user, thread URL, review, or agent id.",
    ),
    repo: str = typer.Option(
        ...,
        "--repo",
        help="Required repository or component this intake concerns.",
    ),
    tag: list[str] | None = typer.Option(None, "--tag", help="Repeatable triage tag."),
    metadata: list[str] | None = typer.Option(
        None,
        "--metadata",
        help="Repeatable structured metadata entry as KEY=VALUE.",
    ),
    metadata_json: str = typer.Option(
        "{}", "--metadata-json", help="JSON object for structured metadata."
    ),
    actor: str = typer.Option("system", "--actor"),
) -> None:
    """Capture structured raw intake without creating a task."""
    args = argparse.Namespace(
        config=_typer_common_value(ctx, config, "config"),
        db=_typer_common_value(ctx, db, "db"),
        text=text,
        id=id_,
        kind=kind,
        source=source,
        repo=repo,
        tag=tag or [],
        metadata=metadata or [],
        metadata_json=metadata_json,
        actor=actor,
    )
    code = command_capture_intake(args)
    if code:
        raise typer.Exit(code)


@intake_typer_app.command("list")
def _typer_list_intake(
    ctx: typer.Context,
    config: str = typer.Option("", "--config"),
    db: str = typer.Option("", "--db"),
    json_output: bool = typer.Option(False, "--json", help="Print JSON."),
    no_color: bool = typer.Option(False, "--no-color", help="Disable ANSI colour."),
    limit: int = typer.Option(0, "--limit"),
    status: str = typer.Option("", "--status"),
    kind: str = typer.Option("", "--kind"),
    repo: str = typer.Option("", "--repo"),
) -> None:
    """List raw project intake."""
    args = argparse.Namespace(
        config=_typer_common_value(ctx, config, "config"),
        db=_typer_common_value(ctx, db, "db"),
        json=json_output,
        no_color=_typer_common_bool(ctx, no_color, "no_color"),
        limit=limit,
        status=status,
        kind=kind,
        repo=repo,
    )
    code = command_list_intake(args)
    if code:
        raise typer.Exit(code)


@intake_typer_app.command("update")
def _typer_update_intake(
    ctx: typer.Context,
    intake_id: str = typer.Argument(..., help="Intake record id."),
    config: str = typer.Option("", "--config"),
    db: str = typer.Option("", "--db"),
    status: str = typer.Option(..., "--status", help="New intake status."),
    actor: str = typer.Option("system", "--actor"),
) -> None:
    """Update raw intake status after triage or closeout."""
    args = argparse.Namespace(
        config=_typer_common_value(ctx, config, "config"),
        db=_typer_common_value(ctx, db, "db"),
        intake_id=intake_id,
        status=status,
        actor=actor,
    )
    code = command_update_intake(args)
    if code:
        raise typer.Exit(code)


def run_intake_typer(argv: list[str]) -> int:
    """Run the grouped Typer intake command."""
    command = typer.main.get_command(intake_typer_app)
    try:
        result = command.main(
            args=argv,
            prog_name="agent-tracker intake",
            standalone_mode=False,
        )
    except (click.exceptions.Exit, typer.Exit) as exc:
        return int(exc.exit_code or 0)
    except click.ClickException as exc:
        exc.show()
        return int(exc.exit_code)
    except Exception as exc:
        exit_code = _show_typer_click_exception(exc)
        if exit_code is not None:
            return exit_code
        raise
    return int(result or 0)


def _show_typer_click_exception(exc: Exception) -> int | None:
    """Show a Typer-vendored Click usage exception and return its exit code."""
    if not type(exc).__module__.startswith("typer._click."):
        return None
    show = getattr(exc, "show", None)
    exit_code = getattr(exc, "exit_code", None)
    if not callable(show) or not isinstance(exit_code, int):
        return None
    show()
    return int(exit_code)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    init_project = sub.add_parser(
        "init-project",
        help="Create a plugin-free tracker project layout.",
    )
    init_project.add_argument("path", help="Directory where project.json and tasks.json go.")
    init_project.add_argument("--project-id", default="")
    init_project.add_argument("--name", default="")
    init_project.add_argument("--task-id", default="first-task")
    init_project.add_argument("--task-title", default="Write the first task")
    init_project.add_argument(
        "--canonical-config",
        action="store_true",
        help="Write absolute canonical config/state roots for copied-worktree safety.",
    )
    init_project.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing project.json and tasks.json.",
    )
    init_project.add_argument(
        "--no-gitignore",
        action="store_true",
        help="Do not add runtime paths to a .gitignore in the project directory.",
    )
    init_project.set_defaults(func=command_init_project)

    init = sub.add_parser("init", help="Initialize project database.")
    add_common(init)
    init.set_defaults(func=command_init)

    import_cmd = sub.add_parser("import", help="Import configured tasks.")
    add_common(import_cmd)
    import_cmd.add_argument(
        "--reconcile-runtime-state",
        action="store_true",
        help=(
            "Apply imported statuses and removals to runtime state. Without this, "
            "import updates definitions and dependencies while preserving existing "
            "runtime task status."
        ),
    )
    import_cmd.set_defaults(func=command_import)

    status = sub.add_parser("status", help="Show project status.")
    add_common(status)
    status.add_argument("--json", action="store_true")
    add_human_output_arguments(status)
    status.add_argument("--recover-stale-leases", action="store_true")
    status.set_defaults(func=command_status)

    overview = sub.add_parser("overview", help="Show grouped project overview.")
    add_common(overview)
    overview_mode = overview.add_mutually_exclusive_group()
    overview_mode.add_argument("--json", action="store_true")
    overview_mode.add_argument(
        "--plain",
        action="store_true",
        help="Print grep-friendly line-oriented text.",
    )
    overview_mode.add_argument(
        "--wide",
        action="store_true",
        help="Print a width-aware human summary with targeted context.",
    )
    overview.add_argument("--recover-stale-leases", action="store_true")
    add_human_output_arguments(overview)
    overview.add_argument(
        "--limit",
        type=int,
        default=5,
        help="Maximum items to show per group; use 0 for all.",
    )
    overview.set_defaults(func=command_overview)

    next_cmd = sub.add_parser("next", help="Show ready tasks.")
    add_common(next_cmd)
    next_cmd.add_argument("--json", action="store_true")
    add_human_output_arguments(next_cmd)
    next_cmd.add_argument("--limit", type=int, default=3)
    next_cmd.add_argument("--repo", default="")
    next_cmd.add_argument("--role", default="")
    next_cmd.add_argument("--recover-stale-leases", action="store_true")
    next_cmd.set_defaults(func=command_next)

    task = sub.add_parser("task", help="Show one task prompt/context.")
    add_common(task)
    task.add_argument("task_id")
    task.add_argument("--json", action="store_true")
    task.add_argument("--markdown", action="store_true")
    task.add_argument("--recover-stale-leases", action="store_true")
    task.set_defaults(func=command_task)

    show = sub.add_parser("show", help="Show full human detail for one task.")
    add_common(show)
    show.add_argument("task_id")
    show.add_argument("--json", action="store_true")
    add_human_output_arguments(show)
    show.add_argument("--recover-stale-leases", action="store_true")
    show.set_defaults(func=command_show)

    claim = sub.add_parser("claim", help="Claim a ready task.")
    add_common(claim)
    claim.add_argument("--agent", required=True)
    claim.add_argument("--task-id", default="")
    claim.add_argument("--repo", default="")
    claim.add_argument("--role", default="")
    claim.add_argument("--lease-seconds", type=int, default=3600)
    claim.set_defaults(func=command_claim)

    heartbeat = sub.add_parser("heartbeat", help="Extend a task lease.")
    add_common(heartbeat)
    heartbeat.add_argument("task_id")
    heartbeat.add_argument("--lease-token", required=True)
    heartbeat.add_argument("--agent", default="")
    heartbeat.add_argument("--lease-seconds", type=int, default=3600)
    heartbeat.set_defaults(func=command_heartbeat)

    release = sub.add_parser(
        "release",
        aliases=["release-lease"],
        help="Return active owned work to pending; not for finished handoffs.",
        description=(
            "Return active owned work to pending. Use this when stopping early, "
            "switching scope, or handing untouched work back to the queue. "
            "Finished work waiting on review, PR, merge, or integration belongs "
            "in submit-review or await-integration. Use fail only for terminal "
            "failure."
        ),
    )
    add_common(release)
    release.add_argument("task_id")
    release.add_argument("--lease-token", required=True)
    release.add_argument("--agent", default="")
    release.add_argument(
        "--reason",
        required=True,
        help="Audited reason for returning this active lease to pending.",
    )
    release.add_argument(
        "--status",
        choices=["pending"],
        default="pending",
        help="Release target status; only pending is supported.",
    )
    release.add_argument("--json", action="store_true")
    release.set_defaults(func=command_release)

    complete = sub.add_parser("complete", help="Complete a task.")
    add_common(complete)
    complete.add_argument("task_id")
    complete.add_argument("--lease-token", required=True)
    complete.add_argument("--agent", default="")
    complete.add_argument("--evidence", action="append", default=[])
    complete.add_argument(
        "--direct-merge",
        action="store_true",
        help="Apply an explicit direct-merge completion override when task metadata allows it.",
    )
    complete.set_defaults(func=command_complete)

    record_evidence = sub.add_parser(
        "record-evidence",
        help="Record an evidence URI for a task without changing task state.",
    )
    add_common(record_evidence)
    record_evidence.add_argument("task_id")
    record_evidence.add_argument("uri")
    record_evidence.add_argument("--actor", default="system")
    record_evidence.add_argument("--json", action="store_true")
    record_evidence.set_defaults(func=command_record_evidence)

    check_completion = sub.add_parser(
        "check-completion-integrity",
        help=(
            "Check completed tasks for evidence that no longer satisfies policy "
            "or points at untracked, ignored, or unstaged files."
        ),
    )
    add_common(check_completion)
    check_completion.add_argument("--json", action="store_true")
    check_completion.set_defaults(func=command_check_completion_integrity)

    check_follower = sub.add_parser(
        "check-follower",
        help="Check tracker leader/follower authority and follower snapshot consistency.",
    )
    add_common(check_follower)
    check_follower.add_argument(
        "--leader-json",
        default="",
        help="Optional leader check/status JSON file to compare with, or '-' for stdin.",
    )
    check_follower.add_argument("--json", action="store_true")
    check_follower.set_defaults(func=command_check_follower)

    submit_review = sub.add_parser(
        "submit-review",
        help="Mark finished leased work awaiting review; clears the lease.",
        description=(
            "Move finished leased work to awaiting_review and clear the lease. "
            "Use this instead of release when implementation is ready for review "
            "but should not unblock dependents yet."
        ),
    )
    add_common(submit_review)
    submit_review.add_argument("task_id")
    submit_review.add_argument("--lease-token", required=True)
    submit_review.add_argument("--agent", default="")
    submit_review.add_argument("--evidence", action="append", default=[])
    submit_review.set_defaults(func=command_submit_review)

    await_integration = sub.add_parser(
        "await-integration",
        help="Mark finished leased work awaiting PR, merge, or integration.",
        description=(
            "Move finished leased work to an integration wait state and clear the "
            "lease. Use this instead of release when work is complete but a PR, "
            "merge, deployment, or other integration step is still pending."
        ),
    )
    add_common(await_integration)
    await_integration.add_argument("task_id")
    await_integration.add_argument("--lease-token", required=True)
    await_integration.add_argument("--agent", default="")
    await_integration.add_argument(
        "--status",
        choices=sorted(INTEGRATION_STATES),
        default="awaiting_integration",
    )
    await_integration.add_argument("--evidence", action="append", default=[])
    await_integration.set_defaults(func=command_await_integration)

    resolve_review = sub.add_parser(
        "resolve-review",
        help="Resolve a task waiting for review.",
    )
    add_common(resolve_review)
    resolve_review.add_argument("task_id")
    resolve_review.add_argument("--agent", required=True)
    resolve_review.add_argument("--status", choices=["done", "failed"], default="done")
    resolve_review.add_argument("--reason", default="")
    resolve_review.add_argument("--evidence", action="append", default=[])
    resolve_review.add_argument(
        "--direct-merge",
        action="store_true",
        help="Apply an explicit direct-merge completion override when task metadata allows it.",
    )
    resolve_review.set_defaults(func=command_resolve_review)

    resolve_integration = sub.add_parser(
        "resolve-integration",
        help="Resolve a task waiting for integration.",
    )
    add_common(resolve_integration)
    resolve_integration.add_argument("task_id")
    resolve_integration.add_argument("--agent", required=True)
    resolve_integration.add_argument("--status", choices=["done", "failed"], default="done")
    resolve_integration.add_argument("--reason", default="")
    resolve_integration.add_argument("--evidence", action="append", default=[])
    resolve_integration.add_argument(
        "--direct-merge",
        action="store_true",
        help="Apply an explicit direct-merge completion override when task metadata allows it.",
    )
    resolve_integration.set_defaults(func=command_resolve_integration)

    fail = sub.add_parser(
        "fail",
        help="Terminally fail a leased task with an actionable reason.",
        description=(
            "Terminally fail a leased task with an actionable reason. Do not use "
            "this to pause work, switch scope, return work to pending, or wait for "
            "review/integration."
        ),
    )
    add_common(fail)
    fail.add_argument("task_id")
    fail.add_argument("--lease-token", required=True)
    fail.add_argument("--agent", default="")
    fail.add_argument(
        "--reason",
        required=True,
        help="Actionable terminal failure reason.",
    )
    fail.set_defaults(func=command_fail)

    event = sub.add_parser("ingest-event", help="Ingest one event JSON file.")
    add_common(event)
    event.add_argument("event_json")
    event.add_argument("--actor", default="system")
    event.set_defaults(func=command_ingest_event)

    spool = sub.add_parser("ingest-spool", help="Ingest configured spool JSON files.")
    add_common(spool)
    spool.add_argument("--actor", default="system")
    spool.set_defaults(func=command_ingest_spool)

    pull_spool = sub.add_parser(
        "pull-spool",
        help="Copy complete remote spool JSON files into the configured local inbox.",
    )
    add_common(pull_spool)
    pull_spool.add_argument("--dry-run", action="store_true")
    pull_spool.set_defaults(func=command_pull_spool)

    process_task_ingest = sub.add_parser(
        "process-task-ingest",
        help="Process task-ingest command request files.",
    )
    add_common(process_task_ingest)
    process_task_ingest.add_argument("--actor", default="task-ingest")
    process_task_ingest.add_argument("--limit", type=int, default=0)
    process_task_ingest.add_argument("--json", action="store_true")
    process_task_ingest.set_defaults(func=command_process_task_ingest)

    remote_operation = sub.add_parser(
        "remote-operation",
        help="Apply one remote tracker operation request from stdin on the leader.",
    )
    add_common(remote_operation)
    remote_operation.add_argument("--json", action="store_true")
    remote_operation.set_defaults(func=command_remote_operation)

    remote_ssh = sub.add_parser(
        "remote-ssh",
        help="Call a remote tracker leader over SSH with a JSON operation envelope.",
    )
    remote_ssh.add_argument("--config", default="")
    remote_ssh.add_argument("--project-id", default="")
    remote_ssh.add_argument("--host", required=True)
    remote_ssh.add_argument("--username", default="")
    remote_ssh.add_argument("--port", type=int, default=0)
    remote_ssh.add_argument("--known-hosts", default="")
    remote_ssh.add_argument("--client-key", action="append", default=[])
    remote_ssh.add_argument("--remote-path", required=True)
    remote_ssh.add_argument("--remote-config", required=True)
    remote_ssh.add_argument("--remote-command", default="agent-tracker")
    remote_ssh.add_argument("--operation", required=True)
    remote_ssh.add_argument("--payload-json", default="{}")
    remote_ssh.add_argument("--request-id", default="")
    remote_ssh.add_argument("--idempotency-key", default="")
    remote_ssh.add_argument("--actor", required=True)
    remote_ssh.add_argument("--role", default="")
    remote_ssh.add_argument("--timeout-seconds", type=int, default=30)
    remote_ssh.set_defaults(func=command_remote_ssh)

    list_workspaces = sub.add_parser(
        "list-workspaces",
        help="List configured local and remote worker workspaces.",
    )
    add_common(list_workspaces)
    list_workspaces.add_argument("--json", action="store_true")
    list_workspaces.set_defaults(func=command_list_workspaces)

    launch_worker = sub.add_parser(
        "launch-worker",
        help="Prepare or run a one-shot local worker in a configured workspace.",
    )
    add_common(launch_worker)
    launch_worker.add_argument("--workspace", required=True)
    launch_worker.add_argument("--task-id", default="")
    launch_worker.add_argument("--prompt", default="")
    launch_worker.add_argument("--prompt-file", default="")
    launch_worker.add_argument("--agent", default="")
    launch_worker.add_argument("--role", default="")
    launch_worker.add_argument("--lease-seconds", type=int, default=3600)
    launch_worker.add_argument("--claim-task", action="store_true")
    launch_worker.add_argument("--markdown", dest="markdown", action="store_true", default=True)
    launch_worker.add_argument("--no-markdown", dest="markdown", action="store_false")
    launch_worker.add_argument("--execute", action="store_true")
    launch_worker.add_argument("--dry-run", action="store_true")
    launch_worker.add_argument("--timeout-seconds", type=int, default=0)
    launch_worker.add_argument(
        "--branch", default="", help="Assigned task branch for worker context."
    )
    launch_worker.add_argument("--base-ref", default="", help="Base ref for worker context.")
    launch_worker.add_argument(
        "--worktree-path",
        default="",
        help="Assigned non-canonical worktree path for worker context.",
    )
    launch_worker.add_argument("--command-string", default="")
    launch_worker.add_argument("--command", nargs=argparse.REMAINDER, default=[])
    launch_worker.add_argument("--json", action="store_true")
    launch_worker.set_defaults(func=command_launch_worker)

    record_intervention = sub.add_parser(
        "record-intervention",
        help="Record durable human intervention state without notifying anyone.",
    )
    add_common(record_intervention)
    record_intervention.add_argument("--id", default="")
    record_intervention.add_argument("--task-id", default="")
    record_intervention.add_argument(
        "--reason",
        required=True,
        choices=sorted(INTERVENTION_REASONS),
    )
    record_intervention.add_argument("--metadata-json", default="{}")
    record_intervention.add_argument("--actor", default="system")
    record_intervention.add_argument("summary")
    record_intervention.set_defaults(func=command_record_intervention)

    list_interventions = sub.add_parser(
        "list-interventions",
        help="List durable human intervention state.",
    )
    add_common(list_interventions)
    list_interventions.add_argument("--json", action="store_true")
    list_interventions.add_argument("--limit", type=int, default=0)
    list_interventions.add_argument("--status", choices=sorted(INTERVENTION_STATES), default="")
    list_interventions.add_argument("--reason", choices=sorted(INTERVENTION_REASONS), default="")
    list_interventions.add_argument("--task-id", default="")
    list_interventions.set_defaults(func=command_list_interventions)

    resolve_intervention = sub.add_parser(
        "resolve-intervention",
        help="Resolve an intervention with evidence or a reason.",
    )
    add_common(resolve_intervention)
    resolve_intervention.add_argument("intervention_id")
    resolve_intervention.add_argument("--reason", default="")
    resolve_intervention.add_argument("--evidence", action="append", default=[])
    resolve_intervention.add_argument("--actor", default="system")
    resolve_intervention.set_defaults(func=command_resolve_intervention)

    check_pr_notification_setup = sub.add_parser(
        "check-pr-notification-setup",
        help="Diagnose whether open interventions can be notified through a PR.",
    )
    add_common(check_pr_notification_setup)
    check_pr_notification_setup.add_argument("--workspace", default="")
    check_pr_notification_setup.add_argument("--repo-path", default="")
    check_pr_notification_setup.add_argument("--remote", default="origin")
    check_pr_notification_setup.add_argument("--timeout-seconds", type=int, default=5)
    check_pr_notification_setup.add_argument("--json", action="store_true")
    check_pr_notification_setup.set_defaults(func=command_check_pr_notification_setup)

    export_pr_notifications = sub.add_parser(
        "export-pr-notifications",
        help="Export open interventions as PR notifications or prepared payloads.",
    )
    add_common(export_pr_notifications)
    export_pr_notifications.add_argument("--workspace", default="")
    export_pr_notifications.add_argument("--repo-path", default="")
    export_pr_notifications.add_argument("--remote", default="origin")
    export_pr_notifications.add_argument("--timeout-seconds", type=int, default=5)
    export_pr_notifications.add_argument("--prepared-payload-path", default="")
    export_pr_notifications.add_argument("--dry-run", action="store_true")
    export_pr_notifications.add_argument("--actor", default="system")
    export_pr_notifications.add_argument("--json", action="store_true")
    export_pr_notifications.set_defaults(func=command_export_pr_notifications)

    record_intake = sub.add_parser(
        "record-intake",
        help="Record raw project intake without creating a task.",
    )
    add_record_intake_arguments(record_intake)

    capture_intake = sub.add_parser(
        "capture-intake",
        help="Guided raw intake capture with explicit kind, source, and repo.",
    )
    add_capture_intake_arguments(capture_intake)

    list_intake = sub.add_parser("list-intake", help="List raw project intake.")
    add_list_intake_arguments(list_intake)

    update_intake = sub.add_parser(
        "update-intake",
        help="Update raw intake status after triage or closeout.",
    )
    add_update_intake_arguments(update_intake)

    intake = sub.add_parser("intake", help="Record, list, and update raw project intake.")
    intake_sub = intake.add_subparsers(dest="intake_command", required=True)
    intake_record = intake_sub.add_parser(
        "record",
        help="Record raw project intake without creating a task.",
    )
    add_record_intake_arguments(intake_record)
    intake_capture = intake_sub.add_parser(
        "capture",
        help="Guided raw intake capture with explicit kind, source, and repo.",
    )
    add_capture_intake_arguments(intake_capture)
    intake_list = intake_sub.add_parser("list", help="List raw project intake.")
    add_list_intake_arguments(intake_list)
    intake_update = intake_sub.add_parser(
        "update",
        help="Update raw intake status after triage or closeout.",
    )
    add_update_intake_arguments(intake_update)

    propose_task = sub.add_parser(
        "propose-task",
        help="Create a proposed task contract from an intake record.",
    )
    add_common(propose_task)
    propose_task.add_argument("intake_id")
    add_proposal_contract_arguments(propose_task)
    propose_task.set_defaults(func=command_propose_task)

    promote_proposal = sub.add_parser(
        "promote-proposal",
        help="Promote a proposed task into live queue state.",
    )
    add_promote_proposal_arguments(promote_proposal)

    update_proposal = sub.add_parser(
        "update-proposal",
        help="Update a proposed task contract before promotion.",
    )
    add_common(update_proposal)
    update_proposal.add_argument("proposal_id")
    update_proposal.add_argument("--task-id", default=None)
    update_proposal.add_argument("--title", default=None)
    update_proposal.add_argument("--repo", default=None)
    update_proposal.add_argument("--summary", default=None)
    update_proposal.add_argument("--next-action", default=None)
    update_proposal.add_argument("--role", default=None)
    update_proposal.add_argument("--write-scope", action="append", default=None)
    update_proposal.add_argument("--validation-check", action="append", default=None)
    update_proposal.add_argument("--dependency", action="append", default=None)
    update_proposal.add_argument("--authority", default=None)
    update_proposal.add_argument("--notebook-path", action="append", default=None)
    update_proposal.add_argument("--metadata-json", default=None)
    update_proposal.add_argument("--actor", default="system")
    update_proposal.set_defaults(func=command_update_proposal)

    withdraw_proposal = sub.add_parser(
        "withdraw-proposal",
        help="Withdraw a proposed task contract before promotion.",
    )
    add_common(withdraw_proposal)
    withdraw_proposal.add_argument("proposal_id")
    withdraw_proposal.add_argument("--actor", default="system")
    withdraw_proposal.set_defaults(func=command_withdraw_proposal)

    list_proposals = sub.add_parser("list-proposals", help="List proposed task contracts.")
    add_list_proposals_arguments(list_proposals)

    plan = sub.add_parser(
        "plan",
        help="Readable project planning commands for proposed tasks.",
    )
    plan_sub = plan.add_subparsers(dest="plan_command", required=True)
    plan_task = plan_sub.add_parser(
        "task",
        help="Capture planning intake and create a proposed task contract.",
    )
    add_plan_task_arguments(plan_task)
    plan_list = plan_sub.add_parser("list", help="List proposed task contracts.")
    add_list_proposals_arguments(plan_list)
    plan_promote = plan_sub.add_parser(
        "promote",
        help="Promote a proposed task into live queue state.",
    )
    add_promote_proposal_arguments(plan_promote)

    notebook = sub.add_parser(
        "notebook",
        aliases=["notebooks"],
        help="List, show, and append project or repo notebooks.",
    )
    notebook_sub = notebook.add_subparsers(dest="notebook_command", required=True)
    notebook_list = notebook_sub.add_parser("list", help="List discovered notebooks.")
    add_common(notebook_list)
    notebook_list.add_argument("--json", action="store_true")
    notebook_list.set_defaults(func=command_notebook_list)
    notebook_show = notebook_sub.add_parser("show", help="Print one notebook.")
    add_common(notebook_show)
    add_notebook_target_arguments(notebook_show)
    notebook_show.set_defaults(func=command_notebook_show)
    notebook_append = notebook_sub.add_parser("append", help="Append a note to one notebook.")
    add_common(notebook_append)
    add_notebook_target_arguments(notebook_append)
    notebook_append.add_argument(
        "text",
        nargs="?",
        default="",
        help="Markdown note text to append.",
    )
    notebook_append.add_argument("--actor", default="system")
    notebook_append.set_defaults(func=command_notebook_append)

    export = sub.add_parser("export", help="Export project audit snapshot.")
    add_common(export)
    export.set_defaults(func=command_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI."""
    try:
        raw_args = list(sys.argv[1:] if argv is None else argv)
        if raw_args and raw_args[0] == "intake":
            return run_intake_typer(raw_args[1:])
        args = build_parser().parse_args(raw_args)
        return args.func(args)
    except (
        FileNotFoundError,
        ImportError,
        json.JSONDecodeError,
        KeyError,
        sqlite3.Error,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
