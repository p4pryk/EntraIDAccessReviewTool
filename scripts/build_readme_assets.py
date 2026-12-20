"""Capture the offline CLI and generate self-contained screenshot source pages.

Run with the project virtual environment, then follow docs/visuals.md to capture PNGs.
No tenant data, network calls or image-generation service is used.
"""

import html
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
ROLE = "11111111-1111-4111-8111-111111111111"
REVIEWER = "44444444-4444-4444-8444-444444444444"


def capture(*args):
    """Run the real CLI with its terminal colors enabled, as an operator sees it."""
    env = {**os.environ, "FORCE_COLOR": "1"}
    env.pop("NO_COLOR", None)
    return subprocess.check_output(  # noqa: S603 - fixed local CLI, no shell
        [sys.executable, str(ROOT / "app.py"), "--demo", *args],
        cwd=ROOT,
        text=True,
        timeout=10,
        env=env,
        encoding="utf-8",
    )


def render(output):
    """Escape the capture, then map the CLI's own SGR color codes to CSS classes."""
    return re.sub(
        r"\x1b\[(\d+)m(.*?)\x1b\[0m", r'<span class="a\1">\2</span>', html.escape(output), flags=re.S
    )


def terminal(command, output, title="Offline demo", extra=""):
    return (
        f'<section class="terminal {extra}"><div class="bar"><span class="dots">● ● ●</span>'
        f'{html.escape(title)}</div><div class="content"><div class="command">'
        f"$ {html.escape(command)}</div><pre>{render(output)}</pre></div></section>"
    )


def page(name, title, body, height):
    style = (ASSETS / "theme.css").read_text(encoding="utf-8")
    output = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{style}</style>"
        f'<body style="min-height:{height}px"><main>{body}</main></body></html>'
    )
    (ASSETS / f"{name}.html").write_text(output, encoding="utf-8")


def history():
    """Three fictional baselines, so that trend and the report have something to plot."""
    sys.path.insert(0, str(ROOT))
    from audit import audit
    from entra_access_review import DemoClient, safe_json
    from report import snapshot

    folder = ROOT / "examples" / "history"
    folder.mkdir(exist_ok=True)
    paths = []
    for taken, roles, reviews in (("2026-04-17", 3, 0), ("2026-07-17", 4, 1), ("2026-10-17", 4, 3)):
        client = DemoClient()
        client.data["roles"] = client.data["roles"][:roles]
        client.data["reviews"] = client.data["reviews"][:reviews]
        data = snapshot(client, assignments=True, deep=True)
        saved = {
            "format": "entra-access-review-snapshot/1",
            "tenant": "DEMO — fictional tenant",
            "taken": taken,
            "data": data,
            "findings": audit(data, taken),
        }
        paths.append(folder / f"{taken}.json")
        paths[-1].write_text(safe_json(saved) + "\n", encoding="utf-8")
    return [str(path) for path in paths]


def run():
    saved = history()
    roles = capture("roles")
    gaps = capture("coverage", "--assignments")
    overview = capture("overview", "--assignments")
    decisions = capture("decisions", "33333333-3333-4333-8333-333333333333")
    findings = capture("audit", "--assignments", "--deep")
    timeline = capture("schedule", "--days", "180")
    capture(
        "report",
        "--assignments",
        "--deep",
        "--force",
        "--out",
        str(ASSETS / "report.html"),
        "--history",
        *saved,
    )
    reviews = capture("reviews")
    assignments = capture("assignments", "--role", ROLE)
    plan = capture(
        "create",
        "--role",
        ROLE,
        "--reviewer",
        REVIEWER,
        "--assignment",
        "eligible",
        "--frequency",
        "quarterly",
    )
    summary, payload = plan.split("\nFull change plan:\n", 1)
    footer = "<footer>Captured from the CLI · Fictional data · No login or tenant changes</footer>"
    hero = (
        '<div class="eyebrow"><span class="mark">E</span> ENTRA ID ACCESS REVIEW TOOL</div>'
        '<div class="hero"><div class="intro"><div class="tag">IDENTITY &amp; ACCESS GOVERNANCE</div>'
        "<h1>Inspect access.<br>Review scope.<br><em>Confirm changes.</em></h1>"
        "<p>A local Microsoft Graph CLI for deliberate<br>directory-role access reviews.</p>"
        '<div class="pills"><span>Audit findings</span><span>HTML report</span><span>Dry run by default</span><span>Offline demo</span></div>'
        '<div class="small">Python 3.11–3.13 · Microsoft Graph v1.0</div></div>'
        + terminal(
            "python app.py --demo overview --assignments", overview, "Tenant overview / fictional data"
        )
        + '</div><div class="bottom"><span>Explicit scope. Explicit reviewers. Explicit confirmation.</span>'
        "<span>p4pryk / EntraIDAccessReviewTool</span></div>"
    )
    page("readme-hero", "Entra ID Access Review Tool", hero, 760)
    inventory = (
        '<div class="eyebrow">01 / INSPECT</div><h2>See the roles. Trace the assignments.</h2>'
        '<p>Readable tables for people. Complete JSON records for scripts.</p><div class="stack">'
        + terminal("python app.py --demo roles", roles, "Directory role definitions")
        + terminal(
            "python app.py --demo assignments --role " + ROLE, assignments, "Direct active assignments"
        )
        + terminal("python app.py --demo reviews", reviews, "Review schedule definitions")
        + "</div>"
        + footer
    )
    page("inventory", "Inspect roles, assignments and review definitions", inventory, 900)
    cover = (
        '<div class="eyebrow">02 / FIND THE GAPS</div><h2>Know which roles nobody reviews.</h2>'
        "<p>Every role matched to the reviews that target it. Every decision, with its reviewer and reason.</p>"
        '<div class="stack">'
        + terminal("python app.py --demo coverage --assignments", gaps, "Review coverage by role")
        + terminal(
            "python app.py --demo decisions 33333333-3333-4333-8333-333333333333",
            decisions,
            "Reviewer decisions for the latest instance",
        )
        + "</div>"
        + footer
    )
    page("coverage", "Find roles without an access review", cover, 900)
    checks = (
        '<div class="eyebrow">03 / AUDIT</div><h2>See what needs attention, and when.</h2>'
        "<p>Findings ranked by severity, each with its next step. A timeline of the reviews ahead.</p>"
        '<div class="stack">'
        + terminal(
            "python app.py --demo audit --assignments --deep", findings, "Findings / most severe first"
        )
        + terminal("python app.py --demo schedule --days 180", timeline, "Upcoming review instances")
        + terminal(
            "python app.py --demo trend examples/history/*.json",
            capture("trend", *saved),
            "Coverage and findings across saved snapshots",
        )
        + "</div>"
        + footer
    )
    page("audit", "Audit findings and the review schedule", checks, 900)
    preview = (
        '<div class="eyebrow">04 / PREVIEW</div><h2>Understand the change before it happens.</h2>'
        "<p>One role. Explicit reviewers. A tenant-bound confirmation phrase.</p>"
        '<div class="preview-grid"><div>'
        + terminal(
            "python app.py --demo create --role … --reviewer …\n  --assignment eligible --frequency quarterly",
            summary,
            "Change summary / excerpt",
            "summary",
        )
        + '<div class="note"><b>Dry run is the default.</b><p>Adding --apply prints the plan again and asks for the exact confirmation phrase.</p>'
        "<b>Automatic access removal is disabled.</b><p>Review decisions require a separate administrator action to take effect.</p></div></div>"
        + terminal("Full change plan", payload, "Payload / complete output", "payload")
        + "</div>"
        + footer
    )
    page("change-preview", "Preview a scoped access review", preview, 900)
    print("Generated 5 visual source pages and the demo HTML report from real offline CLI output.")


if __name__ == "__main__":
    run()
