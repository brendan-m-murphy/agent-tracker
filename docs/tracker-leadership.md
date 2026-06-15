# Tracker Leadership

Tracker leadership is an operator-controlled state authority model for moving a
project between machines without creating split-brain SQLite writers. It is not
replication, automatic failover, or leader election.

## Authority Metadata

Projects may declare `tracker_authority` in their config.

```json
{
  "tracker_authority": {
    "role": "leader",
    "tracker_id": "bp1",
    "generation": "travel-2026-06-15",
    "promoted_at": "2026-06-15T12:00:00+00:00",
    "promoted_by": "operator"
  }
}
```

`role` defaults to `leader`. A follower must name its leader:

```json
{
  "tracker_authority": {
    "role": "follower",
    "tracker_id": "local-snapshot",
    "leader_id": "bp1",
    "generation": "travel-2026-06-15",
    "snapshot_id": "sha256:...",
    "snapshot_created_at": "2026-06-15T12:00:00+00:00",
    "source_config_path": "/group/chem/acrg/brendan_for_codex/tracking/project.json",
    "source_db_path": "/group/chem/acrg/brendan_for_codex/tracking/state.sqlite",
    "max_snapshot_age_seconds": 86400
  }
}
```

Follower configs refuse every `Coordinator` mutation, including stale lease
recovery through `--recover-stale-leases`. Read-only commands still work and
include the configured authority metadata in JSON status and overview payloads.

## Follower Checks

Run:

```bash
agent-tracker check-follower --config tracking/project.json --json
```

The command computes a read-only fingerprint of the local SQLite snapshot and
reports one of:

- `leader`: this config is a writable leader, subject to the normal canonical
  config and database checks.
- `consistent`: the local SQLite fingerprint matches recorded follower
  metadata, or matches a supplied leader check payload.
- `stale`: the follower matches its recorded snapshot but the configured maximum
  age has passed, or a supplied leader snapshot has advanced.
- `diverged`: the local SQLite fingerprint no longer matches recorded follower
  metadata, or the supplied leader belongs to a different project.
- `unverified`: there is not enough snapshot or leader metadata to compare.

To compare with a leader check payload:

```bash
agent-tracker check-follower --config follower/project.json \
  --leader-json leader-check.json --json
```

For SSH workflows, collect `leader-check.json` by running `check-follower
--json` on the leader host. The command name is intentionally local: the leader
will report `leader`, while the follower compares against the leader's snapshot
fingerprint. The supplied leader payload must include
`tracker_authority.role = "leader"` and a `tracker_authority.tracker_id` matching
the follower's configured `leader_id`; otherwise the comparison is reported as
`unverified`.

## BP1 To Local Migration

Use this runbook when moving leadership from BP1 to the local machine, or back
again.

1. Freeze writes on the current leader. Stop `claim`, `heartbeat`, `complete`,
   `import`, `process-task-ingest`, `ingest-spool`, `--recover-stale-leases`,
   and notification exports.
2. Verify active leases. Either let them finish on the current leader, fail or
   release them deliberately, or carry them over with explicit operator notes.
3. Run read-only checks on the current leader:

   ```bash
   agent-tracker status --config tracking/project.json --json
   agent-tracker overview --config tracking/project.json --json
   agent-tracker check-completion-integrity --config tracking/project.json --json
   agent-tracker check-follower --config tracking/project.json --json > leader-check.json
   ```

4. Copy the SQLite database after the freeze. Use an ordinary file copy or
   SQLite backup while no writer is active. JSON exports are useful evidence,
   but they are not restore inputs for live tracker state.
5. Install the destination config with the same `project_id`, local
   `canonical_config_path`, local `state_root`, copied SQLite `db_path`, and
   `tracker_authority.role = "leader"` with a new `generation`.
6. Run destination read-only checks before any mutation.
7. Reconfigure the old leader as `tracker_authority.role = "follower"` or
   remove its writable command path. Any attempted mutation on that machine must
   fail loudly.
8. Run `check-follower` on the old leader. Keep the JSON output as migration
   evidence with the commit or task closeout.

Only one checkout should be configured as `leader` for a project generation at
any time.
