"""Local terminal UI. Mutations always start with a printable dry-run plan."""

import argparse
import os
import sys
from datetime import datetime, timezone

from entra_access_review import (
    DemoClient,
    GraphClient,
    ReviewError,
    apply_plan,
    confirmation,
    coverage,
    create_plan,
    delete_plan,
    get_token,
    guid,
    reviews_for_role,
    safe_json,
    schedule_label,
)


def parser():
    root = argparse.ArgumentParser(description="Microsoft Entra ID Access Review Tool")
    root.add_argument("--demo", action="store_true", help="Fictional data; no login or network")
    commands = root.add_subparsers(dest="command", required=True)
    roles = commands.add_parser("roles", help="List role definitions (no risk classification)")
    roles.add_argument("--search", metavar="TEXT", help="Only roles whose name contains TEXT")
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
    details = commands.add_parser("details", help="Read a definition and its instances")
    details.add_argument("review_id", type=guid)
    for command in (roles, reviews, gaps, assignments, details):
        command.add_argument("--json", action="store_true", help="Output JSON only for scripts")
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
    "NO REVIEW": "yellow",
}


def use_color(stream):
    """Color only for people: a terminal, or an explicit FORCE_COLOR. NO_COLOR always wins."""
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
        field("Schedule", schedule_label(payload) + " / starts " + recurrence["range"]["startDate"], color)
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
        json_only = getattr(args, "json", False)
        color = use_color(sys.stdout)
        if not json_only:
            mode = paint("DEMO / NO NETWORK", "green", color) if args.demo else "LIVE / " + tenant
            print(paint("ENTRA ID ACCESS REVIEW", "bold", color) + " | " + mode)
            print()
        if args.command == "roles":
            rows = client.roles()
            if args.search:
                needle = args.search.casefold()
                rows = [r for r in rows if needle in str(r.get("displayName", "")).casefold()]
            if json_only:
                print(safe_json(rows))
            else:
                kinds = {True: "Built-in", False: "Custom"}
                shown = [{**r, "type": kinds.get(r.get("isBuiltIn"), "-")} for r in rows]
                table(
                    shown,
                    [("ROLE", "displayName", 38), ("TYPE", "type", 8, "dim"), ("ROLE ID", "id", 36)],
                    color=color,
                    noun="role",
                )
        elif args.command == "reviews":
            rows = client.reviews()
            if args.status:
                rows = [r for r in rows if str(r.get("status", "")).casefold() == args.status.casefold()]
            if args.role:
                rows = reviews_for_role(rows, args.role)
            if json_only:
                print(safe_json(rows))
            else:
                shown = [{**r, "schedule": schedule_label(r)} for r in rows]
                table(
                    shown,
                    [
                        ("REVIEW", "displayName", 38),
                        ("STATUS", "status", 16, "status"),
                        ("SCHEDULE", "schedule", 18),
                        ("REVIEW ID", "id", 36),
                    ],
                    color=color,
                    noun="review",
                )
        elif args.command == "coverage":
            rows = coverage(client.roles(), client.reviews())
            missing = sum(not row["covered"] for row in rows)
            total = len(rows)
            if args.gaps:
                rows = [row for row in rows if not row["covered"]]
            if json_only:
                print(safe_json(rows))
            else:
                print("Roles matched to review definitions whose scope names the role.\n")
                shown = [
                    {
                        "displayName": row["role"].get("displayName", "-"),
                        "state": "Covered" if row["covered"] else "NO REVIEW",
                        "count": len(row["reviews"]),
                        "status": ", ".join(str(r.get("status", "-")) for r in row["reviews"]) or "-",
                        "id": row["role"].get("id", "-"),
                    }
                    for row in rows
                ]
                table(
                    shown,
                    [
                        ("ROLE", "displayName", 38),
                        ("COVERAGE", "state", 9, "status"),
                        ("REVIEWS", "count", 7),
                        ("REVIEW STATUS", "status", 24, "status"),
                        ("ROLE ID", "id", 36),
                    ],
                    color=color,
                    noun="role",
                )
                summary = f"\n{total - missing} of {total} role(s) have a review; {missing} without."
                print(paint(summary, "yellow" if missing else "green", color))
            if args.fail_on_gaps and missing:
                return 2
        elif args.command == "assignments":
            rows = client.assignments(args.role)
            if json_only:
                print(safe_json(rows))
            else:
                print("Direct active assignments; principal names/types are not resolved.\n")
                table(
                    rows,
                    [("PRINCIPAL ID", "principalId", 36), ("DIRECTORY SCOPE", "directoryScopeId", 56)],
                    color=color,
                    noun="assignment",
                )
        elif args.command == "details":
            review = client.details(args.review_id)
            if json_only:
                print(safe_json(review))
            else:
                review_details(review, color)
        else:
            existing = []
            if args.command == "create":
                today = "2026-10-17" if args.demo else datetime.now(timezone.utc).date().isoformat()
                start = args.start or today
                if start < today:
                    raise ReviewError("Start date cannot be in the past.")
                plan = create_plan(
                    client, tenant, args.role, args.reviewer, args.frequency, start, args.assignment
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
                print(
                    paint("DRY RUN: no change sent. Use --apply to preview again and confirm.", "dim", color)
                )
                return 0
            phrase = confirmation(plan)
            print(f"Type exactly {phrase} to apply this plan to the displayed tenant.")
            result = apply_plan(client, plan, input_fn("> "))
            done = (
                "DEMO: simulated change; discarded on exit." if args.demo else "Graph confirmed the change."
            )
            print(paint(done, "green", color))
            if result:
                print(safe_json(result))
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
