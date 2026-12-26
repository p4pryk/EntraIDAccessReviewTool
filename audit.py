"""Read-only findings: where the review setup leaves access unchecked.

Every check works on a snapshot. Checks that need assignment counts or decision items
are skipped when the snapshot was taken without them; nothing is guessed.
"""

from datetime import date, timedelta

from entra_access_review import ReviewError, guid
from schedule import occurrences

SEVERITIES = ("high", "medium", "low")
OPEN_STATES = ("InProgress", "NotStarted", "Initializing", "Starting")


def finding(severity, code, title, subject, subject_id, detail, action):
    return {
        "severity": severity,
        "code": code,
        "title": title,
        "subject": subject,
        "subjectId": subject_id,
        "detail": detail,
        "action": action,
    }


def reviewer_ids(review):
    """User UUIDs named directly as reviewers; group or manager queries are ignored."""
    found = []
    reviewers = review.get("reviewers")
    for reviewer in reviewers if isinstance(reviewers, list) else []:
        query = reviewer.get("query") if isinstance(reviewer, dict) else None
        if isinstance(query, str) and query.lower().startswith("/users/"):
            try:
                found.append(guid(query.split("/")[2]))
            except (ReviewError, IndexError):
                continue
    return found


def is_live(review, today):
    """A review that still produces instances: open now, or recurring without a past end."""
    if str(review.get("status")) in OPEN_STATES:
        return True
    settings = review.get("settings")
    recurrence = settings.get("recurrence") if isinstance(settings, dict) else None
    if not isinstance(recurrence, dict) or not isinstance(recurrence.get("pattern"), dict):
        return False
    span = recurrence.get("range") if isinstance(recurrence.get("range"), dict) else {}
    if span.get("type") == "numbered":
        # Live while an instance of the fixed count is still to come.
        first = date.fromisoformat(today)
        return bool(occurrences(review, first, first + timedelta(days=366 * 50)))
    end = span.get("endDate")
    return not (isinstance(end, str) and span.get("type") == "endDate" and end < today)


def role_findings(row, today):
    role = row["role"]
    name, role_id = role.get("displayName", "Unnamed role"), role.get("id", "-")
    active = row.get("assignments")
    eligible = row.get("eligibleAssignments")
    total = (active or 0) + (eligible or 0)
    if not row["covered"]:
        if total:
            if eligible is None:
                detail = f"{active} direct assignment(s) and no review definition names this role."
            elif active is None:
                detail = f"{eligible} PIM eligible assignment(s) and no review definition names this role."
            else:
                detail = (
                    f"{active} direct and {eligible} PIM eligible assignment(s) "
                    "and no review definition names this role."
                )
            yield finding(
                "high",
                "unreviewed-assignments",
                "Assigned role has no review",
                name,
                role_id,
                detail,
                "Preview a review with: create --role ROLE_ID --reviewer USER_UUID",
            )
        elif active is None:
            # Direct active assignments were not counted; even if eligible == 0, do not downgrade to empty.
            detail = (
                "No review definition names this role. No PIM eligible assignments found; "
                "direct active assignments were not counted."
                if eligible is not None
                else "No review definition names this role. Assignments were not counted."
            )
            yield finding(
                "medium",
                "unreviewed-role",
                "Role has no review",
                name,
                role_id,
                detail,
                "Run again with --assignments to rank this gap, then preview a review.",
            )
        else:
            detail = (
                "No review definition names this role; it has no direct or PIM eligible assignments now."
                if eligible is not None
                else "No review definition names this role; it has no direct assignments now."
            )
            action = (
                "Confirm whether this role should stay excluded from periodic reviews."
                if eligible is not None
                else "Review eligible assignments in Entra before deciding that no review is needed."
            )
            yield finding(
                "low",
                "unreviewed-empty-role",
                "Unassigned role has no review",
                name,
                role_id,
                detail,
                action,
            )
    elif not any(is_live(review, today) for review in row["reviews"]):
        yield finding(
            "medium",
            "stale-coverage",
            "Coverage is historical",
            name,
            role_id,
            "Every review that names this role has finished and none will run again.",
            "Preview a recurring review with: create --role ROLE_ID --frequency quarterly",
        )


def review_findings(review, principals, today):
    name, review_id = review.get("displayName", "Unnamed review"), review.get("id", "-")
    settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}

    def found(severity, code, title, detail, action):
        return finding(severity, code, title, name, review_id, detail, action)

    if settings.get("defaultDecisionEnabled"):
        approves = str(settings.get("defaultDecision")) == "Approve"
        yield found(
            "high" if approves else "medium",
            "default-decision",
            "Unreviewed access is decided automatically",
            "Items nobody reviews are "
            + ("approved by default." if approves else "given a default decision."),
            "Disable the default decision in Entra so that silence is not a decision.",
        )
    if settings.get("autoApplyDecisionsEnabled"):
        yield found(
            "low",
            "auto-apply",
            "Decisions are applied automatically",
            "Denied access is removed without a second look when an instance ends.",
            "Confirm that this is intended for this role.",
        )
    reviewers = review.get("reviewers")
    users = reviewer_ids(review)
    if isinstance(reviewers, list) and not reviewers:
        yield found(
            "medium",
            "self-review",
            "Principals review their own access",
            "No reviewers are set, so each principal attests their own access.",
            "Recreate the review with explicit, independent reviewers.",
        )
    elif isinstance(reviewers, list) and len(reviewers) == 1 and len(users) == 1:
        yield found(
            "low",
            "single-reviewer",
            "One reviewer only",
            "A single reviewer decides every item; absence blocks the whole review.",
            "Add a second reviewer with: update REVIEW_ID --reviewer USER_UUID --reviewer SECOND_UUID",
        )
    held = {str(p).lower() for p in (principals or [])}
    conflicted = sorted(set(users) & held)
    if conflicted:
        yield found(
            "medium",
            "reviewer-holds-role",
            "Reviewer holds the role under review",
            f"{len(conflicted)} reviewer(s) hold the reviewed role: " + ", ".join(conflicted[:3]),
            "Add an independent reviewer so that nobody decides on their own access.",
        )
    instance = review.get("latestInstance")
    if not isinstance(instance, dict):
        return
    counts = review.get("decisionCounts") or {}
    pending, total = counts.get("NotReviewed", 0), sum(counts.values())
    end = str(instance.get("endDateTime") or "")[:10]
    if str(instance.get("status")) == "InProgress" and pending:
        late = bool(end) and end < today
        yield found(
            "high" if late else "medium",
            "overdue-decisions" if late else "pending-decisions",
            "Review period ended with open decisions" if late else "Decisions still pending",
            f"{pending} of {total} item(s) not reviewed; the instance "
            + (f"ended {end}." if late else f"closes {end or 'on an unknown date'}."),
            "Remind the reviewers: remind REVIEW_ID  (or inspect: decisions REVIEW_ID --decision NotReviewed)",
        )
    unapplied = review.get("deniedNotApplied", 0)
    if unapplied and str(instance.get("status")) in ("Completed", "Applied"):
        yield found(
            "high",
            "denied-not-applied",
            "Denied access was not removed",
            f"{unapplied} denied item(s) in the completed instance have not been applied.",
            "Remove the assignments or apply the decisions in Entra; this tool never does.",
        )


def audit(data, today):
    """All findings for a snapshot, most severe first. today is YYYY-MM-DD."""
    findings = []
    principals = {}
    # Largest unreviewed roles first within a severity; the sort below is stable.
    for row in sorted(
        data["coverage"],
        key=lambda row: -((row.get("assignments") or 0) + (row.get("eligibleAssignments") or 0)),
    ):
        findings.extend(role_findings(row, today))
        for review in row["reviews"]:
            principals.setdefault(str(review.get("id")).lower(), []).extend(
                str(p).lower() for p in (row.get("principals") or [])
            )
    for review in data["reviews"]:
        findings.extend(review_findings(review, principals.get(str(review.get("id")).lower()), today))
    findings.sort(key=lambda item: SEVERITIES.index(item["severity"]))
    return findings


def worst(findings, threshold):
    """True when a finding is at least as severe as threshold. Unknown severities (e.g. from
    a snapshot written by a newer version) never trigger it."""
    limit = SEVERITIES.index(threshold)
    return any(
        isinstance(item.get("severity"), str)
        and item["severity"] in SEVERITIES
        and SEVERITIES.index(item["severity"]) <= limit
        for item in findings
    )


def compare(old, new, old_findings, new_findings):
    """What changed between two snapshots: coverage, review definitions and findings."""

    def covered(data):
        return {str(row["role"].get("id")): row for row in data.get("coverage", [])}

    def named(mapping, keys, field):
        return [{"id": key, "name": mapping[key][field].get("displayName", "-")} for key in sorted(keys)]

    before, after = covered(old), covered(new)
    both = before.keys() & after.keys()
    old_reviews = {str(r.get("id")): r for r in old.get("reviews", [])}
    new_reviews = {str(r.get("id")): r for r in new.get("reviews", [])}

    def key(item):
        code = str(item.get("code"))
        subj_id = str(item.get("subjectId"))
        if code == "expired-exception":
            return (code, str(item.get("subject")), subj_id)
        return (code, subj_id)

    old_keys, new_keys = {key(f) for f in old_findings}, {key(f) for f in new_findings}
    return {
        "coveredBefore": sum(bool(row.get("covered")) for row in before.values()),
        "coveredAfter": sum(bool(row.get("covered")) for row in after.values()),
        "rolesBefore": len(before),
        "rolesAfter": len(after),
        "rolesAdded": named(after, after.keys() - before.keys(), "role"),
        "rolesRemoved": named(before, before.keys() - after.keys(), "role"),
        "coverageGained": named(
            after, {k for k in both if after[k].get("covered") and not before[k].get("covered")}, "role"
        ),
        "coverageLost": named(
            after, {k for k in both if before[k].get("covered") and not after[k].get("covered")}, "role"
        ),
        "reviewsAdded": [
            {"id": k, "name": new_reviews[k].get("displayName", "-")}
            for k in sorted(new_reviews.keys() - old_reviews.keys())
        ],
        "reviewsRemoved": [
            {"id": k, "name": old_reviews[k].get("displayName", "-")}
            for k in sorted(old_reviews.keys() - new_reviews.keys())
        ],
        "statusChanged": [
            {
                "id": k,
                "name": new_reviews[k].get("displayName", "-"),
                "before": old_reviews[k].get("status"),
                "after": new_reviews[k].get("status"),
            }
            for k in sorted(old_reviews.keys() & new_reviews.keys())
            if old_reviews[k].get("status") != new_reviews[k].get("status")
        ],
        "findingsNew": [f for f in new_findings if key(f) not in old_keys],
        "findingsResolved": [f for f in old_findings if key(f) not in new_keys],
    }


CHECKS = {
    "unreviewed-assignments": ("high", "Assigned role has no review", "--assignments/--eligible"),
    "unreviewed-role": ("medium", "Role has no review (assignments not counted)", ""),
    "unreviewed-empty-role": ("low", "Unassigned role has no review", "--assignments/--eligible"),
    "stale-coverage": ("medium", "Coverage is historical", ""),
    "default-decision": ("high/medium", "Unreviewed access is decided automatically", ""),
    "auto-apply": ("low", "Decisions are applied automatically", ""),
    "self-review": ("medium", "Principals review their own access", ""),
    "single-reviewer": ("low", "One reviewer only", ""),
    "reviewer-holds-role": ("medium", "Reviewer holds the role under review", "--assignments/--eligible"),
    "overdue-decisions": ("high", "Review period ended with open decisions", "--deep"),
    "pending-decisions": ("medium", "Decisions still pending", "--deep"),
    "denied-not-applied": ("high", "Denied access was not removed", "--deep"),
    "expired-exception": ("medium", "Policy exception expired", "--policy"),
}


def select(findings, only=None, ignore=None):
    """Keep or drop findings by check code. Unknown codes are an error, not a silent no-op."""
    for code in [*(only or []), *(ignore or [])]:
        if code not in CHECKS:
            raise ReviewError(f"Unknown check '{code}'. List them with: audit --checks")
    kept = [item for item in findings if not only or item["code"] in only]
    return [item for item in kept if item["code"] not in (ignore or [])]


def reviewer_load(data):
    """Per reviewer: reviews they decide, items still open, and roles they both hold and review."""
    principals = {}
    for row in data["coverage"]:
        for review in row["reviews"]:
            principals.setdefault(str(review.get("id")).lower(), set()).update(
                str(p).lower() for p in (row.get("principals") or [])
            )
    names, load = {}, {}
    for review in data["reviews"]:
        for item in review.get("latestDecisions") or []:
            person = item.get("reviewedBy")
            if isinstance(person, dict) and person.get("displayName") and person.get("id"):
                names[str(person["id"]).lower()] = person["displayName"]
    for review in data["reviews"]:
        instance = review.get("latestInstance")
        open_now = isinstance(instance, dict) and str(instance.get("status")) == "InProgress"
        pending = (review.get("decisionCounts") or {}).get("NotReviewed", 0) if open_now else 0
        for user in dict.fromkeys(reviewer_ids(review)):
            entry = load.setdefault(
                user, {"id": user, "name": names.get(user, "-"), "reviews": [], "open": 0, "conflicts": 0}
            )
            entry["reviews"].append(review.get("displayName", "-"))
            entry["open"] += pending
            entry["conflicts"] += user in principals.get(str(review.get("id")).lower(), ())
    rows = sorted(load.values(), key=lambda entry: (-entry["open"], -len(entry["reviews"]), entry["id"]))
    for entry in rows:
        entry["count"] = len(entry["reviews"])
    return rows


def trend(snapshots):
    """One row per saved snapshot, oldest first: coverage and finding counts over time."""
    rows = []
    for saved in sorted(snapshots, key=lambda item: str(item.get("taken", ""))):
        coverage_rows = saved["data"]["coverage"]
        covered = sum(bool(row.get("covered")) for row in coverage_rows)
        counts = {level: 0 for level in SEVERITIES}
        for item in saved["findings"]:
            sev = item.get("severity")
            if isinstance(sev, str) and sev in counts:
                counts[sev] += 1
        rows.append(
            {
                "taken": str(saved.get("taken", "-")),
                "roles": len(coverage_rows),
                "covered": covered,
                "percent": round(100 * covered / len(coverage_rows)) if coverage_rows else 0,
                "reviews": len(saved["data"]["reviews"]),
                **counts,
            }
        )
    return rows
