"""Local terminal UI. Mutations always start with a printable dry-run plan."""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from datetime import date, datetime, timezone

from entra_access_review import (
    AUTH_MODES,
    CLOUDS,
    LONGEST_REVIEW,
    ROLES,
    DemoClient,
    GraphClient,
    ReviewError,
    __version__,
    apply_plan,
    cloud_endpoints,
    confirmation,
    create_plan,
    delete_plan,
    env_guid,
    get_token,
    guid,
    read_limited_text,
    remind_plan,
    reviews_for_role,
    role_kind,
    safe_json,
    sanitize_text,
    scope_text,
    schedule_label,
    stop_plan,
    update_plan,
)
from audit import CHECKS, SEVERITIES, audit, compare, reviewer_ids, reviewer_load, select, trend, worst
from policy import apply_policy, load_policy
from schedule import lane, ruler, upcoming
from report import (
    DECISION_LABELS,
    DECISIONS,
    csv_text,
    deepen,
    html_report,
    latest_instance,
    markdown_report,
    md_table,
    sarif_report,
    snapshot,
    tally,
)


def parser():
    root = argparse.ArgumentParser(
        description="Microsoft Entra ID Access Review Tool",
        epilog="Start with: python app.py --demo overview",
    )
    root.add_argument("--demo", action="store_true", help="Fictional data; no login or network")
    root.add_argument("--version", action="version", version=f"entra-access-review {__version__}")
    root.add_argument(
        "--cloud",
        choices=tuple(CLOUDS),
        default=None,
        help="Entra cloud environment (default: AZURE_CLOUD or global)",
    )
    root.add_argument(
        "--auth",
        choices=AUTH_MODES,
        default=None,
        help="Authentication mode: auto, secret, oidc, certificate, or device-code",
    )
    root.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Terminal colors; auto colors only an interactive terminal",
    )
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")
    overview = commands.add_parser("overview", help="Tenant summary: roles, reviews and coverage gaps")
    roles = commands.add_parser("roles", help="List role definitions (no risk classification)")
    roles.add_argument("--search", metavar="TEXT", help="Only roles whose name contains TEXT")
    roles.add_argument("--type", choices=("builtin", "custom"), help="Only built-in or custom roles")
    assignments = commands.add_parser("assignments", help="List direct active assignments by principal UUID")
    assignments.add_argument("--role", required=True, type=guid)
    assignments.add_argument(
        "--eligible", action="store_true", help="Also include PIM eligible assignments for this role"
    )
    assignments.add_argument(
        "--resolve-names",
        action="store_true",
        help="Resolve principal names/types via directoryObjects/getByIds (needs User/Group/Directory.Read.All)",
    )
    reviews = commands.add_parser("reviews", help="List review schedule definitions")
    reviews.add_argument("--status", metavar="STATUS", help="Only this status, e.g. InProgress")
    reviews.add_argument("--role", type=guid, help="Only reviews whose scope names this role UUID")
    gaps = commands.add_parser("coverage", help="Show which roles have a review and which do not")
    gaps.add_argument("--gaps", action="store_true", help="Only roles without any review")
    gaps.add_argument(
        "--fail-on-gaps", action="store_true", help="Exit with status 2 when a role has no review"
    )
    for command in (overview, gaps):
        command.add_argument(
            "--assignments",
            action="store_true",
            help="Count direct active assignments per role",
        )
        command.add_argument(
            "--eligible",
            action="store_true",
            help="Count PIM eligible assignments per role",
        )
    details = commands.add_parser("details", help="Read a definition and its instances")
    details.add_argument("review_id", type=guid)
    decisions = commands.add_parser("decisions", help="List reviewer decisions for one review instance")
    decisions.add_argument("review_id", type=guid)
    decisions.add_argument("--instance", type=guid, help="Instance UUID; defaults to the latest instance")
    decisions.add_argument("--decision", choices=DECISIONS, help="Only items with this decision")
    checks = commands.add_parser("audit", help="List findings: gaps, risky settings, overdue decisions")
    checks.add_argument("--assignments", action="store_true", help="Add checks that need assignment lists")
    checks.add_argument("--eligible", action="store_true", help="Include PIM eligible assignments in checks")
    checks.add_argument("--deep", action="store_true", help="Add checks that need instances and decisions")
    checks.add_argument("--severity", choices=SEVERITIES, help="Only findings at least this severe")
    checks.add_argument("--only", action="append", metavar="CHECK", help="Only this check; repeatable")
    checks.add_argument("--ignore", action="append", metavar="CHECK", help="Skip this check; repeatable")
    checks.add_argument("--checks", action="store_true", help="List every check and exit; no requests")
    checks.add_argument(
        "--fail-on", choices=SEVERITIES, help="Exit with status 2 on a finding at least this severe"
    )
    plan = commands.add_parser("schedule", help="Show when reviews open next, as a timeline")
    plan.add_argument("--days", type=int, default=180, metavar="N", help="Window length (default 180)")
    plan.add_argument("--role", type=guid, help="Only reviews whose scope names this role UUID")
    hints = commands.add_parser("suggest", help="Print dry-run create commands for roles without a review")
    hints.add_argument("--reviewer", action="append", type=guid, help="User UUID to put in the commands")
    hints.add_argument(
        "--frequency", choices=("once", "weekly", "monthly", "quarterly", "halfyearly"), default="quarterly"
    )
    hints.add_argument("--assignments", action="store_true", help="Most-assigned roles first")
    hints.add_argument(
        "--eligible", action="store_true", help="Include PIM eligible assignments when ranking"
    )
    keep = commands.add_parser("snapshot", help="Save roles, reviews and findings to a JSON baseline")
    keep.add_argument("--out", required=True, metavar="FILE")
    keep.add_argument("--force", action="store_true", help="Replace FILE if it already exists")
    delta = commands.add_parser("diff", help="Compare a saved baseline with now, or with another baseline")
    delta.add_argument("baseline", metavar="BASELINE.json")
    delta.add_argument("--with", dest="other", metavar="OTHER.json", help="Compare two files; no Graph calls")
    delta.add_argument("--json", action="store_true", help="Output JSON only for scripts")
    delta.add_argument(
        "--fail-on-new", choices=SEVERITIES, help="Exit with status 2 on a new finding at least this severe"
    )
    for command in (keep, delta):
        command.add_argument("--assignments", action="store_true", help="Include assignment checks")
        command.add_argument("--eligible", action="store_true", help="Include PIM eligible assignment checks")
        command.add_argument("--deep", action="store_true", help="Include instance and decision checks")
    dossier = commands.add_parser("role", help="Everything about one role: assignments, reviews, findings")
    dossier.add_argument("role_id", type=guid)
    dossier.add_argument("--eligible", action="store_true", help="Include PIM eligible assignments")
    dossier.add_argument(
        "--resolve-names",
        action="store_true",
        help="Resolve principal names/types via directoryObjects/getByIds",
    )
    dossier.add_argument("--deep", action="store_true", help="Add instance and decision checks")
    dossier.add_argument("--json", action="store_true", help="Output JSON only for scripts")
    people = commands.add_parser("reviewers", help="Reviewer workload: reviews, open items, conflicts")
    people.add_argument(
        "--assignments", action="store_true", help="Detect reviewers who hold a reviewed role"
    )
    people.add_argument(
        "--eligible", action="store_true", help="Detect reviewers who hold PIM eligible access to a role"
    )
    people.add_argument(
        "--resolve-names",
        action="store_true",
        help="Resolve reviewer display names via directoryObjects/getByIds",
    )
    people.add_argument("--deep", action="store_true", help="Count open decision items and resolve names")
    history = commands.add_parser("trend", help="Coverage and findings over time from saved snapshots")
    history.add_argument("snapshots", nargs="+", metavar="SNAPSHOT.json")
    for command in (
        overview,
        roles,
        reviews,
        gaps,
        assignments,
        details,
        decisions,
        checks,
        plan,
        people,
        history,
    ):
        output = command.add_mutually_exclusive_group()
        output.add_argument("--json", action="store_true", help="Output JSON only for scripts")
        if command in (overview, details):
            continue
        output.add_argument("--csv", action="store_true", help="Output CSV only for spreadsheets")
        output.add_argument("--md", action="store_true", help="Output a Markdown table only")
        if command is checks:
            output.add_argument(
                "--sarif", action="store_true", help="Output SARIF v2.1.0 for CI code scanning"
            )
        command.add_argument("--out", metavar="FILE", help="Write --json, --csv, --md or --sarif to FILE")
        command.add_argument("--force", action="store_true", help="Replace FILE if it already exists")
        command.add_argument("--sort", metavar="COLUMN", help="Sort by a column title, e.g. 'role id'")
        command.add_argument("--desc", action="store_true", help="Sort descending")
        command.add_argument("--limit", type=int, metavar="N", help="Show at most N rows")
        command.add_argument("--wide", action="store_true", help="Never shorten long table cells")
    report = commands.add_parser("report", help="Write a self-contained HTML coverage report")
    report.add_argument("--out", metavar="FILE", help="Default: access-review-report.html or .md")
    report.add_argument("--format", choices=("html", "md"), help="Default: by FILE extension, otherwise html")
    report.add_argument("--title", help="Report heading (default: 'Role review coverage')")
    report.add_argument("--open", action="store_true", help="Open the report in the default browser")
    report.add_argument(
        "--history", nargs="+", metavar="SNAPSHOT.json", help="Add a coverage trend from saved snapshots"
    )
    report.add_argument(
        "--days", type=int, default=180, metavar="N", help="Upcoming-review window (default 180)"
    )
    report.add_argument("--force", action="store_true", help="Replace FILE if it already exists")
    report.add_argument("--assignments", action="store_true", help="Count direct assignments per role")
    report.add_argument("--eligible", action="store_true", help="Count PIM eligible assignments per role")
    report.add_argument(
        "--deep", action="store_true", help="Add each review's latest instance and decision progress"
    )
    for command in (overview, checks, keep, delta, report, dossier):
        command.add_argument(
            "--policy", metavar="FILE", help="TOML/JSON policy file for critical roles and exceptions"
        )
    create = commands.add_parser("create", help="Preview a review for ONE role; dry-run by default")
    create.add_argument("--role", required=True, type=guid)
    create.add_argument(
        "--reviewer",
        action="append",
        type=guid,
        help="Reviewer user UUID; repeat for multiple reviewers",
    )
    create.add_argument(
        "--reviewer-group",
        action="append",
        type=guid,
        help="Reviewer group UUID (transitive user members); repeatable",
    )
    create.add_argument(
        "--fallback-reviewer",
        action="append",
        type=guid,
        help="Fallback reviewer user UUID when primary reviewers cannot decide; repeatable",
    )
    create.add_argument("--assignment", choices=("all", "active", "eligible"), default="all")
    create.add_argument(
        "--frequency", choices=("once", "weekly", "monthly", "quarterly", "halfyearly"), default="once"
    )
    create.add_argument("--start", help="YYYY-MM-DD; defaults to UTC today (fixed in demo)")
    create.add_argument("--end", help="YYYY-MM-DD; end a recurring series (default: no end)")
    create.add_argument("--duration", type=int, metavar="DAYS", help="Days each review stays open")
    create.add_argument("--name", help="Review name (default: 'Review: <role name>')")
    create.add_argument(
        "--notify", action="store_true", help="Email reviewers at start and send reminders (default: off)"
    )
    update = commands.add_parser(
        "update", help="Preview an in-place PUT of ONE review definition; dry-run by default"
    )
    update.add_argument("review_id", type=guid)
    update.add_argument("--reviewer", action="append", type=guid, help="Replace reviewers with user UUID(s)")
    update.add_argument(
        "--reviewer-group", action="append", type=guid, help="Replace reviewers with group UUID(s)"
    )
    update.add_argument(
        "--fallback-reviewer", action="append", type=guid, help="Replace fallback reviewer user UUID(s)"
    )
    update.add_argument("--name", help="New review display name")
    update.add_argument("--duration", type=int, metavar="DAYS", help="New instance duration in days (1-180)")
    mail = update.add_mutually_exclusive_group()
    mail.add_argument("--notify", dest="notify", action="store_true", default=None, help="Enable emails")
    mail.add_argument("--no-notify", dest="notify", action="store_false", help="Disable emails")
    remind = commands.add_parser(
        "remind", help="Preview sending a reminder for an InProgress review instance; dry-run by default"
    )
    remind.add_argument("review_id", type=guid)
    remind.add_argument("--instance", type=guid, help="Instance UUID; defaults to the latest instance")
    stop = commands.add_parser(
        "stop", help="Preview stopping an InProgress review instance early; dry-run by default"
    )
    stop.add_argument("review_id", type=guid)
    stop.add_argument("--instance", type=guid, help="Instance UUID; defaults to the latest instance")
    delete = commands.add_parser("delete", help="Preview deletion of ONE entire review series")
    delete.add_argument("review_id", type=guid)
    for command in (create, update, remind, stop, delete):
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help="Require typed confirmation after preview")
        mode.add_argument("--dry-run", action="store_true", help="Explicitly preview only (the default)")
    return root


COLORS = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "cyan": "36"}
STATUS_COLORS = {
    "InProgress": "cyan",
    "Completed": "green",
    "Applied": "green",
    "Reviewed": "yellow",
    "NotStarted": "dim",
    "Covered": "green",
    "Approve": "green",
    "Deny": "red",
    "DontKnow": "yellow",
    "NotReviewed": "dim",
    "NO REVIEW": "yellow",
}


def use_color(stream, choice="auto"):
    """Color only for people: a terminal, or an explicit request. NO_COLOR beats FORCE_COLOR."""
    if choice != "auto":
        return choice == "always"
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return bool(getattr(stream, "isatty", lambda: False)())


def paint(value, color, enabled):
    return f"\x1b[{COLORS[color]}m{value}\x1b[0m" if enabled and color in COLORS else value


def text(value):
    """Keep remote text on one line and escape terminal controls."""
    return safe_json(str(value))[1:-1]


def unicode_ok():
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    return encoding.startswith("utf")


def table(rows, columns, *, color=False, noun="result", wide=False):
    """Columns are (title, key, width limit[, color]); "status" colors by cell value."""
    if not rows:
        print("No results.")
        return
    columns = [(*column, None)[:4] for column in columns]
    cells = [[text(row.get(key, "-")) for _, key, _, _ in columns] for row in rows]
    widths = [
        min(10**6 if wide else limit, max(len(title), *(len(row[i]) for row in cells)))
        for i, (title, _, limit, _) in enumerate(columns)
    ]

    def fit(value, width):
        return (value if len(value) <= width else value[: width - 3] + "...").ljust(width)

    def line(values, styles):
        parts = [
            paint(fit(v, w), STATUS_COLORS.get(v, "") if style == "status" else style or "", color)
            for v, w, style in zip(values, widths, styles, strict=True)
        ]
        return "  ".join(parts).rstrip()

    print(line([title for title, _, _, _ in columns], ["bold"] * len(columns)))
    rule = "─" if unicode_ok() else "-"
    print(paint("  ".join(rule * width for width in widths), "dim", color))
    for row in cells:
        print(line(row, [style for _, _, _, style in columns]))
    print(paint(f"\n{len(rows)} {noun}(s). Use --json for complete records.", "dim", color))


def field(label, value, color=False, style=""):
    print("  " + paint(label.ljust(13), "dim", color) + paint(value, style, color))


ROLE_IN_QUERY = re.compile(r"roledefinitions/([0-9a-f-]{36})|roledefinitionid eq '([0-9a-f-]{36})'")


def role_of(review):
    """Role UUID named by a role-scoped review, or '-' for other scopes such as groups."""
    match = ROLE_IN_QUERY.search(scope_text(review))
    if match:
        try:
            return guid(match.group(1) or match.group(2))
        except ReviewError:
            pass
    return "-"


def day(value):
    return text(str(value)[:10]) if value else "-"


def review_details(review, color):
    settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
    recurrence = settings.get("recurrence") if isinstance(settings.get("recurrence"), dict) else {}
    span = recurrence.get("range") if isinstance(recurrence.get("range"), dict) else {}
    reviewers = review.get("reviewers") if isinstance(review.get("reviewers"), list) else []
    fallbacks = review.get("fallbackReviewers") if isinstance(review.get("fallbackReviewers"), list) else []
    status = text(review.get("status", "-"))
    scope = review.get("scope") if isinstance(review.get("scope"), dict) else {}
    print(paint(text(review.get("displayName", "Unnamed review")), "bold", color))
    field("Review ID", text(review.get("id", "-")), color)
    field("Status", status, color, STATUS_COLORS.get(status, ""))
    field("Role", role_of(review), color)
    field("Scope", text(scope.get("query", "-")), color)
    schedule = text(schedule_label(review))
    if span.get("startDate"):
        schedule += " / starts " + text(span["startDate"])
    field("Schedule", schedule, color)
    if "instanceDurationInDays" in settings:
        field("Duration", text(settings["instanceDurationInDays"]) + " days per review", color)
    field("Reviewers", f"{len(reviewers)} explicit reviewer(s)", color)
    for reviewer in reviewers:
        if isinstance(reviewer, dict):
            field("", text(reviewer.get("query", "-")), color)
    if fallbacks:
        field("Fallback", f"{len(fallbacks)} fallback reviewer(s)", color)
        for fallback in fallbacks:
            if isinstance(fallback, dict):
                field("", text(fallback.get("query", "-")), color)
    if settings:

        def flag(key):
            return "ON" if settings.get(key) else "OFF"

        risky = settings.get("autoApplyDecisionsEnabled") or settings.get("defaultDecisionEnabled")
        field(
            "Safeguards",
            f"Auto-apply {flag('autoApplyDecisionsEnabled')} / default decision "
            f"{flag('defaultDecisionEnabled')} / email {flag('mailNotificationsEnabled')}",
            color,
            "yellow" if risky else "",
        )
    print("\n" + paint("Instances", "bold", color))
    rows = [
        {
            "status": instance.get("status", "-"),
            "start": day(instance.get("startDateTime")),
            "end": day(instance.get("endDateTime")),
            "id": instance.get("id", "-"),
        }
        for instance in review.get("instances", [])
    ]
    if not rows:
        print("No instances yet.")
        return
    table(
        rows,
        [("STATUS", "status", 16, "status"), ("START", "start", 10), ("END", "end", 10), ("ID", "id", 36)],
        color=color,
        noun="instance",
    )


def plan_summary(plan, color=False, existing=None):
    target = plan.get("target") or {}
    payload = plan.get("payload") or {}
    heading = target.get("displayName") or payload.get("displayName") or "Unnamed review"
    field("Target", text(heading), color, "bold")
    field("Tenant", plan["tenant"], color)  # local value: a validated UUID or the demo label
    if plan["method"] == "DELETE":
        field("Effect", "Delete the entire review series and its definition.", color, "red")
    elif plan["method"] in ("PUT", "PATCH"):
        field(
            "Effect",
            "Update review definition via PUT (applies to future instances; keeps series history).",
            color,
            "yellow",
        )
        changed = plan.get("changes") or sorted(payload)
        field("Fields", text(", ".join(changed)), color)
        if "reviewers" in changed and isinstance(payload.get("reviewers"), list):
            users = sum(str(r.get("query", "")).startswith("/users/") for r in payload["reviewers"])
            groups = len(payload["reviewers"]) - users
            parts = ([f"{users} user(s)"] if users else []) + ([f"{groups} group(s)"] if groups else [])
            field("Reviewers", ", ".join(parts), color)
        if "fallbackReviewers" in changed and isinstance(payload.get("fallbackReviewers"), list):
            field("Fallback", f"{len(payload['fallbackReviewers'])} explicit user(s)", color)
    elif plan.get("action") == "sendReminder":
        field("Effect", "Send reminder emails to reviewers for this InProgress instance.", color, "cyan")
        field("Instance", text(target.get("instanceId", "-")), color)
        field("Ends", day(target.get("endDateTime")), color)
        field("Reviewers", f"{target.get('reviewers', 0)} configured reviewer entry(ies)", color)
    elif plan.get("action") == "stop":
        field("Effect", "Stop this InProgress review instance early.", color, "yellow")
        field("Instance", text(target.get("instanceId", "-")), color)
        field("Ends", day(target.get("endDateTime")), color)
        if target.get("autoApply"):
            field(
                "Safeguards",
                "WARNING: autoApplyDecisionsEnabled is ON — stopping applies decisions automatically!",
                color,
                "red",
            )
        else:
            field(
                "Safeguards",
                "Auto-apply is OFF; decisions will not be applied automatically.",
                color,
                "green",
            )
    else:
        settings = payload["settings"]
        recurrence = settings["recurrence"]
        field("Scope", text(payload["scope"]["query"]), color)
        span = recurrence["range"]
        ends = f" / until {span['endDate']}" if span.get("endDate") and recurrence.get("pattern") else ""
        if recurrence.get("pattern") and not ends:
            ends = " / no end date"
        field("Schedule", f"{schedule_label(payload)} / starts {span['startDate']}{ends}", color)
        day_of_month = (recurrence.get("pattern") or {}).get("dayOfMonth")
        if isinstance(day_of_month, int) and day_of_month > 28:
            field(
                "Note",
                f"Day {day_of_month} is missing in some months; prefer a start on days 1-28.",
                color,
                "yellow",
            )
        field("Duration", f"{settings['instanceDurationInDays']} days per review", color)
        users = sum(str(r.get("query", "")).startswith("/users/") for r in payload["reviewers"])
        groups = len(payload["reviewers"]) - users
        if groups == 0:
            rev_label = f"{users} explicit user(s)"
        elif users == 0:
            rev_label = f"{groups} explicit group(s)"
        else:
            rev_label = f"{users} explicit user(s), {groups} group(s)"
        field("Reviewers", rev_label, color)
        if "fallbackReviewers" in payload:
            field("Fallback", f"{len(payload['fallbackReviewers'])} explicit user(s)", color)
        email = "ON" if settings["mailNotificationsEnabled"] else "OFF"
        field("Safeguards", f"Auto-apply OFF / default decision OFF / email {email}", color, "green")
        if existing is None:
            field("Existing", "Not checked: review list unavailable. Check for duplicates.", color, "yellow")
        elif existing:
            field(
                "Existing",
                f"WARNING: {len(existing)} review(s) already target this role: "
                + ", ".join(text(r.get("id", "-")) for r in existing[:3]),
                color,
                "yellow",
            )
        else:
            field("Existing", "No review targets this role yet.", color)
    field("Confirmation", confirmation(plan), color, "cyan")
    print("\nFull change plan:")


def meter(done, total, color, tone="green", width=20):
    """A text progress bar; block glyphs only where the stream can encode them."""
    filled = round(width * done / total) if total else 0
    full, rest = ("█", "░") if unicode_ok() else ("#", ".")
    return paint(full * filled, tone, color) + paint(rest * (width - filled), "dim", color)


def order_rows(args, raw, shown, columns):
    """Apply --sort, --desc and --limit consistently across all list and SARIF outputs."""
    pairs = list(zip(raw, shown, strict=True))
    if getattr(args, "sort", None):
        wanted = args.sort.casefold().replace("_", " ").strip()
        key = next((key for title, key, *_ in columns if title.casefold() == wanted), None)
        if key is None:
            names = ", ".join(title.lower() for title, *_ in columns)
            raise ReviewError(f"Unknown sort column. Choose one of: {names}.")

        def blank(value):
            return value is None or value in ("", "-")

        values = [row.get(key) for _, row in pairs if not blank(row.get(key))]
        numeric = bool(values) and all(isinstance(v, int) and not isinstance(v, bool) for v in values)
        filled = [pair for pair in pairs if not blank(pair[1].get(key))]
        filled.sort(
            key=lambda pair: pair[1].get(key) if numeric else str(pair[1].get(key)).casefold(),
            reverse=args.desc,
        )
        # Rows without a value stay last whichever way the column is sorted.
        pairs = filled + [pair for pair in pairs if blank(pair[1].get(key))]
    limit = getattr(args, "limit", None)
    if limit is not None:
        if limit < 1:
            raise ReviewError("--limit must be at least 1.")
        pairs = pairs[:limit]
    return [pair[0] for pair in pairs], [pair[1] for pair in pairs]


def emit(args, raw, shown, columns, color, noun, note=None):
    """One place for sorting, limiting and the three output modes of every list command."""
    raw, shown = order_rows(args, raw, shown, columns)
    out = getattr(args, "out", None)
    if machine(args):
        if args.json:
            body = safe_json(raw) + "\n"
        elif args.csv:
            body = csv_text(shown, [(title, key) for title, key, *_ in columns])
        else:
            headers = [title.capitalize() for title, *_ in columns]
            body = md_table(
                headers, [[row.get(key) for _, key, *_ in columns] for row in shown], "No results."
            )
        if out:
            save(out, body, args.force)
            print(f"Wrote {len(raw)} {noun}(s) to {out}", file=sys.stderr)
        else:
            print(body, end="")
        return
    if out:
        raise ReviewError("Use --out together with --json, --csv or --md.")
    if note:
        print(note + "\n")
    table(shown, columns, color=color, noun=noun, wide=getattr(args, "wide", False))


def machine(args):
    """True for output meant for another program: no banner, no color, no hints."""
    return bool(
        args.json
        or getattr(args, "csv", False)
        or getattr(args, "md", False)
        or getattr(args, "sarif", False)
    )


def refuse_existing(path, force, noun="Output file"):
    """Fail early, before any Graph request, when FILE exists (or is a dangling link)."""
    target = Path(path)
    if not force and (target.exists() or target.is_symlink()):
        raise ReviewError(f"{noun} already exists. Choose another --out or add --force.")


def save(path, body, force, noun="Output file"):
    """Write an export. Never replace a file silently; never leak OS error text."""
    refuse_existing(path, force, noun)
    try:
        # Mode "x" creates the file atomically, so nothing that appeared since the check
        # above (or a dangling symlink) is overwritten. newline="" keeps CSV row endings
        # identical on every platform.
        with Path(path).open("w" if force else "x", encoding="utf-8", newline="") as handle:
            handle.write(body)
    except FileExistsError:
        raise ReviewError(f"{noun} already exists. Choose another --out or add --force.") from None
    except OSError:
        raise ReviewError("Could not write the output file. Check the --out path.") from None


SEVERITY_COLORS = {"high": "red", "medium": "yellow", "low": "cyan"}


def severity_line(findings, color):
    counts = {level: sum(item["severity"] == level for item in findings) for level in SEVERITIES}
    return " / ".join(
        paint(f"{n} {level}", SEVERITY_COLORS[level] if n else "dim", color) for level, n in counts.items()
    )


def show_checks(args, color):
    rows = [
        {"code": code, "severity": severity, "title": title, "needs": needs or "-"}
        for code, (severity, title, needs) in CHECKS.items()
    ]
    columns = [
        ("CHECK", "code", 24),
        ("SEVERITY", "severity", 11),
        ("FINDING", "title", 46),
        ("NEEDS", "needs", 13),
    ]
    emit(args, rows, rows, columns, color, "check")


def format_principal(info):
    if not info:
        return "-"
    name = info.get("displayName") or "-"
    upn = info.get("userPrincipalName") or ""
    return f"{name} ({upn})" if upn else name


def show_role(args, client, color):
    role_id = args.role_id
    role = client.request("GET", f"{ROLES}/{role_id}")
    if guid(role.get("id")) != role_id:
        raise ReviewError("Graph returned a different role.")
    assigned = client.assignments(role_id)
    eligible = client.eligible_assignments(role_id) if args.eligible else None
    matching = reviews_for_role(client.reviews(), role_id)
    if args.deep:
        deepen(client, matching)
    active_principals = {str(a.get("principalId")).lower() for a in assigned if a.get("principalId")}
    elig_principals = (
        {str(a.get("principalId")).lower() for a in eligible if a.get("principalId")}
        if eligible is not None
        else set()
    )
    resolved = client.resolve_principals(active_principals | elig_principals) if args.resolve_names else {}
    row = {
        "role": role,
        "reviews": matching,
        "covered": bool(matching),
        "assignments": len(assigned),
        "principals": sorted(active_principals | elig_principals),
    }
    if eligible is not None:
        row["eligibleAssignments"] = len(eligible)
        row["eligiblePrincipals"] = sorted(elig_principals)
    data = {"roles": [role], "reviews": matching, "coverage": [row]}
    findings, suppressed = evaluate_findings(data, args)
    ahead = upcoming(matching, today(args), 365)
    if args.json:
        extra = {"assignmentList": assigned, "findings": findings, "upcoming": [r["opens"] for r in ahead]}
        if eligible is not None:
            extra["eligibleAssignmentList"] = eligible
        if args.resolve_names:
            extra["resolvedPrincipals"] = resolved
        print(safe_json({**data, **extra}))
        return
    reviewers = {user.lower() for review in matching for user in reviewer_ids(review)}
    print(paint(text(role.get("displayName", "Unnamed role")), "bold", color))
    field("Role ID", role_id, color)
    field("Type", role_kind(role) or "-", color)
    state = f"Covered by {len(matching)} review(s)" if matching else "NO REVIEW"
    field("Coverage", state, color, "green" if matching else "yellow")
    field(
        "Next review",
        f"{ahead[0]['opens']} (in {ahead[0]['inDays']} days)" if ahead else "none scheduled",
        color,
    )
    field("Findings", severity_line(findings, color), color)
    print("\n" + paint(f"DIRECT ASSIGNMENTS ({len(assigned)})", "bold", color))
    shown = [
        {
            **a,
            "principalName": format_principal(resolved.get(str(a.get("principalId", "")).lower())),
            "principalType": (resolved.get(str(a.get("principalId", "")).lower()) or {}).get("type", "-"),
            "note": "also a reviewer of this role"
            if str(a.get("principalId", "")).lower() in reviewers
            else "-",
        }
        for a in assigned
    ]
    columns = (
        [("PRINCIPAL", "principalName", 34), ("KIND", "principalType", 16)] if args.resolve_names else []
    ) + [
        ("PRINCIPAL ID", "principalId", 36),
        ("DIRECTORY SCOPE", "directoryScopeId", 40 if args.resolve_names else 56),
        ("NOTE", "note", 28),
    ]
    table(shown, columns, color=color, noun="assignment")
    if eligible is not None:
        print("\n" + paint(f"PIM ELIGIBLE ASSIGNMENTS ({len(eligible)})", "bold", color))
        shown_el = [
            {
                **a,
                "principalName": format_principal(resolved.get(str(a.get("principalId", "")).lower())),
                "principalType": (resolved.get(str(a.get("principalId", "")).lower()) or {}).get("type", "-"),
                "expires": day(a.get("endDateTime")) if a.get("endDateTime") else "permanent",
                "note": "also a reviewer of this role"
                if str(a.get("principalId", "")).lower() in reviewers
                else "-",
            }
            for a in eligible
        ]
        el_columns = (
            [("PRINCIPAL", "principalName", 34), ("KIND", "principalType", 16)] if args.resolve_names else []
        ) + [
            ("PRINCIPAL ID", "principalId", 36),
            ("DIRECTORY SCOPE", "directoryScopeId", 40),
            ("EXPIRES", "expires", 10),
            ("NOTE", "note", 28),
        ]
        table(shown_el, el_columns, color=color, noun="eligible assignment")
    print("\n" + paint(f"REVIEWS ({len(matching)})", "bold", color))
    opens = {}
    for item in ahead:
        opens.setdefault(str(item["review"].get("id")), item["opens"])
    shown = [{**r, "schedule": schedule_label(r), "next": opens.get(str(r.get("id")), "-")} for r in matching]
    columns = [
        ("REVIEW", "displayName", 38),
        ("STATUS", "status", 16, "status"),
        ("SCHEDULE", "schedule", 18),
        ("NEXT OPENS", "next", 10),
        ("REVIEW ID", "id", 36),
    ]
    table(shown, columns, color=color, noun="review")
    print("\n" + paint(f"FINDINGS ({len(findings)})", "bold", color))
    if not findings:
        print(paint("Nothing to report for the checks that ran.", "green", color))
    for item in findings:
        tag = paint(item["severity"].upper().ljust(7), SEVERITY_COLORS[item["severity"]], color)
        print(f"  {tag} {text(item['title'])}: {text(item['detail'])}")
    if suppressed:
        print(
            paint(f"\n{len(suppressed)} finding(s) suppressed by active policy exception(s).", "dim", color)
        )
    if not args.deep:
        print(paint("\nAdd --deep to check instances and decisions.", "dim", color))


def show_reviewers(args, client, color):
    rows = reviewer_load(
        snapshot(client, assignments=args.assignments, eligible=args.eligible, deep=args.deep)
    )
    if args.resolve_names and rows:
        resolved = client.resolve_principals([row["id"] for row in rows])
        for row in rows:
            info = resolved.get(str(row["id"]).lower())
            name = format_principal(info)
            if name != "-":
                row["name"] = name
    shown = [{**row, "list": ", ".join(str(name) for name in row["reviews"])} for row in rows]
    columns = [
        ("REVIEWER", "name", 34 if args.resolve_names else 26),
        ("REVIEWER ID", "id", 36),
        ("REVIEWS", "count", 7),
        ("OPEN ITEMS", "open", 10),
        ("HOLDS ROLE", "conflicts", 10),
    ]
    if machine(args):
        columns.append(("REVIEW NAMES", "list", 0))
    note = (
        "Users named directly as reviewers; names resolved via directoryObjects/getByIds."
        if args.resolve_names
        else "Users named directly as reviewers. Names appear only where a decision record carries them."
    )
    emit(args, rows, shown, columns, color, "reviewer", note)
    if not machine(args) and not (args.assignments and args.deep):
        print(paint("Add --assignments and --deep for conflicts, open items and names.", "dim", color))


def load_history(paths, tenant=None):
    """Snapshots for one tenant only: a trend that mixes tenants would be meaningless."""
    saved = [load_baseline(path) for path in paths]
    tenants = {str(item.get("tenant")) for item in saved} | ({str(tenant)} if tenant else set())
    if len(tenants) > 1:
        raise ReviewError("The snapshots belong to different tenants.")
    return saved


def show_trend(args, color):
    rows = trend(load_history(args.snapshots))
    columns = [
        ("TAKEN", "taken", 10),
        ("COVERAGE %", "percent", 10),
        ("COVERED", "covered", 7),
        ("ROLES", "roles", 5),
        ("REVIEWS", "reviews", 7),
        ("HIGH", "high", 4),
        ("MEDIUM", "medium", 6),
        ("LOW", "low", 3),
    ]
    if machine(args) or args.sort or args.limit is not None:
        emit(args, rows, rows, columns, color, "snapshot")
        return
    if args.out:
        raise ReviewError("Use --out together with --json, --csv or --md.")
    print(paint("TREND", "bold", color) + f"  {len(rows)} snapshot(s)\n")
    header = f"{'TAKEN':<10}  {'COVERAGE':<25}  {'ROLES':<7}  {'REVIEWS':<7}  FINDINGS"
    print(paint(header, "bold", color))
    for row in rows:
        tone = "green" if row["covered"] == row["roles"] else "yellow"
        bar = meter(row["covered"], row["roles"], color, tone)
        share = f"{row['covered']}/{row['roles']}"
        counts = " / ".join(
            paint(f"{row[level]} {level}", SEVERITY_COLORS[level] if row[level] else "dim", color)
            for level in SEVERITIES
        )
        print(
            f"{text(row['taken']):<10}  {bar} {row['percent']:>3}%  {share:<7}  {row['reviews']:<7}  {counts}"
        )
    if len(rows) > 1:
        first, last = rows[0], rows[-1]
        delta = last["percent"] - first["percent"]
        words = "unchanged" if not delta else f"{'up' if delta > 0 else 'down'} {abs(delta)} points"
        change = f"\nCoverage {words} since {text(first['taken'])}; high findings {first['high']} to {last['high']}."
        print(paint(change, "green" if delta > 0 else "yellow" if delta < 0 else "dim", color))


def evaluate_findings(data, args):
    """Run audit checks and apply any configured policy file. Returns (findings, suppressed)."""
    findings = audit(data, today(args))
    policy_path = getattr(args, "policy", None)
    if not policy_path:
        return findings, []
    return apply_policy(findings, data, load_policy(policy_path), today(args))


def show_audit(args, client, tenant, color):
    data = snapshot(client, assignments=args.assignments, eligible=args.eligible, deep=args.deep)
    findings, suppressed = evaluate_findings(data, args)
    findings = select(findings, args.only, args.ignore)
    failed = bool(args.fail_on) and worst(findings, args.fail_on)
    if args.severity:
        findings = [f for f in findings if SEVERITIES.index(f["severity"]) <= SEVERITIES.index(args.severity)]
    columns = [
        ("SEVERITY", "severity", 8),
        ("FINDING", "title", 44),
        ("SUBJECT", "subject", 38),
        ("SUBJECT ID", "subjectId", 36),
        ("DETAIL", "detail", 200),
        ("ACTION", "action", 200),
    ]
    if getattr(args, "sarif", False):
        findings, _ = order_rows(args, findings, findings, columns)
        body = (
            safe_json(
                sarif_report(
                    findings,
                    version=__version__,
                    tenant=tenant,
                    artifact_uri=getattr(args, "policy", None),
                )
            )
            + "\n"
        )
        if args.out:
            save(args.out, body, args.force)
            print(f"Wrote {len(findings)} finding(s) as SARIF to {args.out}", file=sys.stderr)
        else:
            print(body, end="")
        return 2 if failed else 0
    if machine(args) or args.sort or args.limit is not None:
        emit(
            args,
            findings,
            findings,
            columns[:4] if not machine(args) else columns,
            color,
            "finding",
        )
        return 2 if failed else 0
    if args.out:
        raise ReviewError("Use --out together with --json, --csv, --md or --sarif.")
    print(paint("AUDIT", "bold", color) + f"  {len(findings)} finding(s)   " + severity_line(findings, color))
    if not findings:
        print(paint("\nNothing to report for the checks that ran.", "green", color))
    arrow = "→" if unicode_ok() else "->"
    for item in findings:
        tag = paint(item["severity"].upper().ljust(7), SEVERITY_COLORS[item["severity"]], color)
        print(f"\n{tag} " + paint(text(item["title"]), "bold", color))
        subject = text(item["subject"]) + paint("  " + text(item["subjectId"]), "dim", color)
        for line in (subject, text(item["detail"]), paint(f"{arrow} " + text(item["action"]), "dim", color)):
            print("        " + line)
    if suppressed:
        print(
            paint(f"\n{len(suppressed)} finding(s) suppressed by active policy exception(s).", "dim", color)
        )
    skipped = [flag for flag in ("--assignments", "--deep") if not getattr(args, flag[2:])]
    if skipped:
        note = f"\nSome checks were skipped. Add {' and '.join(skipped)} to run them (extra requests)."
        print(paint(note, "dim", color))
    return 2 if failed else 0


def _valid_iso_date(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def precheck(args):
    """Validate local options before authentication or any Graph request."""
    if args.command == "audit":
        if args.checks and args.sarif:
            raise ReviewError("--sarif cannot be used with --checks.")
        select([], args.only, args.ignore)
    if args.command == "diff" and args.other:
        if any((args.policy, args.assignments, args.eligible, args.deep)):
            raise ReviewError(
                "--with compares two saved snapshots and cannot be combined with "
                "--policy, --assignments, --eligible or --deep."
            )
    if args.command == "create":
        total = len(set(args.reviewer or [])) + len(set(args.reviewer_group or []))
        if not 1 <= total <= 10:
            raise ReviewError("Specify 1–10 explicit --reviewer or --reviewer-group UUIDs.")
        if args.fallback_reviewer and len(set(args.fallback_reviewer)) > 10:
            raise ReviewError("Specify 1–10 explicit fallback reviewer user UUIDs.")
        if args.name is not None and (
            not 1 <= len(args.name.strip()) <= 120 or any(ord(ch) < 32 or ord(ch) == 127 for ch in args.name)
        ):
            raise ReviewError("Review name must contain 1–120 printable characters.")
        start = args.start or today(args)
        if not _valid_iso_date(start):
            raise ReviewError("Start date must use YYYY-MM-DD.")
        if start < today(args):
            raise ReviewError("Start date cannot be in the past.")
        if args.end is not None:
            if args.frequency == "once":
                raise ReviewError("One-time reviews do not take an end date.")
            if not _valid_iso_date(args.end):
                raise ReviewError("End date must use YYYY-MM-DD.")
            if args.end <= start:
                raise ReviewError("End date must be after start date.")
        if args.duration is not None and not 1 <= args.duration <= LONGEST_REVIEW[args.frequency]:
            raise ReviewError(
                f"Duration for a {args.frequency} review must be 1–{LONGEST_REVIEW[args.frequency]} days."
            )
    if args.command == "update":
        has_change = any(
            (
                args.reviewer,
                args.reviewer_group,
                args.fallback_reviewer,
                args.name is not None,
                args.duration is not None,
                args.notify is not None,
            )
        )
        if not has_change:
            raise ReviewError(
                "Specify at least one change (--reviewer, --reviewer-group, "
                "--fallback-reviewer, --name, --duration, or --notify/--no-notify)."
            )
        if (args.reviewer or args.reviewer_group) and (
            len(set(args.reviewer or [])) + len(set(args.reviewer_group or [])) > 10
        ):
            raise ReviewError("Specify 1–10 explicit --reviewer or --reviewer-group UUIDs.")
        if args.fallback_reviewer and len(set(args.fallback_reviewer)) > 10:
            raise ReviewError("Specify 1–10 explicit fallback reviewer user UUIDs.")
        if args.name is not None and (
            not 1 <= len(args.name.strip()) <= 120 or any(ord(ch) < 32 or ord(ch) == 127 for ch in args.name)
        ):
            raise ReviewError("Review name must contain 1–120 printable characters.")
        if args.duration is not None and not 1 <= args.duration <= 180:
            raise ReviewError("Duration must be between 1 and 180 days.")
    policy_path = getattr(args, "policy", None)
    if policy_path:
        load_policy(policy_path)
    days = getattr(args, "days", None)
    if days is not None and not 1 <= days <= 1095:
        raise ReviewError("--days must be between 1 and 1095.")
    limit = getattr(args, "limit", None)
    if limit is not None and limit < 1:
        raise ReviewError("--limit must be at least 1.")
    out = getattr(args, "out", None)
    if not out or args.command == "report":  # report derives its file name and checks it itself
        return
    formatted = any(getattr(args, flag, False) for flag in ("json", "csv", "md", "sarif"))
    if args.command != "snapshot" and not formatted:
        raise ReviewError("Use --out together with --json, --csv, --md or --sarif.")
    refuse_existing(out, getattr(args, "force", False))


def show_schedule(args, client, color):
    if not 1 <= args.days <= 1095:
        raise ReviewError("--days must be between 1 and 1095.")
    reviews = client.reviews()
    if args.role:
        reviews = reviews_for_role(reviews, args.role)
    rows = upcoming(reviews, today(args), args.days)
    shown = [
        {
            "opens": row["opens"],
            "in": row["inDays"],
            "closes": row["closes"],
            "displayName": row["review"].get("displayName", "-"),
            "schedule": schedule_label(row["review"]),
            "id": row["review"].get("id", "-"),
        }
        for row in rows
    ]
    columns = [
        ("OPENS", "opens", 10),
        ("IN DAYS", "in", 7),
        ("CLOSES", "closes", 10),
        ("REVIEW", "displayName", 38),
        ("SCHEDULE", "schedule", 18),
        ("REVIEW ID", "id", 36),
    ]
    if machine(args):
        emit(args, shown, shown, columns, color, "instance")
        return
    print(paint("SCHEDULE", "bold", color) + f"  next {args.days} days from {today(args)}\n")
    if not rows:
        print("No review opens in this window. One-time reviews in the past and ended series are not shown.")
        return
    width = 60
    marks = ("█", "·") if unicode_ok() else ("#", ".")
    names = {}
    for row in rows:
        names.setdefault(str(row["review"].get("id")), []).append(row)
    label = min(38, max(len(text(group[0]["review"].get("displayName", "-"))) for group in names.values()))
    print(" " * (label + 2) + paint(ruler(today(args), args.days, width), "dim", color))
    for group in names.values():
        name = text(group[0]["review"].get("displayName", "-"))
        name = (name if len(name) <= label else name[: label - 3] + "...").ljust(label)
        strip = lane(group, args.days, width, marks)
        strip = (
            "".join(paint(c, "cyan" if c == marks[0] else "dim", color) for c in strip) if color else strip
        )
        print(f"{name}  {strip}  {len(group)}")
    print()
    emit(args, shown, shown, columns, color, "instance")


def show_suggestions(args, client, color):
    rows = [
        row
        for row in snapshot(client, assignments=args.assignments, eligible=args.eligible)["coverage"]
        if not row["covered"]
    ]
    rows.sort(key=lambda row: -((row.get("assignments") or 0) + (row.get("eligibleAssignments") or 0)))
    reviewers = args.reviewer or ["USER_UUID"]
    prefix = "python app.py --demo" if args.demo else "python app.py"
    print(paint(f"SUGGESTED PREVIEWS  {len(rows)} role(s) without a review", "bold", color))
    if not rows:
        print(paint("\nEvery role is named by at least one review definition.", "green", color))
        return
    print(paint("Each command is a dry run. Read its plan, then repeat it with --apply.\n", "dim", color))
    for row in rows:
        role_id = guid(row["role"].get("id"))
        bits = []
        if row.get("assignments") is not None:
            bits.append(f"{row['assignments']} direct assignment(s)")
        if row.get("eligibleAssignments") is not None:
            bits.append(f"{row['eligibleAssignments']} eligible assignment(s)")
        count = f"  ({', '.join(bits)})" if bits else ""
        print(paint("# " + text(row["role"].get("displayName", "-")) + count, "dim", color))
        flags = " ".join(f"--reviewer {reviewer}" for reviewer in reviewers)
        print(f"{prefix} create --role {role_id} {flags} --frequency {args.frequency}\n")
    if not args.reviewer:
        print(paint("Replace USER_UUID, or pass --reviewer to fill it in.", "yellow", color))


def baseline(args, client, tenant):
    data = snapshot(client, assignments=args.assignments, eligible=args.eligible, deep=args.deep)
    findings, _ = evaluate_findings(data, args)
    return {
        "format": "entra-access-review-snapshot/1",
        "tenant": tenant,
        "taken": today(args),
        "data": data,
        "findings": findings,
    }


def load_baseline(path):
    try:
        loaded = json.loads(read_limited_text(path, 50_000_000, "snapshot file"))
        if not isinstance(loaded, dict):
            raise ValueError
        data = loaded["data"]
        if not isinstance(data, dict):
            raise ValueError
        valid = (
            loaded["format"] == "entra-access-review-snapshot/1"
            and isinstance(loaded["findings"], list)
            and all(isinstance(data[key], list) for key in ("roles", "reviews", "coverage"))
            and all(isinstance(r, dict) and isinstance(r.get("role"), dict) for r in data["coverage"])
            and all(isinstance(item, dict) for item in [*data["reviews"], *loaded["findings"]])
            and all(
                all(
                    item.get(field) is None or isinstance(item.get(field), str)
                    for field in ("code", "severity", "subject", "subjectId", "title")
                )
                for item in loaded["findings"]
            )
        )
        if not valid:
            raise ValueError
        return loaded
    except (ReviewError, OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ReviewError(
            "Could not read a snapshot from that file. Create one with: snapshot --out FILE"
        ) from None


def show_diff(args, client, tenant, color):
    old = load_baseline(args.baseline)
    new = load_baseline(args.other) if args.other else baseline(args, client, tenant)
    if str(old.get("tenant")) != str(new.get("tenant")):
        raise ReviewError("The snapshots belong to different tenants.")
    change = compare(old["data"], new["data"], old["findings"], new["findings"])
    failed = bool(args.fail_on_new) and worst(change["findingsNew"], args.fail_on_new)
    if args.json:
        print(safe_json(change))
        return 2 if failed else 0
    print(
        paint("CHANGES", "bold", color)
        + f"  {text(old.get('taken', '-'))} to {text(new.get('taken', '-'))}\n"
    )
    before, after = change["coveredBefore"], change["coveredAfter"]
    tone = "green" if after > before else "red" if after < before else ""
    line = f"{before} of {change['rolesBefore']} to {after} of {change['rolesAfter']} role(s) with a review"
    field("Coverage", line, color, tone)
    sections = [
        ("Coverage gained", "coverageGained", "green", "+"),
        ("Coverage lost", "coverageLost", "red", "-"),
        ("Roles added", "rolesAdded", "", "+"),
        ("Roles removed", "rolesRemoved", "", "-"),
        ("Reviews added", "reviewsAdded", "green", "+"),
        ("Reviews removed", "reviewsRemoved", "red", "-"),
    ]
    quiet = True
    for title, key, tone, sign in sections:
        if change[key]:
            quiet = False
            print("\n" + paint(f"{title} ({len(change[key])})", "bold", color))
            for item in change[key]:
                print(
                    paint(f"  {sign} ", tone, color)
                    + text(item["name"])
                    + paint("  " + text(item["id"]), "dim", color)
                )
    if change["statusChanged"]:
        quiet = False
        print("\n" + paint(f"Review status changed ({len(change['statusChanged'])})", "bold", color))
        for item in change["statusChanged"]:
            print(f"  ~ {text(item['name'])}: {text(item['before'])} to {text(item['after'])}")
    for title, key, sign, tone in (
        ("New findings", "findingsNew", "+", "red"),
        ("Resolved findings", "findingsResolved", "-", "green"),
    ):
        if change[key]:
            quiet = False
            print("\n" + paint(f"{title} ({len(change[key])})", "bold", color))
            for item in change[key]:
                level = text(item.get("severity", "-")).upper().ljust(7)
                print(
                    paint(f"  {sign} {level}", tone, color)
                    + f"{text(item.get('title', '-'))}: {text(item.get('subject', '-'))}"
                )
    if quiet:
        print(paint("\nNo differences in coverage, review definitions or findings.", "green", color))
    return 2 if failed else 0


def today(args):
    return "2026-10-17" if args.demo else datetime.now(timezone.utc).date().isoformat()


def coverage_rows(rows):
    return [
        {
            "displayName": row["role"].get("displayName", "-"),
            "state": "Covered" if row["covered"] else "NO REVIEW",
            "count": len(row["reviews"]),
            "status": ", ".join(str(r.get("status", "-")) for r in row["reviews"]) or "-",
            "assignments": "-" if row.get("assignments") is None else row["assignments"],
            "eligible": "-" if row.get("eligibleAssignments") is None else row["eligibleAssignments"],
            "id": row["role"].get("id", "-"),
        }
        for row in rows
    ]


def next_step(color, demo):
    prefix = "python app.py --demo" if demo else "python app.py"
    print(paint(f"\nNext: {prefix} suggest --reviewer USER_UUID  (prints dry-run commands)", "dim", color))


def show_overview(data, color, demo, findings=()):
    roles, reviews, rows = data["roles"], data["reviews"], data["coverage"]
    covered = sum(row["covered"] for row in rows)
    builtin = sum(role.get("isBuiltIn") is True for role in roles)
    statuses = {}
    for review in reviews:
        key = text(review.get("status", "-"))
        statuses[key] = statuses.get(key, 0) + 1
    percent = round(100 * covered / len(rows)) if rows else 0
    tone = "green" if covered == len(rows) else "yellow"
    print(paint("OVERVIEW", "bold", color))
    custom = sum(role.get("isBuiltIn") is False for role in roles)
    field("Roles", f"{len(roles):<5}{builtin} built-in / {custom} custom", color)
    field(
        "Reviews", f"{len(reviews):<5}" + (", ".join(f"{n} {k}" for k, n in statuses.items()) or "-"), color
    )
    line = f"  {percent}%  {covered} of {len(rows)} role(s) have a review"
    print("  " + paint("Coverage".ljust(13), "dim", color) + meter(covered, len(rows), color, tone) + line)
    if statuses:
        print("\n" + paint("REVIEWS BY STATUS", "bold", color))
        width = max(len(key) for key in statuses)
        for key, count in statuses.items():
            label = paint(key.ljust(width), STATUS_COLORS.get(key, ""), color)
            print(f"  {label}  {meter(count, len(reviews), color, 'cyan')}  {count}")
    if findings:
        print("\n" + paint("NEEDS ATTENTION", "bold", color) + "   " + severity_line(findings, color))
        for item in findings[:4]:
            tag = paint(item["severity"].upper().ljust(7), SEVERITY_COLORS[item["severity"]], color)
            print(f"  {tag} {text(item['title'])}: {text(item['subject'])}")
        more = f"  ... {len(findings) - 4} more. " if len(findings) > 4 else "  "
        print(paint(more + "Full list: audit --assignments --deep", "dim", color))
    missing = [row for row in rows if not row["covered"]]
    print("\n" + paint(f"ROLES WITHOUT A REVIEW ({len(missing)})", "bold", color))
    if not missing:
        print(paint("Every role is named by at least one review definition.", "green", color))
        return
    counted = any(row.get("assignments") is not None for row in missing)
    has_eligible = any(row.get("eligibleAssignments") is not None for row in missing)
    missing.sort(key=lambda row: -((row.get("assignments") or 0) + (row.get("eligibleAssignments") or 0)))
    columns = [("ROLE", "displayName", 38)]
    columns += [("ASSIGNMENTS", "assignments", 11)] if counted else []
    columns += [("ELIGIBLE", "eligible", 8)] if has_eligible else []
    table(coverage_rows(missing), [*columns, ("ROLE ID", "id", 36)], color=color, noun="role")
    next_step(color, demo)


def show_decisions(args, client, color):
    review = client.details(args.review_id)
    instance_id = args.instance
    if instance_id is None:
        instance = latest_instance(review["instances"])
        if instance is None:
            raise ReviewError("This review has no instances yet, so there are no decisions.")
        instance_id = guid(instance.get("id"))
    else:
        instance = next((i for i in review["instances"] if str(i.get("id")).lower() == instance_id), {})
    items = client.decisions(args.review_id, instance_id)
    counts = tally(items)
    if args.decision:
        items = [item for item in items if str(item.get("decision") or "NotReviewed") == args.decision]

    def person(item, key):
        value = item.get(key) if isinstance(item.get(key), dict) else {}
        return value.get("displayName") or value.get("id") or "-"

    shown = [
        {
            "principal": person(item, "principal"),
            "decision": item.get("decision") or "NotReviewed",
            "recommendation": item.get("recommendation") or "-",
            "reviewer": person(item, "reviewedBy") if item.get("decision") != "NotReviewed" else "-",
            "justification": item.get("justification") or "-",
            "applied": item.get("applyResult") or "-",
        }
        for item in items
    ]
    columns = [
        ("PRINCIPAL", "principal", 28),
        ("DECISION", "decision", 11, "status"),
        ("RECOMMENDED", "recommendation", 11),
        ("REVIEWED BY", "reviewer", 24),
        ("JUSTIFICATION", "justification", 44),
    ]
    if machine(args):
        emit(args, items, shown, [*columns, ("APPLY RESULT", "applied", 0)], color, "decision")
        return
    total = sum(counts.values())
    done = total - counts.get("NotReviewed", 0)
    print(paint(text(review.get("displayName", "Unnamed review")), "bold", color))
    field("Instance", instance_id, color)
    status = text(instance.get("status", "-"))
    period = f"{day(instance.get('startDateTime'))} to {day(instance.get('endDateTime'))}"
    field("Period", f"{period} / " + paint(status, STATUS_COLORS.get(status, ""), color), color)
    print(
        "  "
        + paint("Progress".ljust(13), "dim", color)
        + meter(done, total, color)
        + f"  {done} of {total} decided"
    )
    field(
        "Outcome",
        " / ".join(f"{n} {DECISION_LABELS.get(k, text(k)).lower()}" for k, n in counts.items()),
        color,
    )
    print()
    table(shown, columns, color=color, noun="decision")


def write_report(args, client, tenant, color, opener=None):
    kind = args.format or ("md" if str(args.out or "").lower().endswith((".md", ".markdown")) else "html")
    target = Path(args.out or f"access-review-report.{kind}")
    refuse_existing(target, args.force, "Report file")
    if args.title is not None and not 1 <= len(args.title.strip()) <= 120:
        raise ReviewError("Report title must contain 1–120 characters.")
    if not 1 <= args.days <= 1095:
        raise ReviewError("--days must be between 1 and 1095.")
    if args.history and kind != "html":
        raise ReviewError("--history adds a chart and needs an HTML report.")
    # Validate local inputs before any Graph request.
    history = trend(load_history(args.history, tenant)) if args.history else None
    data = snapshot(client, assignments=args.assignments, eligible=args.eligible, deep=args.deep)
    generated = "2026-10-17" if args.demo else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    build = markdown_report if kind == "md" else html_report
    findings, _ = evaluate_findings(data, args)
    options = {}
    if kind == "html":
        options = {"today": today(args), "days": args.days, "history": history}
    page = build(
        data,
        tenant=tenant,
        generated=generated,
        demo=args.demo,
        findings=findings,
        title=args.title,
        **options,
    )
    save(target, page, args.force, "Report file")
    covered = sum(row["covered"] for row in data["coverage"])
    print(paint("Report written: ", "green", color) + str(target))
    field("Roles", f"{covered} of {len(data['coverage'])} have a review", color)
    field("Reviews", str(len(data["reviews"])), color)
    field("Findings", severity_line(findings, color), color)
    note = "Self-contained HTML: no scripts, no external requests." if kind == "html" else "Markdown."
    print(paint(f"\n{note} Contains tenant data.", "dim", color))
    if args.open:
        import webbrowser

        (opener or webbrowser.open)(target.resolve().as_uri())


def change(args, client, tenant, color, input_fn):
    existing = []
    titles = {
        "create": "create one review",
        "update": "update review definition",
        "remind": "send reminder to reviewers",
        "stop": "stop active review instance",
        "delete": "delete entire review series",
    }
    if args.command == "create":
        start = args.start or today(args)
        try:
            valid = date.fromisoformat(start).isoformat() == start
        except ValueError:
            valid = False
        if not valid:
            raise ReviewError("Start date must use YYYY-MM-DD.")
        if start < today(args):
            raise ReviewError("Start date cannot be in the past.")
        plan = create_plan(
            client,
            tenant,
            args.role,
            args.reviewer,
            args.frequency,
            start,
            args.assignment,
            duration=args.duration,
            end=args.end,
            title=args.name,
            notify=args.notify,
            reviewer_groups=args.reviewer_group,
            fallback_reviewers=args.fallback_reviewer,
        )
        try:
            existing = reviews_for_role(client.reviews(), args.role)
        except ReviewError:
            # A role-only reader may preview; the duplicate check is advisory.
            existing = None
    elif args.command == "update":
        plan = update_plan(
            client,
            tenant,
            args.review_id,
            reviewers=args.reviewer,
            reviewer_groups=args.reviewer_group,
            fallback_reviewers=args.fallback_reviewer,
            title=args.name,
            duration=args.duration,
            notify=args.notify,
        )
    elif args.command == "remind":
        plan = remind_plan(client, tenant, args.review_id, args.instance)
    elif args.command == "stop":
        plan = stop_plan(client, tenant, args.review_id, args.instance)
    else:
        plan = delete_plan(client, tenant, args.review_id)
    print(paint("CHANGE PREVIEW — " + titles[args.command], "bold", color))
    plan_summary(plan, color, existing)
    print(safe_json(plan))
    if not args.apply:
        print(paint("DRY RUN: no change sent. Use --apply to preview again and confirm.", "dim", color))
        return
    phrase = confirmation(plan)
    print(f"Type exactly {phrase} to apply this plan to the displayed tenant.")
    result = apply_plan(client, plan, input_fn("> "))
    done = "DEMO: simulated change; discarded on exit." if args.demo else "Graph confirmed the change."
    print(paint(done, "green", color))
    if result:
        print(safe_json(result))


def device_code_scopes(args, graph_origin):
    """Least-privilege delegated Microsoft Graph scopes for --auth device-code."""
    cmd = args.command
    perms = []
    if cmd in (
        "overview",
        "roles",
        "coverage",
        "assignments",
        "audit",
        "role",
        "reviewers",
        "suggest",
        "snapshot",
        "diff",
        "report",
        "create",
    ):
        perms.append("RoleManagement.Read.Directory")
    if getattr(args, "eligible", False):
        perms.append("RoleEligibilitySchedule.Read.Directory")
    if cmd in ("create", "update", "remind", "stop", "delete"):
        perms.append(
            "AccessReview.ReadWrite.All" if getattr(args, "apply", False) else "AccessReview.Read.All"
        )
    elif cmd not in ("roles", "assignments"):
        perms.append("AccessReview.Read.All")
    if getattr(args, "resolve_names", False):
        perms.append("Directory.Read.All")
    return " ".join(f"{graph_origin}/{perm}" for perm in perms)


def main(argv=None, *, client=None, input_fn=input):
    choice = "auto"
    try:
        arguments = sys.argv[1:] if argv is None else argv
        if not arguments:
            parser().print_help()
            return 0
        args = parser().parse_args(arguments)
        choice = args.color
        cloud = (args.cloud or os.environ.get("AZURE_CLOUD") or "global").strip().lower()
        auth = (args.auth or os.environ.get("AZURE_AUTH") or "auto").strip().lower()
        _, graph_origin = cloud_endpoints(cloud)
        if auth not in AUTH_MODES:
            raise ReviewError(f"Unsupported auth mode '{auth}'. Choose one of: {', '.join(AUTH_MODES)}.")
        precheck(args)
        offline = (
            (args.command == "diff" and bool(args.other))
            or args.command == "trend"
            or (args.command == "audit" and args.checks)
        )
        if args.demo:
            tenant = "DEMO — fictional tenant"
        elif offline:
            tenant = "OFFLINE / " + (
                "two saved snapshots" if args.command == "diff" else "no tenant contacted"
            )
        else:
            tenant = env_guid("AZURE_TENANT_ID")
        if client is None and not offline:
            if args.demo:
                client = DemoClient()
            else:
                scopes = device_code_scopes(args, graph_origin) if auth == "device-code" else None
                client = GraphClient(
                    get_token(cloud=cloud, auth=auth, scopes=scopes),
                    cloud=cloud,
                )
        args.json = getattr(args, "json", False)
        quiet = machine(args)
        color = use_color(sys.stdout, args.color)
        if not quiet:
            live_label = "LIVE / " if cloud == "global" else f"LIVE ({cloud.upper()}) / "
            mode = (
                paint("DEMO / NO NETWORK", "green", color)
                if args.demo
                else ("" if offline else live_label) + tenant
            )
            print(paint("ENTRA ID ACCESS REVIEW", "bold", color) + " | " + mode)
            print()
        if args.command == "overview":
            data = snapshot(client, assignments=args.assignments, eligible=args.eligible)
            if args.json:
                print(safe_json(data))
            else:
                findings, _ = evaluate_findings(data, args)
                show_overview(data, color, args.demo, findings)
        elif args.command == "roles":
            rows = client.roles()
            if args.search:
                needle = args.search.casefold()
                rows = [r for r in rows if needle in str(r.get("displayName", "")).casefold()]
            if args.type:
                rows = [r for r in rows if r.get("isBuiltIn") is (args.type == "builtin")]
            shown = [{**r, "type": role_kind(r) or "-"} for r in rows]
            columns = [("ROLE", "displayName", 38), ("TYPE", "type", 8, "dim"), ("ROLE ID", "id", 36)]
            emit(args, rows, shown, columns, color, "role")
        elif args.command == "reviews":
            rows = client.reviews()
            if args.status:
                rows = [r for r in rows if str(r.get("status", "")).casefold() == args.status.casefold()]
            if args.role:
                rows = reviews_for_role(rows, args.role)
            shown = [{**r, "schedule": schedule_label(r), "role": role_of(r)} for r in rows]
            columns = [
                ("REVIEW", "displayName", 38),
                ("STATUS", "status", 16, "status"),
                ("SCHEDULE", "schedule", 18),
                ("REVIEW ID", "id", 36),
            ]
            if args.csv:
                columns.append(("ROLE ID", "role", 36))
            emit(args, rows, shown, columns, color, "review")
        elif args.command == "coverage":
            rows = snapshot(client, assignments=args.assignments, eligible=args.eligible)["coverage"]
            missing = sum(not row["covered"] for row in rows)
            total = len(rows)
            if args.gaps:
                rows = [row for row in rows if not row["covered"]]
            columns = [
                ("ROLE", "displayName", 38),
                ("COVERAGE", "state", 9, "status"),
                ("REVIEWS", "count", 7),
                ("REVIEW STATUS", "status", 24, "status"),
            ]
            columns += [("ASSIGNMENTS", "assignments", 11)] if args.assignments else []
            columns += [("ELIGIBLE", "eligible", 8)] if args.eligible else []
            columns.append(("ROLE ID", "id", 36))
            note = "Roles matched to review definitions whose scope names the role."
            emit(args, rows, coverage_rows(rows), columns, color, "role", note)
            if not quiet:
                summary = f"\n{total - missing} of {total} role(s) have a review; {missing} without."
                print(paint(summary, "yellow" if missing else "green", color))
                if missing:
                    next_step(color, args.demo)
            if args.fail_on_gaps and missing:
                return 2
        elif args.command == "assignments":
            active_rows = client.assignments(args.role)
            if args.eligible:
                elig_rows = client.eligible_assignments(args.role)
                rows = [{**r, "assignmentType": "Active"} for r in active_rows] + [
                    {**r, "assignmentType": "Eligible"} for r in elig_rows
                ]
            else:
                rows = list(active_rows)
            resolved = (
                client.resolve_principals([r.get("principalId") for r in rows]) if args.resolve_names else {}
            )
            if args.resolve_names:
                rows = [
                    {
                        **r,
                        "principalName": format_principal(
                            resolved.get(str(r.get("principalId", "")).lower())
                        ),
                        "principalType": (resolved.get(str(r.get("principalId", "")).lower()) or {}).get(
                            "type", "-"
                        ),
                    }
                    for r in rows
                ]
            shown = [
                {
                    **r,
                    "expires": day(r.get("endDateTime"))
                    if r.get("endDateTime")
                    else ("permanent" if r.get("assignmentType") == "Eligible" else "-"),
                }
                for r in rows
            ]
            name_cols = (
                [("PRINCIPAL", "principalName", 34), ("KIND", "principalType", 16)]
                if args.resolve_names
                else []
            )
            if args.eligible:
                columns = [
                    *name_cols,
                    ("PRINCIPAL ID", "principalId", 36),
                    ("TYPE", "assignmentType", 8),
                    ("EXPIRES", "expires", 10),
                    ("DIRECTORY SCOPE", "directoryScopeId", 44),
                ]
                base = "Direct active and PIM eligible assignments"
            else:
                columns = [
                    *name_cols,
                    ("PRINCIPAL ID", "principalId", 36),
                    ("DIRECTORY SCOPE", "directoryScopeId", 40 if args.resolve_names else 56),
                ]
                base = "Direct active assignments"
            suffix = (
                "; names resolved via directoryObjects/getByIds."
                if args.resolve_names
                else "; principal names/types are not resolved."
            )
            emit(args, rows, shown, columns, color, "assignment", base + suffix)
        elif args.command == "details":
            review = client.details(args.review_id)
            if args.json:
                print(safe_json(review))
            else:
                review_details(review, color)
                print(paint(f"\nDecisions: decisions {text(review.get('id', ''))}", "dim", color))
        elif args.command == "audit" and args.checks:
            show_checks(args, color)
        elif args.command == "audit":
            return show_audit(args, client, tenant, color)
        elif args.command == "role":
            show_role(args, client, color)
        elif args.command == "reviewers":
            show_reviewers(args, client, color)
        elif args.command == "trend":
            show_trend(args, color)
        elif args.command == "schedule":
            show_schedule(args, client, color)
        elif args.command == "suggest":
            show_suggestions(args, client, color)
        elif args.command == "snapshot":
            refuse_existing(args.out, args.force)  # before the (possibly long) tenant scan
            saved = baseline(args, client, tenant)
            save(args.out, safe_json(saved) + "\n", args.force)
            print(paint("Snapshot written: ", "green", color) + args.out)
            field("Findings", severity_line(saved["findings"], color), color)
            print(paint("\nCompare later with: diff " + args.out + "  (contains tenant data)", "dim", color))
        elif args.command == "diff":
            return show_diff(args, client, tenant, color)
        elif args.command == "decisions":
            show_decisions(args, client, color)
        elif args.command == "report":
            write_report(args, client, tenant, color)
        elif args.command in ("create", "update", "remind", "stop", "delete"):
            change(args, client, tenant, color, input_fn)
        else:  # pragma: no cover - a command added to the parser without a handler
            raise ReviewError("This command is not implemented.")
        return 0
    except (ReviewError, EOFError, KeyboardInterrupt) as error:
        print(
            paint("Error: ", "red", use_color(sys.stderr, choice))
            + (
                sanitize_text(error)
                if isinstance(error, ReviewError)
                else "Cancelled. No further requests sent."
            ),
            file=sys.stderr,
        )
        return 1
    except (TypeError, AttributeError, KeyError, ValueError, OverflowError, RecursionError):
        # Remote JSON is untrusted: an unexpected shape must not end in a traceback that
        # prints remote values. Nothing is retried; any write already confirmed stays as reported.
        print(
            paint("Error: ", "red", use_color(sys.stderr, choice))
            + "Stopped on data in an unexpected shape. Inspect it with --json.",
            file=sys.stderr,
        )
        return 1


def cli():  # pragma: no cover - console script entrypoint
    try:
        sys.exit(main())
    except BrokenPipeError:
        # Output piped into e.g. head: stop quietly, as other command-line tools do.
        devnull = None
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        finally:
            if devnull is not None:
                try:
                    os.close(devnull)
                except OSError:
                    pass
        sys.exit(1)


if __name__ == "__main__":
    cli()
