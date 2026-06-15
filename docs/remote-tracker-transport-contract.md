# Remote Tracker Transport Contract

This contract defines how a local client can use a tracker whose writable
leader runs on BP1 or another private host. The client sends tracker operations
over a transport such as SSH, or later a localhost REST tunnel, and the leader
process applies those operations against the leader's local SQLite database.

This is not the remote worker spool. Event spool and task-ingest remain the
paths for subordinate workers launched by a coordinator. A remote tracker
transport is for a coordinator or client that wants BP1 itself to be the queue
authority.

## Topology

- Leader host: BP1 login node or another private host that owns the canonical
  tracker checkout, config, and SQLite database.
- Leader process: an `agent-tracker` command or service running on the leader
  host. It opens SQLite locally and calls normal `Coordinator` methods.
- Client: a local machine, laptop, or remote Codex session that sends operation
  requests to the leader process.
- Transport: SSH command execution first; optional localhost REST over an SSH
  tunnel can use the same operation envelopes later.
- Subordinate worker: a worker launched by a coordinator. It remains
  subordinate to that coordinator and uses task-ingest/spool when it cannot
  mutate queue state directly.

The leader's SQLite file stays local to the leader host. Clients must not mount,
copy, or open the leader SQLite file. They call domain operations and receive
JSON responses.

## Non-Goals

- No raw SQL, SQLite page, or file-lock forwarding.
- No multi-writer SQLite replication.
- No automatic leader election between two live writable trackers.
- No replacement for event spool or task-ingest commands used by subordinate
  remote workers.
- No requirement that every local CLI command immediately gain a remote mode.

## Authority Model

At a given moment, one tracker is writable leader for a project. The leader is
identified by operator configuration, not by distributed consensus.

Leader responsibilities:

- resolve the configured project path and SQLite path locally;
- enforce canonical config and mutation policy;
- apply operations through `Coordinator`;
- own lease creation, heartbeat, completion, review, integration, intake,
  proposal, intervention, export, and idempotency state;
- return durable, parseable responses.

Client responsibilities:

- select the intended leader profile explicitly;
- send complete JSON operation requests;
- treat all queue state from the leader response as authoritative;
- retry only with stable idempotency keys for mutating operations;
- never mutate local follower state in response to a successful remote mutation.

Read-only local snapshots are allowed for inspection, but they are followers.
They may be stale and must not issue local writes unless the operator explicitly
migrates leadership.

## Operation Envelope

Every request is one JSON object. The envelope is shared by SSH and future REST
adapters.

```json
{
  "schema_version": 1,
  "request_id": "req-20260615-status-001",
  "idempotency_key": "",
  "project_id": "agent-tracker-self",
  "operation": "status",
  "actor": {
    "id": "dl6h-codex",
    "role": "coordinator"
  },
  "payload": {
    "recover_stale_leases": false
  }
}
```

Required fields:

- `schema_version`: integer contract version. Version `1` is this contract.
- `request_id`: unique identifier for this client request and logs.
- `project_id`: target project. Mismatches are rejected before mutation.
- `operation`: one supported operation name.
- `actor.id`: identity recorded in audit where the operation mutates state.
- `payload`: operation-specific JSON object. Use `{}` when empty.

Optional fields:

- `idempotency_key`: required for mutating operations that should be safe to
  retry after a transport failure. Empty for read-only operations.
- `actor.role`: role hint for existing role filters and future authority gates.
- `actor.metadata`: optional diagnostic data such as host, session, or thread
  identifiers. This is audit metadata, not secret material.

Every response is one JSON object.

```json
{
  "schema_version": 1,
  "request_id": "req-20260615-status-001",
  "project_id": "agent-tracker-self",
  "operation": "status",
  "status": "succeeded",
  "duplicate": false,
  "server_time": "2026-06-15T16:30:00+00:00",
  "audit_id": null,
  "leader": {
    "host": "bp1",
    "config_path": "/group/chem/acrg/brendan_for_codex/tracking/project.json",
    "db_path": "/group/chem/acrg/brendan_for_codex/tracking/state.sqlite"
  },
  "result": {
    "ready": ["bp1-remote-tracker-transport-contract"],
    "active": []
  },
  "error": null
}
```

Stable response fields are the envelope fields, `status`, `result`, and
`error`. `leader.config_path`, `leader.db_path`, and other path diagnostics are
for troubleshooting and must not be treated as a client-side storage contract.
They do not permit a client to open the leader database.

Response `status` values:

- `succeeded`: operation completed and `result` contains the operation result.
- `rejected`: request was valid JSON but refused by validation, policy, lease,
  authority, or project mismatch.
- `failed`: leader process encountered an internal error after accepting the
  request.

Error responses include a safe, concise error object:

```json
{
  "code": "lease_invalid",
  "message": "invalid lease token for task bp1-example",
  "retryable": false,
  "detail": {}
}
```

Recommended error codes:

- `invalid_payload`
- `unsupported_schema_version`
- `project_mismatch`
- `unknown_operation`
- `idempotency_conflict`
- `authority_required`
- `leader_unavailable`
- `lease_invalid`
- `lease_expired`
- `dependency_blocked`
- `completion_evidence_missing`
- `canonical_mutation_refused`
- `internal_error`

Tracebacks and local paths that are not needed for diagnosis belong in leader
logs, not in client-facing responses.

## Supported Operations

The transport exposes domain tracker operations. It does not expose repository
transactions, SQLite connections, table names, or migration helpers.

| Operation | Mutation | Required payload | Result |
| --- | --- | --- | --- |
| `status` | No | none | `Coordinator.status_payload()` |
| `overview` | No | `limit` | `Coordinator.overview_payload()` |
| `task` | No | `task_id` | `Coordinator.task_detail_payload()` |
| `ready_tasks` | No | `limit`, `repo`, `role` | ready task states |
| `render_prompt` | No | `task_id`, `markdown` | rendered task prompt |
| `completion_integrity` | No | none | completion integrity diagnostics |
| `claim` | Yes | `task_id`, `repo`, `role`, `lease_seconds` | lease token and expiry |
| `heartbeat` | Yes | `task_id`, `lease_token`, `lease_seconds` | renewed lease |
| `complete` | Yes | `task_id`, `lease_token`, `evidence`, `direct_merge` | final task state |
| `fail` | Yes | `task_id`, `lease_token`, `reason` | failed task state |
| `release` | Yes | `task_id`, `lease_token`, `reason` | released task state |
| `submit_review` | Yes | `task_id`, `lease_token`, `evidence` | review state |
| `await_integration` | Yes | `task_id`, `lease_token`, `status`, `evidence` | integration state |
| `resolve_review` | Yes | `task_id`, `status`, `evidence`, `reason`, `direct_merge` | resolved state |
| `resolve_integration` | Yes | `task_id`, `status`, `evidence`, `reason`, `direct_merge` | resolved state |
| `record_evidence` | Yes | `task_id`, `uri` | inserted flag |
| `record_event` | Yes | event fields | inserted flag |
| `record_intake` | Yes | `text`, `kind`, `source`, `repo`, `tags`, `metadata` | intake record |
| `propose_task` | Yes | intake and task contract fields | proposal record |
| `update_proposal` | Yes | `proposal_id` and task contract fields | proposal record |
| `withdraw_proposal` | Yes | `proposal_id` | rejected proposal |
| `promote_proposal` | Yes | `proposal_id` | promoted proposal |
| `list_proposals` | No | `status`, `intake_id`, `limit` | proposal records |
| `record_intervention` | Yes | `reason`, `task_id`, `summary`, `metadata` | intervention record |
| `list_interventions` | No | `status`, `reason`, `task_id`, `limit` | intervention records |
| `resolve_intervention` | Yes | `intervention_id`, `resolution`, `evidence` | resolved intervention |
| `export` | Yes | none or exporter options | created export paths |

Mutation operations must call the same `Coordinator` methods used by local CLI
commands. Read operations may return the same JSON payloads already used by CLI,
MCP, and renderers. Remote read payloads must not request
`recover_stale_leases`; stale lease recovery mutates leader state and must go
through an explicitly idempotent mutation path.

Authority hints in `actor.role` or `actor.metadata` are audit context until
explicit authority enforcement exists. Implementations must not claim that a
role was authorized unless the leader actually enforced that rule.

## Idempotency And Retries

Read operations do not need idempotency keys. Mutating operations should include
a stable `idempotency_key` when the client may retry after a timeout or dropped
SSH/VPN connection.

The first implementation can reject mutating requests that omit an idempotency
key. If the service cannot persist operation idempotency yet, it must document
that limitation in the response and clients must avoid automatic retries for
unknown outcomes.

Idempotency keys are scoped to `project_id`, `operation`, and semantic payload.
Reusing the same key with a different semantic payload is an
`idempotency_conflict` and must not mutate state.

## SSH Transport

The SSH adapter runs a leader-side command and passes one request on stdin. The
command writes exactly one response object to stdout and sends diagnostics to
stderr.

Example client command shape:

```bash
ssh bp1 \
  'cd /group/chem/acrg/brendan_for_codex && \
   uv run agent-tracker remote-operation --config tracking/project.json --json' \
  < request.json
```

The local client helper wraps the same exchange:

```bash
agent-tracker remote-ssh \
  --project-id agent-tracker-self \
  --host bp1 \
  --remote-path /group/chem/acrg/brendan_for_codex \
  --remote-config tracking/project.json \
  --remote-command "uv run agent-tracker" \
  --operation status \
  --payload-json '{}' \
  --actor dl6h-codex
```

The implementation currently supports the read operations in the operation
table. Mutating remote operations are rejected until remote-operation
idempotency is persisted independently of task-ingest idempotency.

The SSH binding is stable:

- stdin is the operation envelope;
- stdout is the response envelope;
- non-zero exit means transport failure unless stdout contains a valid response;
- the leader opens SQLite on BP1, not through the SSH client;
- SSH authentication, VPN, SSO, and host policy stay outside project JSON unless
  a named remote profile is added later.

Clients should set timeouts and surface partial failures as
`leader_unavailable` unless a complete response envelope was received.

## REST Tunnel Transport

A later REST adapter can expose the same envelope at a localhost endpoint, for
example through an SSH tunnel to BP1:

```text
POST /v1/projects/{project_id}/operations
Content-Type: application/json
```

The REST service must be optional and local/private by default. It should not
introduce a second state model. The handler decodes the same envelope, calls the
same dispatcher as the SSH adapter, and returns the same response envelope with
HTTP status codes as transport metadata only.

## Relationship To Spool And Task-Ingest

Use the remote tracker transport when the client wants BP1 to be the writable
leader and is asking BP1 to run tracker operations.

Use task-ingest when a subordinate remote worker is launched by another
coordinator and should request queue mutations from that coordinator. The worker
writes request files; the coordinator-side processor applies them.

Use event spool when a remote worker reports facts that already happened, such
as produced artifacts, run completions, or status observations.

These paths can coexist:

- A laptop coordinator may call BP1 over SSH for leader operations.
- That BP1 leader may launch subordinate workers in BP1 workspaces.
- Those subordinate workers may write task-ingest requests or event files back
  to the BP1 leader's configured command/spool paths.
- A local follower may inspect state and run follower checks when connected,
  but it does not become writable without an explicit leadership migration.

Related contracts:

- [](task-ingest-command-contract.md)
- [](worker-launch-contract.md)
- [](remote-spooling-ssh-codex.md)

## Leadership Migration

Leader migration is an operator action, not automatic failover. See
[](tracker-leadership.md) for the concrete runbook. A migration procedure
should:

1. stop or disable writes on the current leader;
2. export or copy the latest leader state through a documented path;
3. verify the destination config and SQLite state;
4. mark the destination as writable leader;
5. configure former leaders as read-only followers until explicitly promoted.

Follower checks report `leader`, `consistent`, `stale`, `diverged`, or
`unverified`. They compare recorded follower metadata, project ID, and stable
SQLite snapshot fingerprints when a leader check payload is available.
Followers pay the cost of proving, or clearly labeling, their relationship to
the leader before serving local read-only results.

## Acceptance Checklist

- The leader SQLite database is opened only on the leader host.
- Clients send domain operation envelopes and never raw SQL or database files.
- Mutating operations go through `Coordinator` and the repository boundary.
- The initial SSH client supports read operations and rejects mutations until
  remote-operation idempotency is implemented.
- Response envelopes are parseable and safe for CLI, MCP, SSH, and REST
  adapters.
- Subordinate worker task-ingest and event spool remain separate contracts.
- Local follower state is read-only unless leadership is explicitly migrated.
