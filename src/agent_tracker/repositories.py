"""Repository protocols for coordinator persistence boundaries."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from agent_tracker.config import ProjectConfig
from agent_tracker.models import (
    Claim,
    DependencyRecord,
    EventRecord,
    IntakeRecord,
    InterventionRecord,
    NotificationDeliveryRecord,
    ProposedTaskRecord,
    TaskRecord,
    TaskState,
)

if TYPE_CHECKING:
    from agent_tracker.db import TaskIngestIdempotencyRecord


class CoordinatorRepository(Protocol):
    """Domain persistence operations used by :class:`agent_tracker.service.Coordinator`.

    SQLite transaction and migration helpers intentionally stay out of this
    protocol; ``Store`` remains the production implementation for those
    persistence-specific guarantees.
    """

    path: Path

    def upsert_project(self, config: ProjectConfig) -> None:
        """Create or update project metadata."""

    def import_tasks(
        self,
        config: ProjectConfig,
        tasks: list[TaskRecord],
        dependencies: list[DependencyRecord],
        *,
        reconcile_runtime_state: bool = False,
    ) -> None:
        """Import project task definitions."""

    def task_states(
        self,
        project_id: str,
        *,
        recover_stale_leases: bool = False,
    ) -> list[TaskState]:
        """Return evaluated task states."""

    def get_task_state(
        self,
        project_id: str,
        task_id: str,
        *,
        recover_stale_leases: bool = False,
    ) -> TaskState:
        """Return one evaluated task state."""

    def claim_task(
        self,
        project_id: str,
        *,
        agent_id: str,
        task_id: str = "",
        repo: str = "",
        role: str = "",
        lease_seconds: int = 3600,
    ) -> Claim:
        """Claim a ready task."""

    def heartbeat(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        lease_seconds: int = 3600,
        agent_id: str = "",
    ) -> Claim:
        """Extend a task lease."""

    def complete_task(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        evidence: list[str] | None = None,
        agent_id: str = "",
        direct_merge: bool = False,
    ) -> None:
        """Mark a leased task done."""

    def fail_task(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        reason: str,
        agent_id: str = "",
    ) -> None:
        """Mark a leased task failed."""

    def release_task(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        reason: str,
        agent_id: str = "",
        status: str = "pending",
    ) -> dict[str, str]:
        """Release a leased task back to the queue."""

    def submit_review_task(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        evidence: list[str] | None = None,
        agent_id: str = "",
    ) -> None:
        """Move a leased task to review."""

    def await_integration_task(
        self,
        project_id: str,
        task_id: str,
        *,
        lease_token: str,
        status: str = "awaiting_integration",
        evidence: list[str] | None = None,
        agent_id: str = "",
    ) -> None:
        """Move a leased task to an integration wait state."""

    def resolve_review_task(
        self,
        project_id: str,
        task_id: str,
        *,
        status: str = "done",
        evidence: list[str] | None = None,
        agent_id: str = "",
        reason: str = "",
        direct_merge: bool = False,
    ) -> None:
        """Resolve a review-waiting task."""

    def resolve_integration_task(
        self,
        project_id: str,
        task_id: str,
        *,
        status: str = "done",
        evidence: list[str] | None = None,
        agent_id: str = "",
        reason: str = "",
        direct_merge: bool = False,
    ) -> None:
        """Resolve an integration-waiting task."""

    def record_event(
        self,
        project_id: str,
        event: EventRecord,
        *,
        actor: str = "system",
    ) -> bool:
        """Record an event idempotently."""

    def record_intake(
        self,
        project_id: str,
        intake: IntakeRecord,
        *,
        actor: str = "system",
    ) -> IntakeRecord:
        """Record a raw intake item."""

    def intake_records(
        self,
        project_id: str,
        *,
        status: str = "",
        kind: str = "",
        repo: str = "",
        limit: int = 0,
    ) -> list[IntakeRecord]:
        """Return raw intake records."""

    def update_intake_status(
        self,
        project_id: str,
        intake_id: str,
        status: str,
        *,
        actor: str = "system",
    ) -> IntakeRecord:
        """Update an intake record status."""

    def record_proposed_task(
        self,
        project_id: str,
        proposal: ProposedTaskRecord,
        *,
        actor: str = "system",
    ) -> ProposedTaskRecord:
        """Record a proposed task contract."""

    def record_planned_task(
        self,
        project_id: str,
        intake: IntakeRecord,
        proposal: ProposedTaskRecord,
        *,
        actor: str = "system",
    ) -> ProposedTaskRecord:
        """Atomically record planning intake and its proposed task contract."""

    def proposed_task_records(
        self,
        project_id: str,
        *,
        status: str = "",
        intake_id: str = "",
        limit: int = 0,
    ) -> list[ProposedTaskRecord]:
        """Return proposed task records."""

    def proposed_task_record(
        self,
        project_id: str,
        proposal_id: str,
    ) -> ProposedTaskRecord | None:
        """Return one proposed task record."""

    def update_proposed_task(
        self,
        project_id: str,
        proposal_id: str,
        proposal: ProposedTaskRecord,
        *,
        actor: str = "system",
    ) -> ProposedTaskRecord:
        """Update a proposed task contract."""

    def promote_proposed_task(
        self,
        project_id: str,
        proposal_id: str,
        *,
        actor: str = "system",
    ) -> ProposedTaskRecord:
        """Promote a proposed task into live task state."""

    def withdraw_proposed_task(
        self,
        project_id: str,
        proposal_id: str,
        *,
        actor: str = "system",
    ) -> ProposedTaskRecord:
        """Withdraw a proposed task contract."""

    def record_intervention(
        self,
        project_id: str,
        intervention: InterventionRecord,
        *,
        actor: str = "system",
    ) -> InterventionRecord:
        """Record an unresolved human intervention need."""

    def intervention_records(
        self,
        project_id: str,
        *,
        status: str = "",
        reason: str = "",
        task_id: str = "",
        limit: int = 0,
    ) -> list[InterventionRecord]:
        """Return durable intervention records."""

    def resolve_intervention(
        self,
        project_id: str,
        intervention_id: str,
        *,
        resolution: str = "",
        evidence: list[str] | None = None,
        actor: str = "system",
    ) -> InterventionRecord:
        """Resolve one intervention."""

    def notification_delivery(
        self,
        project_id: str,
        target_key: str,
        *,
        channel: str = "pull_request_comment",
    ) -> NotificationDeliveryRecord | None:
        """Return one notification delivery record."""

    def upsert_notification_delivery(
        self,
        project_id: str,
        *,
        target_key: str,
        channel: str,
        target: dict[str, Any],
        payload_hash: str,
        status: str,
        comment_id: str = "",
        last_posted_at: str = "",
        metadata: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> NotificationDeliveryRecord:
        """Create or update durable notification delivery state."""

    def begin_task_ingest_idempotency(
        self,
        project_id: str,
        idempotency_key: str,
        *,
        request_digest: str,
        response: dict[str, Any],
        actor: str = "task-ingest",
    ) -> TaskIngestIdempotencyRecord | None:
        """Reserve an idempotency key before a task-ingest mutation."""

    def finish_task_ingest_idempotency(
        self,
        project_id: str,
        idempotency_key: str,
        *,
        request_digest: str,
        response: dict[str, Any],
        actor: str = "task-ingest",
    ) -> TaskIngestIdempotencyRecord:
        """Persist the final response for a task-ingest mutation."""

    def discard_task_ingest_idempotency(
        self,
        project_id: str,
        idempotency_key: str,
        *,
        request_digest: str,
    ) -> None:
        """Remove a pending task-ingest reservation."""

    def record_evidence(
        self,
        project_id: str,
        task_id: str,
        uri: str,
        *,
        actor: str = "system",
    ) -> bool:
        """Record an evidence URI idempotently."""

    def completion_integrity_issues(self, project_id: str) -> list[dict[str, Any]]:
        """Return done tasks whose evidence no longer satisfies current policy."""

    def recent_completion_records(self, project_id: str) -> list[dict[str, str]]:
        """Return completion records newest first."""

    def snapshot(self, project_id: str) -> dict[str, Any]:
        """Return a JSON-friendly project snapshot."""

    def consistency_snapshot(self, project_id: str) -> dict[str, Any]:
        """Return persisted rows used for tracker consistency fingerprints."""
