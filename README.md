![Entra ID Access Review Tool — inspect access, review scope, confirm changes](docs/assets/readme-hero.png)

# Entra ID Access Review Tool

**Make directory-role access reviews deliberate, visible and repeatable.**

Inspect Microsoft Entra directory roles and assignments, see which roles no review covers, audit the review setup for risky gaps, share a report, preview a scoped access review, and require explicit confirmation before creating or deleting a review series. A small Python CLI built around Microsoft Graph, least privilege and clear operator control.

[Quick start](#try-the-offline-demo) · [Screenshots](#see-it-in-action) · [Operating guide](docs/operations.md) · [Validation](VALIDATION.md) · [Changelog](CHANGELOG.md)

## Why this tool

Privileged access deserves a clear review process. This tool makes the scope and consequences visible before a request reaches Microsoft Graph.

| Inspect | Plan | Confirm |
| --- | --- | --- |
| List role definitions, direct active assignments and existing reviews. See which roles have no review at all. | Target one role, choose active or eligible user assignments, and specify reviewers and a schedule. | Inspect the full plan and type its exact confirmation phrase before a write. |

Dry run is the default. Automatic application of decisions, default decisions and email notifications are disabled. The tool does not change role assignments, accounts or group memberships.

## Try the offline demo

**Python 3.11–3.13. No tenant, login or cloud resources needed.**

```bash
git clone https://github.com/p4pryk/EntraIDAccessReviewTool.git
cd EntraIDAccessReviewTool
python -m venv .venv
```

Activate the environment:

```bash
# macOS / Linux
source .venv/bin/activate
```

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

```bash
python -m pip install -r requirements.txt
python app.py --demo overview --assignments
python examples/demo.py
```

The walkthrough runs the actual CLI through a complete fictional lifecycle: inspect → preview → confirm creation → inspect the result → preview deletion → confirm deletion. It shares an in-memory fixture across commands and resets on exit. Its date is fixed for reproducibility.

## See it in action

### Inspect roles and assignments

Readable tables keep names, IDs and review status together. Filter with `roles --search`, `reviews --status` and `reviews --role`. Add `--json` to a read command for complete records suitable for scripts, or `--csv` for a spreadsheet. List commands also take `--sort COLUMN`, `--desc`, `--limit N`, `--wide` and `--out FILE`. Colors appear only in an interactive terminal; `NO_COLOR` turns them off.

![Actual offline CLI output showing role definitions, principal assignment IDs and an existing review with its schedule](docs/assets/inventory.png)

```bash
python app.py --demo reviews --status InProgress
python app.py --demo roles --search operator --json
python app.py --demo assignments --role 11111111-1111-4111-8111-111111111111
```

### Find the gaps

`overview` summarises the tenant on one screen. `coverage` matches every role to the review definitions whose scope names it, so unreviewed roles stand out; `--assignments` adds how many direct assignments each role has, `--gaps` lists only unreviewed roles and `--fail-on-gaps` exits with status 2 for scheduled checks. `details` reads one review in full, and `decisions` lists what reviewers decided, by whom and why.

![Offline coverage table with assignment counts and two roles without a review, followed by reviewer decisions for the latest instance of a quarterly review](docs/assets/coverage.png)

```bash
python app.py --demo overview --assignments
python app.py --demo coverage --gaps --fail-on-gaps
python app.py --demo details 33333333-3333-4333-8333-333333333333
python app.py --demo decisions 33333333-3333-4333-8333-333333333333
```

### Audit the setup and look ahead

`audit` turns the same data into findings, most severe first, each with a next step: assigned roles nobody reviews, decisions left open after a review period ended, denied access that was never removed, reviewers who hold the role they review, default decisions that approve by silence. `--fail-on high` exits with status 2 for scheduled checks. `schedule` shows when reviews open next as a timeline, and `suggest` prints a ready dry-run `create` command for every unreviewed role.

![Offline audit output with eight findings ranked by severity and a timeline of upcoming review instances](docs/assets/audit.png)

```bash
python app.py --demo audit --assignments --deep
python app.py --demo schedule --days 180
python app.py --demo suggest --assignments --reviewer 44444444-4444-4444-8444-444444444444
```

Track change over time with a saved baseline:

```bash
python app.py --demo snapshot --assignments --deep --out baseline.json
python app.py --demo diff baseline.json --assignments --deep --fail-on-new high
```

### Share a report

`report` writes one self-contained HTML file for people who do not use the terminal: coverage tiles, audit findings, roles ranked by exposure, and every review with its latest decisions, expandable to each reviewer's justification. `--format md` (or a `.md` file name) writes the same report as Markdown for tickets and wikis; `--title` sets the heading and `--open` opens it in the browser. It has no scripts and makes no external requests, follows the reader's light or dark setting, and prints cleanly. It never replaces an existing file unless you add `--force`.

![Generated HTML report with summary tiles, ranked findings, a role table with coverage badges and assignment bars, and a review table with decision progress](docs/assets/report.png)

```bash
python app.py --demo report --assignments --deep --out access-review-report.html
```

### Preview the change

The summary exposes the target tenant, scope, schedule and safeguards, and warns when a review already targets the same role. The complete payload follows it. `--apply` asks for a confirmation phrase bound to that specific plan; a wrong phrase sends no write.

![Offline access review preview with eligible-user scope, quarterly schedule, disabled automatic decisions and full payload](docs/assets/change-preview.png)

```bash
python app.py --demo create \
  --role 11111111-1111-4111-8111-111111111111 \
  --reviewer 44444444-4444-4444-8444-444444444444 \
  --assignment eligible --frequency quarterly --dry-run
```

Optional `--name`, `--duration DAYS` and `--end YYYY-MM-DD` set the review name, how long each review stays open and when a recurring series stops. Each appears in the summary and the payload before you confirm.

All images render captured output from the real offline CLI. They contain fictional data. The preview image separates the summary and payload for readability; it does not represent a web UI. [Full walkthrough transcript](examples/demo-transcript.txt) · [Reproduce the images](docs/visuals.md).

## Built for careful operations

- **Minimum permissions:** directory-role inspection uses `RoleManagement.Read.Directory`; access-review reads use `AccessReview.Read.All`. Writes require `AccessReview.ReadWrite.All`.
- **Bounded network behavior:** timeouts, guarded pagination and limited throttling retries. Ambiguous writes are not automatically replayed.
- **Explicit changes:** one role per creation, explicit reviewer UUIDs, dry runs and exact confirmation. Deletion previews the entire review series and checks for changes before sending the request.
- **Credential hygiene:** credentials come from the process environment; errors omit remote response bodies and secrets. Remote text is escaped for terminal display.
- **Offline verification:** deterministic fixtures, unit tests, subprocess tests and a real loopback HTTP simulator cover the main lifecycle and failure paths.

The tool reviews user assignments to Microsoft Entra directory roles. The [operating guide](docs/operations.md) covers authentication, minimum permissions, reviewer selection and supported schedules.

## Tested across Linux and Windows

**107 automated tests with 99% statement coverage.** GitHub Actions runs them on Python 3.11, 3.12 and 3.13 on Linux and Windows, and also checks code quality, runtime dependency advisories and secrets.

The test suite exercises the review lifecycle against a local HTTP Graph simulator, including pagination, throttling, exact confirmation and failure handling. Live read-only checks additionally verified directory-role definitions and direct assignments. See the [test results](VALIDATION.md) and [CI runs](https://github.com/p4pryk/EntraIDAccessReviewTool/actions/workflows/ci.yml).

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest --cov=app --cov=report --cov=audit --cov=schedule --cov=entra_access_review --cov-fail-under=90
```

## Project structure

```text
app.py                  CLI, readable output and change confirmation
entra_access_review.py  Graph client, payloads, plans and offline fixture client
report.py               HTML and Markdown reports, CSV export and tenant snapshot
audit.py                Findings and snapshot comparison
schedule.py             Upcoming review instances and the timeline
examples/               Fictional data and complete demo walkthrough
tests/                  Unit, CLI and loopback HTTP integration tests
docs/                   Operating guide and reproducible README visuals
.github/workflows/      CI checks; no tenant secrets required
```

The implementation focuses on access governance with a small Python codebase. See [CHANGELOG.md](CHANGELOG.md) for the migration from the original menu-based version.
