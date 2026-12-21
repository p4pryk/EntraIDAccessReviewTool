# Operating guide

[Back to the project overview](../README.md)

## Commands and change control

```bash
python app.py --help
python app.py --demo overview --assignments
python app.py --demo roles --search operator
python app.py --demo reviews --status InProgress
python app.py --demo coverage --gaps --assignments
python app.py --demo decisions 33333333-3333-4333-8333-333333333333
python app.py --demo report --assignments --deep --out access-review-report.html
python app.py --demo audit --assignments --deep --fail-on high
python app.py --demo schedule --days 180
python app.py --demo suggest --reviewer 44444444-4444-4444-8444-444444444444
python app.py --demo snapshot --out baseline.json
python app.py --demo diff baseline.json
python app.py --demo assignments --role 11111111-1111-4111-8111-111111111111
python app.py --demo details 33333333-3333-4333-8333-333333333333
python app.py --demo create \
  --role 11111111-1111-4111-8111-111111111111 \
  --reviewer 44444444-4444-4444-8444-444444444444 \
  --assignment eligible --frequency quarterly --start 2026-10-17 --dry-run
python app.py --demo delete 33333333-3333-4333-8333-333333333333 --dry-run
```

Read commands show compact tables by default. Add `--json` after `overview`, `roles`, `reviews`, `coverage`, `assignments`, `details` or `decisions` to receive JSON with no banner; full IDs and fields are preserved. `--csv` on the list commands prints the table columns as CSV; cells that a spreadsheet could run as a formula are prefixed with a quote. `roles --search TEXT` filters by name and `roles --type builtin|custom` by kind; `reviews --status STATUS` and `reviews --role ROLE_UUID` filter definitions. `details` prints a summary and an instance table.

`coverage` pairs each role definition with the review definitions whose scope query names that role UUID. `--gaps` lists only roles without one; `--fail-on-gaps` exits with status 2 when any role has none, which suits a scheduled check. `overview` shows the same picture as a one-screen summary. `--assignments` on either command counts direct active assignments per role, at the cost of one extra request per role, so the roles with the most unreviewed access come first.

`decisions REVIEW_ID` lists the decision items of the latest instance: principal, decision, recommendation, reviewer and justification. Use `--instance` for an earlier one and `--decision` to filter. The decision endpoint follows Microsoft's documentation and is exercised against the offline fixture; it has not been checked against a live tenant.

`report` writes a static HTML file (`--out`, default `access-review-report.html`). `--assignments` adds counts and `--deep` adds each review's latest instance and decision progress, at one to two extra requests per review. The file contains no scripts and no external references, and all tenant text is HTML-escaped. An existing file is kept unless `--force` is given. The report holds tenant data: store and share it accordingly.

List commands (`roles`, `reviews`, `coverage`, `assignments`, `decisions`, `audit`, `schedule`) share these options: `--sort COLUMN` by a column title such as `"role id"`, `--desc`, `--limit N`, `--wide` to stop shortening long cells, `--md` for a Markdown table, and `--out FILE` with `--json`, `--csv` or `--md` to write a file. `python app.py --version` prints the version. Exports and reports never replace an existing file without `--force`.

`report` also takes `--format html|md` (default: by file extension), `--title TEXT` and `--open`. The Markdown report escapes markup in tenant text. Both formats include the audit findings for the data that was collected.

### Audit findings

`audit` reads the same snapshot and lists findings, most severe first. Checks that need data it was not asked to collect do not run, and it says so.

| Finding | Severity | Needs |
| --- | --- | --- |
| Assigned role has no review | high | `--assignments` |
| Role has no review (assignments not counted) | medium | |
| Unassigned role has no review | low | `--assignments` |
| Coverage is historical: every review naming the role has finished | medium | |
| Unreviewed access is decided automatically (default decision) | high if it approves, else medium | |
| Decisions are applied automatically | low | |
| Principals review their own access (no reviewers set) | medium | |
| One reviewer only (a single named user; a group or manager reviewer is not flagged) | low | |
| Reviewer holds the role under review | medium | `--assignments` |
| Review period ended with open decisions | high | `--deep` |
| Decisions still pending | medium | `--deep` |
| Denied access was not removed | high | `--deep` |

`--severity LEVEL` filters the list; `--fail-on LEVEL` exits with status 2 when a finding is at least that severe, before filtering. Findings are heuristics over review configuration, not a risk rating of roles: the tool still has no list of privileged roles. "Reviewer holds the role" compares reviewer user UUIDs with direct active assignments only.

`audit --checks` prints this catalogue with the check codes and makes no request. `--only CODE` and `--ignore CODE` (both repeatable) restrict which findings are reported and counted by `--fail-on`; an unknown code is an error.

### One role, and the people who review

`role ROLE_ID` gathers one role's definition, direct assignments, the reviews that name it, its next computed review date and its findings. It marks assignees who are also reviewers of that role. `--deep` adds the instance and decision checks.

`reviewers` lists the users named directly as reviewers with the number of reviews each decides. `--deep` adds open decision items in in-progress instances (counted once per reviewer of that review) and display names where a decision record carries one; `--assignments` adds how many reviewed roles the reviewer also holds. Reviewers given as groups or managers are not expanded.

### Schedule, suggestions and baselines

`schedule` computes upcoming instance start dates locally from each definition's recurrence (`--days N`, default 180, at most 1095; `--role` to filter). It covers one-time, weekly and day-of-month patterns, with end-date, no-end and numbered (fixed count) ranges; other patterns are omitted. An instance duration outside 1–3650 days is shown as unknown. Dates are estimates of when the service opens instances.

`suggest` prints one dry-run `create` command per role without a review (`--reviewer`, `--frequency`, `--assignments` to order by assignment count). It sends no writes and creates nothing; bulk creation remains unsupported by design.

`snapshot --out FILE` saves roles, reviews, coverage and findings as JSON. `diff FILE` compares that baseline with the tenant now; `diff OLD --with NEW` compares two files without authentication or any Graph call. It reports coverage gained and lost, roles and reviews added and removed, status changes, and new and resolved findings. `--fail-on-new LEVEL` exits with status 2. Use the same `--assignments`/`--deep` flags for both sides, otherwise findings appear or disappear because checks did not run. `trend A.json B.json ...` reads several snapshots, orders them by date and shows coverage and finding counts for each, with no authentication; snapshots of different tenants are refused, and `report --history` accepts only snapshots of the reported tenant. `report --history A.json B.json ...` adds the same trend as a chart, and `report --days N` sets the window of its upcoming-review timeline.

Snapshot files contain tenant data and are read as untrusted input: shape-checked, size-limited and escaped on display.

Coverage means a definition exists: it does not prove that a review is current, complete, or that its decisions were applied. Reviews of groups that hold a role are not matched.

Color is used only when standard output is a terminal. Set `NO_COLOR=1` to disable it or `FORCE_COLOR=1` to keep it when piping. `--color always|never`, placed before the command, overrides both. JSON output is never colored. Running `python app.py` without arguments shows help without authentication.

Use one role per create. Repeat `--reviewer USER_UUID` for up to ten explicit reviewers. UUID syntax is checked locally; reviewer existence, eligibility and independence must be verified by the operator. The service can reject invalid reviewer objects. Automatic self-review and bulk creation have been removed.

`create` and `delete` are dry runs by default. Add `--apply` to print the complete plan and require an exact typed phrase (`POST <plan hash>` or `DELETE <plan hash>`). The hash covers the tenant, target and payload. A wrong phrase or EOF sends no write. A delete removes the **entire review series**; the tool rereads its definition immediately before deletion and aborts if it changed. This check is not atomic: Graph offers no transaction across the preview and delete.

`--notify` turns on the start email and reminders for reviewers; it is off by default and shown in the plan as `email ON`.

Create options: `--name TEXT` replaces the default `Review: <role name>` (1–120 characters, no control characters). `--duration DAYS` sets how long each review stays open; it must fit inside the interval (weekly up to 6, monthly 27, quarterly 89, half-yearly and one-time 180). `--end YYYY-MM-DD` stops a recurring series after that date; without it the series has no end. All three are part of the plan hash.

Schedules: one-time (default, seven days), weekly (three-day review), monthly, quarterly and every six months (seven-day review). The start date is UTC today in live mode and must use `YYYY-MM-DD`. One-time reviews omit the recurrence pattern; repeating reviews use only the access-review-supported weekly/monthly properties. Monthly schedules use the start day; use days 1–28 when a date must exist in every month, and the plan adds a note when it does not. Recurring series have no end date unless `--end` is given; the plan shows which.

## Live configuration and minimum permissions

Live mode is opt-in: omit `--demo`. Configure a Microsoft Entra app registration using **application permissions** and tenant admin consent. This CLI uses client credentials, not delegated user login.

| Operation | Least application permissions needed by this tool |
| --- | --- |
| `roles`, `assignments` | `RoleManagement.Read.Directory` |
| `reviews`, `details`, `decisions`, deletion preview | `AccessReview.Read.All` |
| `overview`, `report`, `coverage`, `audit`, `role`, `reviewers`, `suggest`, `snapshot`, `diff` | `RoleManagement.Read.Directory` + `AccessReview.Read.All` |
| `schedule` | `AccessReview.Read.All` |
| Creation preview (reads role definition) | `RoleManagement.Read.Directory`; the duplicate warning also needs `AccessReview.Read.All` and reports "Not checked" without it |
| Create | `RoleManagement.Read.Directory` + `AccessReview.ReadWrite.All` |
| Delete | `AccessReview.ReadWrite.All` |

Use a separate read-only app registration for inspection. `AccessReview.ReadWrite.All` supersedes the read permission for writes. Do not grant `RoleManagement.ReadWrite.Directory` or `Directory.Read.All` for these commands. The tool does not resolve assignment principal names/types or fetch user profiles, so it needs no extra user/group read permission. `assignments` lists direct active role assignments by principal UUID, including scoped assignments; it does not enumerate eligible assignments or expand group members.

Inject these through your environment or a secret manager:

```text
AZURE_TENANT_ID=<directory UUID>
AZURE_CLIENT_ID=<application UUID>
AZURE_CLIENT_SECRET=<secret value>
```

Never put credentials in source, command arguments, screenshots or transcripts. `.env` files are ignored but are **not loaded** automatically. The token remains in process memory; there is no token cache or credential file. Keep a short-lived secret and rotate it through your organization's process. An expired token produces a clear error; rerun the command to authenticate again.

Tenant access-review licensing and feature availability are also required. Microsoft describes licensing for groups/apps separately from Entra role reviews; confirm the current entitlement for your tenant in the [access reviews overview](https://learn.microsoft.com/en-us/entra/id-governance/access-reviews-overview). A successful token is not proof that review creation is licensed or authorized.

## Review scope and conservative defaults

The payload follows Microsoft's [documented role scopes, example 12](https://learn.microsoft.com/en-us/graph/accessreviews-scope-concept):

- `all`: users with active or eligible assignments to one directory role.
- `active`: assigned active user schedule instances (`assignmentType eq 'Assigned'`), excluding PIM activations.
- `eligible`: eligible user schedule instances.

These scopes do not claim coverage of service principals, group membership, Azure resource RBAC, or all indirect access. There is no hardcoded authoritative list of privileged roles. Inspect the actual role definition and choose the UUID explicitly.

Automatic application of decisions, default decisions, email notifications and reminders are disabled. An administrator must apply completed review decisions separately. The CLI never applies decisions or changes accounts, group membership or role assignments.

## Reliability and local security model

- Connect/read timeouts: 5/30 seconds for authentication and Graph calls.
- Pagination follows `@odata.nextLink`, rejects cycles and fails at 100 pages rather than returning partial results as complete.
- Only the exact global Graph HTTPS origin and `/v1.0/` paths may receive the token. Redirects, unsafe next links, encoded or dot path segments and backslashes are rejected. The configured cloud is Microsoft Graph global.
- At most three attempts: explicit HTTP 429 responses respect `Retry-After` (seconds or HTTP date); GET also retries 502/503/504 and dropped connections or timeouts. Missing/invalid delay uses bounded backoff. Delays above 30 seconds cause an error instead of retrying too soon.
- Writes are never replayed after network errors or 5xx. Their outcome can be unknown: inspect the review list before retrying to avoid duplicate creation. Authentication is not retried.
- Errors expose HTTP status and a safe hint, not remote response bodies, tokens, exception URLs or client secrets. JSON output escapes terminal controls from remote names.

This is a trusted-user terminal program with no HTTP listener, session cookies or shared web login. Its only HTML is the static `report` file, which carries a content security policy that blocks scripts and all network loads. Browser CSRF/XSS controls therefore do not apply. The OS account and app registration define the trust boundary; confirmation is an operator safeguard, not an authorization boundary against someone who can edit the Python code. Live output contains tenant data: protect redirected output and avoid publishing it.

## Verification

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest --cov=app --cov=report --cov=audit --cov=schedule --cov=entra_access_review --cov-fail-under=90
python -m pip_audit -r requirements.txt --progress-spinner off
# Install gitleaks separately, then:
gitleaks git . --redact --no-banner
```

Tests block unexpected network calls. Unit tests cover payloads, UUIDs, pagination, token-origin isolation, redirects, retries, safe errors, confirmation and stale delete plans. An integration test sends real HTTP to a loopback Graph simulator through an explicitly injected transport and exercises the CLI dry run/create/details/delete lifecycle. Subprocess smoke tests check deterministic demo output without Azure environment variables.

CI runs tests on Python 3.11–3.13 on Linux and Windows, checks formatting, audits runtime dependencies and scans Git history with Gitleaks. CI requires no tenant secrets. Recorded test results are in [VALIDATION.md](../VALIDATION.md). Dependency ranges allow security updates; CI resolves fresh dependencies, so installations are not a fully locked environment.

## Graph references

Verified against official Microsoft documentation on 2026-10-17:

- [List role definitions](https://learn.microsoft.com/en-us/graph/api/rbacapplication-list-roledefinitions?view=graph-rest-1.0) and [role assignments](https://learn.microsoft.com/en-us/graph/api/rbacapplication-list-roleassignments?view=graph-rest-1.0).
- [List review definitions](https://learn.microsoft.com/en-us/graph/api/accessreviewset-list-definitions?view=graph-rest-1.0), [create](https://learn.microsoft.com/en-us/graph/api/accessreviewset-post-definitions?view=graph-rest-1.0), [delete](https://learn.microsoft.com/en-us/graph/api/accessreviewscheduledefinition-delete?view=graph-rest-1.0) and [instances](https://learn.microsoft.com/en-us/graph/api/accessreviewscheduledefinition-list-instances?view=graph-rest-1.0). Decision items use [list decisions](https://learn.microsoft.com/en-us/graph/api/accessreviewinstance-list-decisions?view=graph-rest-1.0), added later and not part of that verification.
- [Supported schedule settings](https://learn.microsoft.com/en-us/graph/api/resources/accessreviewschedulesettings?view=graph-rest-1.0), [one-time recurrence](https://learn.microsoft.com/en-us/graph/api/resources/patternedrecurrence?view=graph-rest-1.0) and [throttling](https://learn.microsoft.com/en-us/graph/throttling).

## Migration from the original menu

The old numbered interactive menu and token-taking helper functions have been replaced by explicit subcommands and a single Graph client. Scripts importing the old functions must migrate. Each command now uses the shared Graph client, an explicit scope and consistent error handling. Select one role and explicit reviewers when planning a review.
