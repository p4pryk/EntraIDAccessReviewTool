"""Local terminal UI. Mutations always start with a printable dry-run plan."""

import argparse
import os
import sys
from pathlib import Path
from datetime import datetime, timezone

from entra_access_review import (
    DemoClient,
    GraphClient,
    ReviewError,
    apply_plan,
    confirmation,
    create_plan,
    delete_plan,
    get_token,
    guid,
    reviews_for_role,
    safe_json,
    schedule_label,
)
from report import DECISION_LABELS, DECISIONS, csv_text, html_report, latest_instance, snapshot, tally


def parser():
    root = argparse.ArgumentParser(
        description="Microsoft Entra ID Access Review Tool",
        epilog="Start with: python app.py --demo overview",
    )
    root.add_argument("--demo", action="store_true", help="Fictional data; no login or network")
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
            help="Count direct active assignments per role (one extra request per role)",
        )
    details = commands.add_parser("details", help="Read a definition and its instances")
    details.add_argument("review_id", type=guid)
    decisions = commands.add_parser("decisions", help="List reviewer decisions for one review instance")
    decisions.add_argument("review_id", type=guid)
    decisions.add_argument("--instance", type=guid, help="Instance UUID; defaults to the latest instance")
    decisions.add_argument("--decision", choices=DECISIONS, help="Only items with this decision")
    for command in (overview, roles, reviews, gaps, assignments, details, decisions):
        output = command.add_mutually_exclusive_group()
        output.add_argument("--json", action="store_true", help="Output JSON only for scripts")
        if command not in (overview, details):
            output.add_argument("--csv", action="store_true", help="Output CSV only for spreadsheets")
    report = commands.add_parser("report", help="Write a self-contained HTML coverage report")
    report.add_argument("--out", default="access-review-report.html", metavar="FILE")
    report.add_argument("--force", action="store_true", help="Replace FILE if it already exists")
    report.add_argument("--assignments", action="store_true", help="Count direct assignments per role")
    report.add_argument(
        "--deep", action="store_true", help="Add each review's latest instance and decision progress"
    )
    create = commands.add_parser("create", help="Preview a review for ONE role; dry-run by default")
    create.add_argument("--role", required=True, type=guid)
    create.add_argument(
        "--reviewer",
        required=True,
        action="append",
        type=guid,
        help="User UUID; repeat for multiple reviewers",
    )
    create.add_argument("--assignment", choices=("all", "active", "eligible"), default="all")
    create.add_argument(
        "--frequency", choices=("once", "weekly", "monthly", "quarterly", "halfyearly"), default="once"
    )
    create.add_argument("--start", help="YYYY-MM-DD; defaults to UTC today (fixed in demo)")
    create.add_argument("--end", help="YYYY-MM-DD; end a recurring series (default: no end)")
    create.add_argument("--duration", type=int, metavar="DAYS", help="Days each review stays open")
    create.add_argument("--name", help="Review name (default: 'Review: <role name>')")
    delete = commands.add_parser("delete", help="Preview deletion of ONE entire review series")
    delete.add_argument("review_id", type=guid)
    for command in (create, delete):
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


def table(rows, columns, *, color=False, noun="result"):
    """Columns are (title, key, width limit[, color]); "status" colors by cell value."""
    if not rows:
        print("No results.")
        return
    columns = [(*column, None)[:4] for column in columns]
    cells = [[text(row.get(key, "-")) for _, key, _, _ in columns] for row in rows]
    widths = [
        min(limit, max(len(title), *(len(row[i]) for row in cells)))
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
    print(paint("  ".join("-" * width for width in widths), "dim", color))
    for row in cells:
        print(line(row, [style for _, _, _, style in columns]))
    print(paint(f"\n{len(rows)} {noun}(s). Use --json for complete records.", "dim", color))


def field(label, value, color=False, style=""):
    print("  " + paint(label.ljust(13), "dim", color) + paint(value, style, color))


def role_of(review):
    """Role UUID named by a role-scoped review, or '-' for other scopes."""
    scope = review.get("scope")
    query = scope.get("query") if isinstance(scope, dict) else ""
    for part in str(query).replace("'", "/").split("/"):
        try:
            return guid(part)
        except ReviewError:
            continue
    return "-"


def day(value):
    return str(value)[:10] if value else "-"


def review_details(review, color):
    settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
    recurrence = settings.get("recurrence") if isinstance(settings.get("recurrence"), dict) else {}
    span = recurrence.get("range") if isinstance(recurrence.get("range"), dict) else {}
    reviewers = review.get("reviewers") if isinstance(review.get("reviewers"), list) else []
    status = text(review.get("status", "-"))
    scope = review.get("scope") if isinstance(review.get("scope"), dict) else {}
    print(paint(text(review.get("displayName", "Unnamed review")), "bold", color))
    field("Review ID", text(review.get("id", "-")), color)
    field("Status", status, color, STATUS_COLORS.get(status, ""))
    field("Role", role_of(review), color)
    field("Scope", text(scope.get("query", "-")), color)
    schedule = schedule_label(review)
    if span.get("startDate"):
        schedule += " / starts " + text(span["startDate"])
    field("Schedule", schedule, color)
    if "instanceDurationInDays" in settings:
        field("Duration", text(settings["instanceDurationInDays"]) + " days per review", color)
    field("Reviewers", f"{len(reviewers)} explicit reviewer(s)", color)
    for reviewer in reviewers:
        if isinstance(reviewer, dict):
            field("", text(reviewer.get("query", "-")), color)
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
    payload = plan.get("payload", plan.get("target", {}))
    field("Target", text(payload.get("displayName", "Unnamed review")), color, "bold")
    field("Tenant", plan["tenant"], color)  # local value: a validated UUID or the demo label
    if plan["method"] == "DELETE":
        field("Effect", "Delete the entire review series and its definition.", color, "red")
    else:
        settings = payload["settings"]
        recurrence = settings["recurrence"]
        field("Scope", text(payload["scope"]["query"]), color)
        span = recurrence["range"]
        ends = f" / until {span['endDate']}" if span.get("endDate") and recurrence.get("pattern") else ""
        if recurrence.get("pattern") and not ends:
            ends = " / no end date"
        field("Schedule", f"{schedule_label(payload)} / starts {span['startDate']}{ends}", color)
        field("Duration", f"{settings['instanceDurationInDays']} days per review", color)
        field("Reviewers", f"{len(payload['reviewers'])} explicit user(s)", color)
        field("Safeguards", "Auto-apply OFF / default decision OFF / email OFF", color, "green")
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
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    full, rest = ("█", "░") if encoding.startswith("utf") else ("#", ".")
    return paint(full * filled, tone, color) + paint(rest * (width - filled), "dim", color)


def emit(args, raw, shown, columns, color, noun, note=None):
    """One place for the three output modes of every list command."""
    if args.json:
        print(safe_json(raw))
    elif getattr(args, "csv", False):
        print(csv_text(shown, [(title, key) for title, key, *_ in columns]), end="")
    else:
        if note:
            print(note + "\n")
        table(shown, columns, color=color, noun=noun)


def coverage_rows(rows):
    return [
        {
            "displayName": row["role"].get("displayName", "-"),
            "state": "Covered" if row["covered"] else "NO REVIEW",
            "count": len(row["reviews"]),
            "status": ", ".join(str(r.get("status", "-")) for r in row["reviews"]) or "-",
            "assignments": "-" if row.get("assignments") is None else row["assignments"],
            "id": row["role"].get("id", "-"),
        }
        for row in rows
    ]


def next_step(color, demo):
    prefix = "python app.py --demo" if demo else "python app.py"
    print(paint(f"\nNext: {prefix} create --role ROLE_ID --reviewer USER_UUID  (dry run)", "dim", color))


def show_overview(data, color, demo):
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
    missing = [row for row in rows if not row["covered"]]
    print("\n" + paint(f"ROLES WITHOUT A REVIEW ({len(missing)})", "bold", color))
    if not missing:
        print(paint("Every role is named by at least one review definition.", "green", color))
        return
    counted = any("assignments" in row for row in missing)
    missing.sort(key=lambda row: -(row.get("assignments") or 0))
    columns = [("ROLE", "displayName", 38)]
    columns += [("ASSIGNMENTS", "assignments", 11)] if counted else []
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
        instance = next((i for i in review["instances"] if i.get("id") == instance_id), {})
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
    if args.json or args.csv:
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


def write_report(args, client, tenant, color):
    target = Path(args.out)
    if target.exists() and not args.force:
        raise ReviewError("Report file already exists. Choose another --out or add --force.")
    data = snapshot(client, assignments=args.assignments, deep=args.deep)
    generated = "2026-10-17" if args.demo else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    page = html_report(data, tenant=tenant, generated=generated, demo=args.demo)
    try:
        target.write_text(page, encoding="utf-8")
    except OSError:
        raise ReviewError("Could not write the report file. Check the --out path.") from None
    covered = sum(row["covered"] for row in data["coverage"])
    print(paint("Report written: ", "green", color) + str(target))
    field("Roles", f"{covered} of {len(data['coverage'])} have a review", color)
    field("Reviews", str(len(data["reviews"])), color)
    print(
        paint("\nSelf-contained HTML: no scripts, no external requests. Contains tenant data.", "dim", color)
    )


def change(args, client, tenant, color, input_fn):
    existing = []
    if args.command == "create":
        today = "2026-10-17" if args.demo else datetime.now(timezone.utc).date().isoformat()
        start = args.start or today
        if start < today:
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
        )
        try:
            existing = reviews_for_role(client.reviews(), args.role)
        except ReviewError:
            # A role-only reader may preview; the duplicate check is advisory.
            existing = None
    else:
        plan = delete_plan(client, tenant, args.review_id)
    title = "create one review" if args.command == "create" else "delete entire review series"
    print(paint("CHANGE PREVIEW — " + title, "bold", color))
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


def main(argv=None, *, client=None, input_fn=input):
    try:
        arguments = sys.argv[1:] if argv is None else argv
        if not arguments:
            parser().print_help()
            return 0
        args = parser().parse_args(arguments)
        tenant = "DEMO — fictional tenant" if args.demo else guid(os.environ.get("AZURE_TENANT_ID"))
        if client is None:
            client = DemoClient() if args.demo else GraphClient(get_token())
        args.json = getattr(args, "json", False)
        quiet = args.json or getattr(args, "csv", False)
        color = use_color(sys.stdout, args.color)
        if not quiet:
            mode = paint("DEMO / NO NETWORK", "green", color) if args.demo else "LIVE / " + tenant
            print(paint("ENTRA ID ACCESS REVIEW", "bold", color) + " | " + mode)
            print()
        if args.command == "overview":
            data = snapshot(client, assignments=args.assignments)
            if args.json:
                print(safe_json(data))
            else:
                show_overview(data, color, args.demo)
        elif args.command == "roles":
            rows = client.roles()
            if args.search:
                needle = args.search.casefold()
                rows = [r for r in rows if needle in str(r.get("displayName", "")).casefold()]
            if args.type:
                rows = [r for r in rows if r.get("isBuiltIn") is (args.type == "builtin")]
            kinds = {True: "Built-in", False: "Custom"}
            shown = [{**r, "type": kinds.get(r.get("isBuiltIn"), "-")} for r in rows]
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
            rows = snapshot(client, assignments=args.assignments)["coverage"]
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
            rows = client.assignments(args.role)
            columns = [("PRINCIPAL ID", "principalId", 36), ("DIRECTORY SCOPE", "directoryScopeId", 56)]
            note = "Direct active assignments; principal names/types are not resolved."
            emit(args, rows, rows, columns, color, "assignment", note)
        elif args.command == "details":
            review = client.details(args.review_id)
            if args.json:
                print(safe_json(review))
            else:
                review_details(review, color)
                print(paint(f"\nDecisions: decisions {text(review.get('id', ''))}", "dim", color))
        elif args.command == "decisions":
            show_decisions(args, client, color)
        elif args.command == "report":
            write_report(args, client, tenant, color)
        else:
            change(args, client, tenant, color, input_fn)
        return 0
    except (ReviewError, EOFError, KeyboardInterrupt) as error:
        print(
            paint("Error: ", "red", use_color(sys.stderr))
            + (str(error) if isinstance(error, ReviewError) else "Cancelled. No further requests sent."),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
