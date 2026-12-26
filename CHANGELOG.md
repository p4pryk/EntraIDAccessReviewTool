# Changelog

## 1.4.0 — 2026-12-26

- **Bulk reads & PIM eligible assignments**: `snapshot` fetches direct active and PIM eligible role assignments (`--eligible`) in one paginated pass each (short-circuiting per-role fallback on 401/403) instead of one request per role, and `deepen` calls `/instances` directly without re-reading definitions. `audit`, `coverage`, `overview`, `assignments`, `role`, `reviewers`, `suggest`, `snapshot`, `diff` and `report` all account for PIM eligible assignments and case-insensitive reviewer conflicts.
- **Modern auth & sovereign clouds**: add `--auth auto|secret|oidc|certificate|device-code` (supporting GitHub Actions / Azure Federated Identity Credentials with per-cloud default audiences and `AZURE_FEDERATED_TOKEN_AUDIENCE`, RS256 certificate client assertions with clock-skew margin and optional `cryptography`, and interactive device code flow with least-privilege command scopes and `AZURE_SCOPES` override) and `--cloud global|usgov|china` with strict per-cloud origin pinning.
- **Review lifecycle & flexible reviewers**: add dry-run + confirmed `update` (full writable `PUT` per Microsoft Graph v1.0 with recurrence-aware duration limits and stale check), `remind` (`sendReminder`) and `stop` (`stop`, warning prominently when `autoApplyDecisionsEnabled` is enabled) commands; add `--reviewer-group` and `--fallback-reviewer` to `create` and `update` (and render `fallbackReviewers` in `details`).
- **Policy engine, SARIF & CI example**: add `policy.py` and `--policy FILE` (TOML/JSON) on `overview`, `audit`, `role`, `report`, `snapshot` and `diff` for critical (Tier-0) role elevation and time-bounded risk exceptions (`expired-exception` finding when past expiry); add `audit --sarif` (SARIF v2.1.0 with `physicalLocation` for GitHub Code Scanning and `--sort`/`--limit` support); add `examples/policy.toml` and SHA-pinned `examples/workflows/scheduled-audit.yml`.
- **Packaging, name resolution & hardening**: package the CLI as `entra-review` in `pyproject.toml` with installed demo-fixture discovery; add opt-in `--resolve-names` on `assignments`, `role` and `reviewers` using idempotent batched `/directoryObjects/getByIds`; harden terminal escape sanitization, pre-auth local validation (`precheck`), instance selection (`InProgress` over future `NotStarted`), `deniedNotApplied` detection, and fuzz-tested handling of malformed remote/snapshot/policy data.

## Unreleased — 2026-10-17

- Replace duplicated terminal menus with explicit, documented CLI commands.
- Move authentication to environment-only client credentials; sanitize errors and terminal output.
- Centralize Graph v1.0 requests, timeouts, bounded throttling retries and guarded pagination.
- Use documented single-role user review scopes for active, eligible or both assignment types.
- Require explicit reviewers; disable automatic decisions, automatic application and notifications.
- Make creation and deletion dry-run by default, with exact plan confirmation and a stale-delete check.
- Add a deterministic offline demo, fictional fixtures and a complete CLI walkthrough.
- Add unit tests, a loopback HTTP integration test, subprocess smoke tests and CI security checks.
- Document minimum application permissions, operating boundaries, migration and live-test limitations.

### Robustness and correctness pass — 2026-12-21

- Remote data in an unexpected shape (lists or objects where text or numbers belong, very deep JSON) ends with a short error instead of a traceback; IDs and role types are compared defensively.
- `schedule`, `role`, `report`: an absurd `instanceDurationInDays` no longer crashes or stalls the timeline; numbered (fixed count) recurrence ranges are honoured, and series that started long ago are computed without walking every past instance.
- `audit`: a numbered series that has run its course counts as historical coverage; "one reviewer only" is raised only for a single named user, not a group or manager reviewer.
- Coverage also matches role reviews whose role sits in a nested resource scope; a group-scoped review no longer shows its group UUID as the role.
- `details` escapes the schedule label; Markdown output neutralizes `@mentions` and autolinks.
- Exports, reports and snapshots are created with no-clobber writes: an existing file or dangling symlink is never overwritten without `--force`, and the check happens before the tenant scan.
- `report` validates `--days`, `--title` and `--history` before any Graph request and refuses `--history` for Markdown.
- `create` rejects a malformed `--start` clearly and notes monthly start days 29–31 in the preview.
- Graph reads retry dropped connections and timeouts (bounded); writes are still never replayed. Next links with dot segments or backslashes are rejected.
- Missing or malformed `AZURE_*` variables are named in the error; errors follow `--color`; `diff --fail-on-new` ignores unknown severities in snapshot files.
- Local options (`--days`, `--limit`, `--out` and an existing output file) are checked before sign-in; `trend` and `report --history` refuse snapshots of different tenants.
- CSV keeps the `-` placeholder readable; `--sort` stays numeric when some cells are `-`; `decisions --instance` matches IDs regardless of case.

### Role dossier, reviewer workload, trend and report charts — 2026-12-20

- Add `role`: one role's assignments, covering reviews, next review date and findings.
- Add `reviewers`: reviews per reviewer, open decision items and held-role conflicts.
- Add `trend`: coverage and findings across saved snapshots, read offline.
- Add `--md` output to list commands; add `audit --checks`, `--only` and `--ignore`; add `--version`.
- Add `create --notify` (off by default) and show the email setting in the plan.
- Report: coverage ring, severity bar, upcoming-review timeline (`--days`) and a coverage trend chart (`--history`).
- Add three fictional baselines in `examples/history/`, regenerated with the README visuals.

### Audit, schedule, baselines and richer reports — 2026-12-19

- Add `audit`: findings ranked by severity with next steps, `--severity` and a `--fail-on` exit status.
- Add `schedule`: upcoming review instances computed from recurrence, with a terminal timeline.
- Add `suggest`: ready dry-run `create` commands for roles without a review; nothing is sent.
- Add `snapshot` and `diff`: save a JSON baseline and report what changed, including new and resolved findings; `diff --with` compares two files offline.
- Add `--sort`, `--desc`, `--limit`, `--wide` and `--out` to list commands.
- Report: findings section, assignment bars, expandable per-review decisions, `--format md`, `--title` and `--open`.
- `overview` shows a "needs attention" block; tables use line-drawing rules where the terminal supports them.
- Add a fictional group-scoped review to the fixture and an audit visual.

### Coverage, filters and readable details — 2026-12-19

- Add `coverage`: match each role to the review definitions that target it, with `--gaps` and a `--fail-on-gaps` exit status.
- Add `roles --search`, `reviews --status` and `reviews --role`; show role type and review schedule in tables.
- Make `details` print a readable summary and an instance table; `--json` keeps the full record.
- Warn in the creation preview when a review already targets the same role.
- Add terminal colors for interactive use, honoring `NO_COLOR`, `FORCE_COLOR` and a `--color` option; piped and JSON output are unchanged plain text.
- Add `overview`: a one-screen tenant summary with coverage and status bars and the roles still lacking a review.
- Add `decisions`: reviewer decisions for a review instance, with progress and an outcome tally.
- Add `report`: a self-contained, script-free HTML coverage report with light and dark styles.
- Add `--csv` to list commands, with spreadsheet-formula neutralization; add `roles --type`.
- Add `--assignments` to `coverage` and `overview` to rank gaps by direct assignment count.
- Add `create --name`, `--duration` and `--end`, validated locally and shown in the plan.
- Extend the fictional fixture with more roles, assignments, a second review, instances and decisions; add coverage and report visuals and colored README screenshots.

### Live read validation

- Remove `appScopeId` from the directory role-assignment projection after the live directory endpoint rejected it with HTTP 400. Preserve `directoryScopeId` and keep application-specific scopes out of the directory inventory query.
- Extend the loopback integration contract to reject that unsupported directory projection.

### Presentation and usability

- Add readable inventory tables with a JSON-only mode for read commands.
- Show a concise change summary before the complete plan and confirmation.
- Show help without authentication when no command is supplied.
- Redesign the README with three reproducible visuals captured from actual offline CLI output.
- Move detailed operating instructions into a separate guide.

### Breaking changes

- Remove the numbered menu and the previous public helper function signatures.
- Remove bulk operations and the hardcoded privileged-role list.
- List assignment principal UUIDs without directory-object resolution or extra directory read permissions.
