![Entra ID Access Review Tool: terminal overview of roles, reviews, coverage and findings](docs/assets/readme-hero.png)

# Entra ID Access Review Tool

**Know which directory roles nobody reviews, and fix that one deliberate step at a time.**

A Python command-line tool for Microsoft Entra access reviews of directory roles. It shows which roles have a review and which do not, points out weak spots in the reviews you already have, writes a report you can hand to someone else, and creates or deletes a review only after you have read the exact change and typed its confirmation phrase.

[Quick start](#quick-start) · [Commands](#commands) · [Tour](#a-short-tour) · [Automation](#automate-it) · [Live tenant](#use-it-on-a-live-tenant) · [Operating guide](docs/operations.md)

## What it does

| See | Judge | Change |
| --- | --- | --- |
| Roles, direct assignments, review definitions, instances and reviewer decisions, as tables, JSON or CSV. | Coverage per role, findings ranked by severity, upcoming review dates, and what changed since a saved baseline. | One review for one role, with explicit reviewers. Dry run by default; a write needs a typed phrase bound to that plan. |

Everything except `create --apply` and `delete --apply` is read-only. The tool never changes role assignments, accounts or group memberships, and never applies review decisions.

## Quick start

**Python 3.11–3.13. The demo needs no tenant, login or network.**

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

Install the single runtime dependency and look around:

```bash
python -m pip install -r requirements.txt
python app.py --demo overview --assignments
python app.py --demo audit --assignments --deep
python app.py --demo report --assignments --deep --open
```

`--demo` runs every command against a small fictional tenant held in memory. Nothing is sent anywhere, and simulated changes are discarded when the command exits. For a scripted run of the whole create-and-delete lifecycle, use `python examples/demo.py`.

## Commands

Put `--demo` before the command to try any of them offline. `python app.py COMMAND --help` lists every option.

| Command | What you get |
| --- | --- |
| `overview` | One screen: role and review counts, coverage, what needs attention, roles without a review. |
| `roles` | Role definitions. Filter with `--search` and `--type builtin\|custom`. |
| `assignments --role ID` | Direct active assignments of one role, by principal UUID. |
| `reviews` | Review definitions with status and schedule. Filter with `--status` and `--role`. |
| `coverage` | Each role matched to the reviews that name it. `--gaps` shows only unreviewed roles. |
| `role ROLE_ID` | One role in full: assignments, the reviews that cover it, next review date, findings. |
| `reviewers` | Reviewer workload: reviews per person, open items, roles they both hold and review. |
| `details REVIEW_ID` | One review in full: role, scope, schedule, reviewers, safeguards, instances. |
| `decisions REVIEW_ID` | What reviewers decided in an instance, by whom and why. |
| `audit` | Findings, most severe first, each with a next step. |
| `schedule` | When reviews open next, as a timeline and a table. |
| `suggest` | A ready dry-run `create` command for every role without a review. Sends nothing. |
| `snapshot --out FILE` | Roles, reviews and findings saved as a JSON baseline. |
| `diff BASELINE` | What changed since a baseline: coverage, reviews, new and resolved findings. |
| `trend SNAPSHOT...` | Coverage and findings across several saved snapshots. |
| `report` | A self-contained HTML or Markdown report. |
| `create` | Preview a review for one role; `--apply` to confirm and create it. |
| `delete REVIEW_ID` | Preview deletion of an entire review series; `--apply` to confirm. |

Options shared by the list commands:

| Option | Effect |
| --- | --- |
| `--json`, `--csv`, `--md` | Complete records for scripts, the table columns for a spreadsheet, or a Markdown table to paste. No banner, no color. |
| `--out FILE`, `--force` | Write JSON, CSV or Markdown to a file. An existing file is kept unless `--force` is given. |
| `--sort COLUMN`, `--desc`, `--limit N` | Order and trim rows by a column title, for example `--sort "role id"`. |
| `--wide` | Never shorten long cells. |
| `--assignments`, `--deep` | Collect assignment lists, or instances and decisions. More detail, more requests. |

Color is used only in an interactive terminal. `--color always|never` before the command, or `NO_COLOR=1`, overrides that.

## A short tour

Every image below is captured output from the real CLI in demo mode. The data is fictional.

### 1. Find the roles nobody reviews

`coverage` pairs each role with the review definitions whose scope names it. With `--assignments` it also counts direct assignments, so the gaps that matter most are obvious. `decisions` then shows how an existing review is actually going.

![Coverage table with assignment counts and two roles without a review, followed by reviewer decisions for the latest instance of a quarterly review](docs/assets/coverage.png)

```bash
python app.py --demo coverage --assignments
python app.py --demo coverage --gaps --assignments --sort assignments --desc
python app.py --demo decisions 33333333-3333-4333-8333-333333333333
```

### 2. Check the reviews you already have

A review that exists is not always a review that works. `audit` looks for the usual ways it fails:

- a role with assignments and no review at all,
- a review period that ended with decisions still open,
- denied access that was never removed,
- a reviewer who holds the role they are reviewing,
- a default decision that approves whatever nobody looked at,
- coverage that is only historical, because every review of the role has finished.

`schedule` shows what opens next, `suggest` prints the command that would close each gap, and `trend` shows whether things are getting better across saved snapshots.

![Audit output with eight findings ranked by severity, a timeline of upcoming review instances, and coverage across three saved snapshots](docs/assets/audit.png)

```bash
python app.py --demo audit --assignments --deep
python app.py --demo schedule --days 180
python app.py --demo suggest --assignments --reviewer 44444444-4444-4444-8444-444444444444
python app.py --demo trend examples/history/2026-04-17.json examples/history/2026-07-17.json examples/history/2026-10-17.json
```

Without `--assignments` and `--deep`, `audit` runs only the checks its data supports and says which ones it skipped. `audit --checks` lists every check; `--only CHECK` and `--ignore CHECK` narrow the run.

### 3. Hand over a report

`report` writes a single file for people who do not use a terminal: summary tiles, the findings, roles ranked by exposure, every review with its latest decisions (expandable down to each reviewer's justification), a timeline of upcoming reviews and, with `--history`, a coverage trend from saved snapshots. The HTML has no scripts and loads nothing from the network, follows the reader's light or dark setting, and prints cleanly.

![HTML report with summary tiles, ranked findings, role and review tables, a timeline of upcoming reviews and a coverage trend chart](docs/assets/report.png)

```bash
python app.py --demo report --assignments --deep --out access-review-report.html
python app.py --demo report --assignments --deep --out access-review-report.md
python app.py --demo report --title "Q4 role review" --out q4.html --open
```

A `.md` file name, or `--format md`, gives the same report as Markdown for tickets and wikis.

### 4. Create a review, deliberately

`create` targets one role and takes explicit reviewer UUIDs. It prints a summary, then the complete payload, and stops. It also warns when a review already targets the same role.

![Change preview with eligible-user scope, quarterly schedule, disabled automatic decisions and the full payload](docs/assets/change-preview.png)

```bash
python app.py --demo create \
  --role 11111111-1111-4111-8111-111111111111 \
  --reviewer 44444444-4444-4444-8444-444444444444 \
  --assignment eligible --frequency quarterly
```

| Option | Values | Default |
| --- | --- | --- |
| `--assignment` | `all`, `active`, `eligible` | `all` |
| `--frequency` | `once`, `weekly`, `monthly`, `quarterly`, `halfyearly` | `once` |
| `--start` | `YYYY-MM-DD` | today (UTC) |
| `--duration` | days each review stays open | 7, or 3 for weekly |
| `--end` | `YYYY-MM-DD`, stops a recurring series | no end |
| `--name` | review name | `Review: <role name>` |
| `--notify` | email reviewers at the start and send reminders | off |

Add `--apply` and the tool prints the plan again and asks you to type a phrase such as `POST 6dc91d1e188d`. The phrase is a hash of the tenant, the target and the payload, so it only confirms the plan you just read. A wrong phrase sends nothing. `delete` works the same way and rereads the review just before deleting, refusing if it changed.

Reviews created by this tool have automatic application of decisions and default decisions turned off. Email notifications are off unless you add `--notify`.

## Automate it

Read commands are built for scheduled checks as well as for people.

| Command | Exits with status 2 when |
| --- | --- |
| `coverage --fail-on-gaps` | any role has no review |
| `audit --fail-on LEVEL` | a finding is at least `high`, `medium` or `low` |
| `diff BASELINE --fail-on-new LEVEL` | a finding that severe appeared since the baseline |

Status 0 means the command ran and the condition did not trigger; status 1 means an error, with a short message on standard error.

Track drift against a saved baseline:

```bash
python app.py snapshot --assignments --deep --out baseline.json
# later, on a schedule
python app.py diff baseline.json --assignments --deep --fail-on-new high
```

`diff OLD.json --with NEW.json` compares two saved files without credentials or any network call.

## Use it on a live tenant

Leave out `--demo`. The tool signs in as an app registration with client credentials, read from the environment:

```text
AZURE_TENANT_ID=<directory UUID>
AZURE_CLIENT_ID=<application UUID>
AZURE_CLIENT_SECRET=<secret value>
```

Grant application permissions with admin consent, and no more than the work needs:

| You want to | Application permissions |
| --- | --- |
| List roles and assignments | `RoleManagement.Read.Directory` |
| Read reviews, instances, decisions and the schedule | `AccessReview.Read.All` |
| Run `overview`, `coverage`, `audit`, `report`, `snapshot`, `diff` | both of the above |
| Create or delete a review | `AccessReview.ReadWrite.All`, plus `RoleManagement.Read.Directory` to create |

A separate read-only app registration is enough for everything except `--apply`. Credentials are never read from files or arguments and never written to disk. The [operating guide](docs/operations.md) covers setup, licensing, review scopes, every finding and the network behavior in detail.

## Safety model

- **Writes are rare and explicit.** Two commands can write, both default to a dry run, and both need a typed phrase tied to the displayed plan.
- **One thing at a time.** One role per review, explicit reviewer UUIDs, no bulk creation. `suggest` prints commands; it does not run them.
- **Careful with the network.** Timeouts, a page limit, bounded retries of reads on throttling and dropped connections. A write whose outcome is unknown is never repeated automatically.
- **Careful with secrets and remote text.** Errors show a status and a hint, never a response body or a token. Names from the tenant are escaped before they reach your terminal, a CSV cell, the HTML report or a Markdown table.
- **Files are yours to protect.** Reports, exports and snapshots contain tenant data, and are never overwritten without `--force`.

## What it does not do

- It reviews **user assignments to directory roles**. Group membership, application access and Azure resource roles are out of scope; a review of a group that holds a role is listed, but is not counted as coverage of that role.
- Coverage means a review definition names the role. It does not prove the review is current or that its decisions were applied; `audit --deep` checks part of that.
- Findings are heuristics about review configuration. The tool has no list of privileged roles and does not rate roles by risk.
- `assignments` and the assignment counts cover direct active assignments. Eligible assignments and members of role-assignable groups are not counted.
- Schedule dates are computed locally from each review's recurrence and are estimates.
- Against a live tenant, only the role and assignment listings have been verified. The remaining commands are tested against the offline fixture and a local Graph simulator; see [VALIDATION.md](VALIDATION.md).

## Development

**153 automated tests, 99% statement coverage.** GitHub Actions runs them on Python 3.11, 3.12 and 3.13 on Linux and Windows, and also checks formatting, runtime dependency advisories and secrets. [CI runs](https://github.com/p4pryk/EntraIDAccessReviewTool/actions/workflows/ci.yml)

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest --cov=app --cov=report --cov=audit --cov=schedule --cov=entra_access_review --cov-fail-under=90
```

```text
app.py                  Commands, terminal output and change confirmation
entra_access_review.py  Graph client, review payloads, plans and the offline fixture client
audit.py                Findings and snapshot comparison
schedule.py             Upcoming review instances and the timeline
report.py               HTML and Markdown reports, CSV export and the tenant snapshot
examples/               Fictional tenant data and the scripted walkthrough
tests/                  Unit, CLI and loopback HTTP integration tests
docs/                   Operating guide and the sources of the images above
```

More: [operating guide](docs/operations.md) · [test results](VALIDATION.md) · [changelog](CHANGELOG.md) · [walkthrough transcript](examples/demo-transcript.txt) · [how the images are made](docs/visuals.md)
