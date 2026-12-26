"""Shareable exports: a self-contained HTML report and spreadsheet-safe CSV.

The report is a static file: no scripts, no external requests, every remote value escaped.
"""

import csv
import html
import io
from datetime import date

from schedule import add_months, upcoming
from entra_access_review import (
    GraphClient,
    ReviewError,
    coverage,
    guid,
    role_kind,
    schedule_label,
    scope_text,
)

DECISIONS = ("Approve", "Deny", "DontKnow", "NotReviewed")
DECISION_LABELS = {
    "Approve": "Approved",
    "Deny": "Denied",
    "DontKnow": "Don't know",
    "NotReviewed": "Not reviewed",
}


def tally(decisions):
    """Count decision items by outcome; unknown outcomes are kept under their own name."""
    counts = dict.fromkeys(DECISIONS, 0)
    for item in decisions:
        key = str(item.get("decision") or "NotReviewed")
        counts[key] = counts.get(key, 0) + 1
    return counts


def latest_instance(instances):
    """The most relevant recent instance: prefer started/active instances over future NotStarted ones."""
    valid = [i for i in instances if isinstance(i, dict)]
    if not valid:
        return None
    started = [i for i in valid if str(i.get("status")) != "NotStarted"]
    pool = started or valid
    dated = [i for i in pool if isinstance(i.get("startDateTime"), str)]
    return max(dated, key=lambda i: i["startDateTime"]) if dated else pool[-1]


def _group_by_role(items):
    grouped = {}
    for item in items:
        role_id = item.get("roleDefinitionId")
        if isinstance(role_id, str):
            grouped.setdefault(role_id.lower(), []).append(item)
    return grouped


def _principals_of(items):
    return sorted({str(a.get("principalId")).lower() for a in items if a.get("principalId")})


def _uses_default(client, name):
    """True when client uses GraphClient's unmodified method (neither subclassed nor monkeypatched)."""
    return (
        isinstance(client, GraphClient)
        and name not in vars(client)
        and getattr(type(client), name, None) is getattr(GraphClient, name)
    )


def _is_auth_denied(error):
    msg = str(error)
    return "HTTP 401" in msg or "HTTP 403" in msg


def snapshot(client, *, assignments=False, eligible=False, deep=False):
    """Collect one consistent picture of roles and reviews. Extra detail costs extra requests."""
    roles, reviews = client.roles(), client.reviews()
    rows = coverage(roles, reviews)
    if assignments:
        grouped = None
        bulk_denied = False
        if _uses_default(client, "assignments"):
            try:
                grouped = _group_by_role(client.all_assignments())
            except ReviewError as err:
                bulk_denied = _is_auth_denied(err)
        per_role_denied = False
        for row in rows:
            role_id = row["role"].get("id")
            if grouped is not None:
                found = grouped.get(str(role_id).lower(), [])
                row["assignments"] = len(found)
                row["principals"] = _principals_of(found)
                continue
            if per_role_denied:
                row["assignments"] = None
                continue
            try:
                found = client.assignments(role_id)
                row["assignments"] = len(found)
                row["principals"] = _principals_of(found)
            except ReviewError as err:
                row["assignments"] = None
                if bulk_denied and _is_auth_denied(err):
                    per_role_denied = True
    if eligible:
        grouped_el = None
        bulk_el_denied = False
        if _uses_default(client, "eligible_assignments"):
            try:
                grouped_el = _group_by_role(client.eligible_assignments())
            except ReviewError as err:
                bulk_el_denied = _is_auth_denied(err)
        per_role_el_denied = False
        for row in rows:
            role_id = row["role"].get("id")
            if grouped_el is not None:
                found = grouped_el.get(str(role_id).lower(), [])
                row["eligibleAssignments"] = len(found)
                elig_principals = _principals_of(found)
                row["eligiblePrincipals"] = elig_principals
                row["principals"] = sorted(set(row.get("principals") or []) | set(elig_principals))
                continue
            if per_role_el_denied:
                row["eligibleAssignments"] = None
                continue
            try:
                found = client.eligible_assignments(role_id)
                row["eligibleAssignments"] = len(found)
                elig_principals = _principals_of(found)
                row["eligiblePrincipals"] = elig_principals
                row["principals"] = sorted(set(row.get("principals") or []) | set(elig_principals))
            except ReviewError as err:
                row["eligibleAssignments"] = None
                if bulk_el_denied and _is_auth_denied(err):
                    per_role_el_denied = True
    if deep:
        deepen(client, reviews)
    return {"roles": roles, "reviews": reviews, "coverage": rows}


APPLIED_OK = frozenset({"AppliedSuccessfully", "AppliedSuccessfullyButObjectNotFound"})


def deepen(client, reviews):
    """Attach the latest instance and its decisions to each review; failures leave it empty."""
    direct = _uses_default(client, "details")
    for review in reviews:
        try:
            instances = (
                client.instances(review.get("id"))
                if direct
                else client.details(review.get("id"))["instances"]
            )
            instance = latest_instance(instances)
            review["latestInstance"] = instance
            if instance:
                items = client.decisions(review["id"], instance.get("id"))
                review["decisionCounts"] = tally(items)
                review["latestDecisions"] = items
                review["deniedNotApplied"] = sum(
                    item.get("decision") == "Deny" and str(item.get("applyResult") or "New") not in APPLIED_OK
                    for item in items
                )
        except ReviewError:
            review["latestInstance"] = None


def csv_text(rows, columns):
    """CSV for spreadsheets. Cells that could run as formulas are neutralized with a quote."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([title for title, _ in columns])
    for row in rows:
        cells = []
        for _, key in columns:
            value = row.get(key)
            cell = "" if value is None else " ".join(str(value).split())
            cell = "".join(c for c in cell if c.isprintable())
            # The bare "-" placeholder cannot run as a formula; keep it readable.
            risky = cell[:1] in ("=", "+", "-", "@") and cell != "-"
            cells.append("'" + cell if risky else cell)
        writer.writerow(cells)
    return buffer.getvalue()


STYLE = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--ink:#191919;--muted:#666;--line:#e7e7e7;
--good:#0aac23;--warn:#fbb315;--crit:#dc3c3d;--idle:#9aa3ad;--info:#2f7fd6;--accent:#0f766e;--track:#eceef1}
@media(prefers-color-scheme:dark){:root{--bg:#111315;--card:#191919;--ink:#efefef;--muted:#9c9c9c;
--line:#303030;--idle:#6d757e;--info:#62a8ee;--accent:#5fd4b6;--track:#2a2d31}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:40px 28px 56px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;flex-wrap:wrap;margin-bottom:28px}
.eyebrow{font-size:12px;font-weight:700;letter-spacing:.14em;color:var(--accent);text-transform:uppercase}
h1{font-size:30px;line-height:1.2;margin:6px 0 4px;letter-spacing:-.02em}
h2{font-size:18px;margin:36px 0 4px}
.sub,.meta,caption{color:var(--muted)}.meta{font-size:13px;text-align:right}
.note{font-size:13px;color:var(--muted);margin:0 0 14px}
.demo{display:inline-block;border:1px solid var(--accent);color:var(--accent);border-radius:999px;
padding:1px 10px;font-size:12px;font-weight:600;margin-left:8px;vertical-align:middle}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px}
.tile,.card{background:var(--card);border:1px solid var(--line);border-radius:12px}
.tile{padding:18px 20px}.tile .label{font-size:13px;color:var(--muted)}
.tile .value{font-size:34px;font-weight:650;line-height:1.15;letter-spacing:-.02em;margin-top:4px;
font-variant-numeric:tabular-nums}
.tile .hint{font-size:13px;color:var(--muted);margin-top:2px}
.meter,.bar{display:flex;gap:2px;height:8px;border-radius:4px;overflow:hidden;background:var(--track)}
.meter{margin-top:12px}.meter i,.bar i{display:block;height:100%;border-radius:4px}
.bar{min-width:120px;max-width:220px}
.card{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;font-size:12px;font-weight:600;color:var(--muted);letter-spacing:.04em;
text-transform:uppercase;white-space:nowrap}
th,td{padding:11px 16px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.sub{font-size:13px}.id{font:12px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted);white-space:nowrap}
.badge{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-weight:600;font-size:13px}
.badge b{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;
border-radius:50%;color:#fff;font-size:11px;line-height:1}
.badge b.warn{color:#0b0b0b}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--muted);margin-top:6px}
.legend span::before{content:"";display:inline-block;width:8px;height:8px;border-radius:2px;
margin-right:5px;background:var(--c)}
.empty{padding:22px 16px;color:var(--muted)}
.tile.ring{display:flex;align-items:center;gap:16px}.donut{width:60px;height:60px;flex:none}
.timeline{padding:6px 16px 12px;overflow:hidden}
.lane{display:grid;grid-template-columns:minmax(200px,300px) 1fr;gap:16px;align-items:center;
padding:10px 0;border-bottom:1px solid var(--line)}.lane:last-child{border-bottom:0}
.lane-track{position:relative;height:18px;border-radius:4px;background:var(--track)}
.lane-track i{position:absolute;top:0;bottom:0;border-radius:4px;background:var(--accent);
box-shadow:0 0 0 2px var(--card)}
.axis .lane-track{background:none;height:16px}
.tick{position:absolute;top:0;font-size:12px;color:var(--muted);border-left:1px solid var(--line);
padding-left:4px;line-height:16px}
.chart-card{padding:12px 16px;margin-bottom:10px}.chart{width:100%;max-width:760px;height:auto;display:block}
.chart text{font-size:11px;fill:var(--muted)}.chart text.val{font-size:12px;font-weight:600;fill:var(--ink)}
.findings{list-style:none;margin:0;padding:0}
.finding{display:grid;grid-template-columns:110px 1fr;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line)}
.finding:last-child{border-bottom:0}
.qty{display:inline-block;width:90px;height:8px;margin-right:10px;vertical-align:middle;text-align:left}
.qty i{display:block;height:100%;min-width:2px;border-radius:0 4px 4px 0;background:var(--accent)}
details{background:var(--card);border:1px solid var(--line);border-radius:12px;margin-bottom:10px}
summary{padding:13px 16px;cursor:pointer}details[open] summary{border-bottom:1px solid var(--line)}
details .card{border:0;border-radius:0 0 12px 12px}
footer{margin-top:36px;font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:16px}
footer li{margin:2px 0}
@media print{body{background:#fff}.tile,.card{break-inside:avoid}main{padding:0}}
"""

TONES = {"good": ("✓", "var(--good)"), "warn": ("!", "var(--warn)"), "crit": ("✕", "var(--crit)")}
TONES |= {"info": ("●", "var(--info)"), "idle": ("–", "var(--idle)")}
STATUS_TONES = {"InProgress": "info", "Completed": "good", "Applied": "good", "NotStarted": "idle"}
DECISION_TONES = {"Approve": "good", "Deny": "crit", "DontKnow": "warn", "NotReviewed": "idle"}


def esc(value):
    return html.escape("-" if value is None or value == "" else str(value))


def badge(label, tone):
    icon, color = TONES[tone]
    return (
        f'<span class="badge"><b class="{tone}" style="background:{color}" aria-hidden="true">{icon}</b>'
        f"{esc(label)}</span>"
    )


def donut(percent):
    """A ring that fills clockwise from the top; the number beside it carries the value."""
    arc = 2 * 3.14159265 * 15
    return (
        f'<svg class="donut" viewBox="0 0 40 40" role="img" aria-label="{percent}%">'
        '<circle cx="20" cy="20" r="15" fill="none" stroke="var(--track)" stroke-width="6"/>'
        '<circle cx="20" cy="20" r="15" fill="none" stroke="var(--accent)" stroke-width="6" '
        f'stroke-dasharray="{arc * percent / 100:.2f} {arc:.2f}" transform="rotate(-90 20 20)"/></svg>'
    )


def severity_bar(findings):
    counts = [(level, sum(item["severity"] == level for item in findings)) for level in SEVERITY_TONES]
    if not findings:
        return ""
    parts = "".join(
        f'<i style="flex:{count};background:{TONES[SEVERITY_TONES[level]][1]}" title="{level}: {count}"></i>'
        for level, count in counts
        if count
    )
    legend = "".join(
        f'<span style="--c:{TONES[SEVERITY_TONES[level]][1]}">{level.capitalize()} {count}</span>'
        for level, count in counts
        if count
    )
    label = ", ".join(f"{count} {level}" for level, count in counts)
    return (
        f'<div class="meter" role="img" aria-label="{label}">{parts}</div><div class="legend">{legend}</div>'
    )


def schedule_block(reviews, today, days):
    """Upcoming instances as lanes on a shared time axis, plus the dates as a table."""
    if not today:
        return ""
    rows = upcoming(reviews, today, days)
    heading = f'<h2>Upcoming reviews</h2><p class="note">Instances opening in the next {days} days, computed from each review\'s recurrence.</p>'
    if not rows:
        return heading + '<div class="card"><div class="empty">No review opens in this window.</div></div>'
    first = date.fromisoformat(today)
    ticks, cursor = [], first.replace(day=1)
    while True:
        cursor = add_months(cursor, 1, 1)
        offset = (cursor - first).days
        if offset > days:
            break
        ticks.append(
            f'<span class="tick" style="left:{100 * offset / days:.2f}%">{cursor.strftime("%b")}</span>'
        )
    groups = {}
    for row in rows:
        groups.setdefault(str(row["review"].get("id")), []).append(row)
    lanes = []
    for group in groups.values():
        review = group[0]["review"]
        marks = "".join(
            f'<i style="left:{100 * row["inDays"] / days:.2f}%;'
            f'width:max(6px,{100 * max(row["duration"], 1) / days:.2f}%)" '
            f'title="{esc(row["opens"])} to {esc(row["closes"])}"></i>'
            for row in group
        )
        lanes.append(
            f'<div class="lane"><div class="lane-name"><strong>{esc(review.get("displayName"))}</strong>'
            f'<div class="sub">{esc(schedule_label(review))} · {len(group)} instance(s) · next '
            f'{esc(group[0]["opens"])}</div></div><div class="lane-track">{marks}</div></div>'
        )
    axis = f'<div class="lane axis"><div class="lane-name sub">From {esc(today)}</div><div class="lane-track">{"".join(ticks)}</div></div>'
    return heading + f'<div class="card timeline">{axis}{"".join(lanes)}</div>'


def trend_block(history):
    """Coverage over time as one line with every point labelled; the table carries the detail."""
    if not history:
        return ""
    width, height, left, right, top, bottom = 720, 220, 44, 44, 24, 34
    span_x, span_y = width - left - right, height - top - bottom
    points = []
    for index, row in enumerate(history):
        x = left + (span_x * index / (len(history) - 1) if len(history) > 1 else span_x / 2)
        points.append((x, top + span_y * (1 - row["percent"] / 100), row))
    grid = "".join(
        f'<line x1="{left}" x2="{width - right}" y1="{top + span_y * (1 - level / 100):.1f}" '
        f'y2="{top + span_y * (1 - level / 100):.1f}" stroke="var(--line)"/>'
        f'<text x="{left - 8}" y="{top + span_y * (1 - level / 100) + 4:.1f}" text-anchor="end">{level}%</text>'
        for level in (0, 50, 100)
    )
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y, _) in enumerate(points))
    marks = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="var(--accent)" stroke="var(--card)" stroke-width="2">'
        f"<title>{esc(row['taken'])}: {row['percent']}% ({row['covered']} of {row['roles']})</title></circle>"
        f'<text class="val" x="{x:.1f}" y="{y - 12:.1f}" text-anchor="middle">{row["percent"]}%</text>'
        f'<text x="{x:.1f}" y="{height - 10}" text-anchor="middle">{esc(row["taken"])}</text>'
        for x, y, row in points
    )
    chart = (
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Share of roles with a review across {len(history)} snapshots">{grid}'
        f'<path d="{path}" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round"/>'
        f"{marks}</svg>"
    )
    headers = [("Snapshot", False), ("Roles with a review", True), ("Reviews", True)]
    headers += [("High", True), ("Medium", True), ("Low", True)]
    rows = [
        [
            esc(row["taken"]),
            f"{row['covered']} of {row['roles']} ({row['percent']}%)",
            str(row["reviews"]),
            str(row["high"]),
            str(row["medium"]),
            str(row["low"]),
        ]
        for row in history
    ]
    return (
        "<h2>Trend</h2>"
        '<p class="note">Share of roles with a review in each saved snapshot, and findings by severity.</p>'
        f'<div class="card chart-card">{chart}</div>' + table(headers, rows, "")
    )


def tile(label, value, hint, meter=None, extra="", ring=None):
    if ring is not None:
        return (
            f'<div class="tile ring">{donut(ring)}<div><div class="label">{esc(label)}</div>'
            f'<div class="value">{esc(value)}</div><div class="hint">{esc(hint)}</div></div></div>'
        )
    bar = extra
    if meter is not None:
        bar = (
            f'<div class="meter" role="img" aria-label="{meter}%">'
            f'<i style="width:{meter}%;background:var(--accent)"></i></div>'
        )
    return (
        f'<div class="tile"><div class="label">{esc(label)}</div><div class="value">{esc(value)}</div>'
        f'<div class="hint">{esc(hint)}</div>{bar}</div>'
    )


def decision_bar(counts):
    total = sum(counts.values())
    if not total:
        return '<span class="sub">No decision items</span>'
    parts, legend = [], []
    for key, count in counts.items():
        if not count:
            continue
        color = TONES[DECISION_TONES.get(key, "idle")][1]
        label = DECISION_LABELS.get(key, key)
        parts.append(f'<i style="flex:{count};background:{color}" title="{esc(label)}: {count}"></i>')
        legend.append(f'<span style="--c:{color}">{esc(label)} {count}</span>')
    done = total - counts.get("NotReviewed", 0)
    return (
        f'<div class="bar" role="img" aria-label="{done} of {total} decided">{"".join(parts)}</div>'
        f'<div class="legend">{"".join(legend)}</div>'
    )


def table(headers, rows, empty):
    if not rows:
        return f'<div class="card"><div class="empty">{esc(empty)}</div></div>'
    head = "".join(f'<th class="{"num" if numeric else ""}">{esc(title)}</th>' for title, numeric in headers)
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="{"num" if numeric else ""}">{cell}</td>'
            for cell, (_, numeric) in zip(row, headers, strict=True)
        )
        + "</tr>"
        for row in rows
    )
    return f'<div class="card"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def role_name(roles, review):
    query = scope_text(review)
    for role in roles:
        try:
            if guid(role.get("id")) in query:
                return role.get("displayName")
        except ReviewError:
            continue
    return None


SEVERITY_TONES = {"high": "crit", "medium": "warn", "low": "info"}


def findings_block(findings):
    if findings is None:
        return ""
    if not findings:
        body = '<div class="card"><div class="empty">Nothing to report for the checks that ran.</div></div>'
    else:
        items = "".join(
            '<li class="finding">'
            f"<div>{badge(item['severity'].capitalize(), SEVERITY_TONES[item['severity']])}</div>"
            f"<div><strong>{esc(item['title'])}</strong>"
            f'<div class="sub">{esc(item["subject"])} <span class="id">{esc(item["subjectId"])}</span></div>'
            f"<div>{esc(item['detail'])}</div>"
            f'<div class="sub">Next: {esc(item["action"])}</div></div></li>'
            for item in findings
        )
        body = f'<ul class="card findings">{items}</ul>'
    return (
        "<h2>What needs attention</h2>"
        '<p class="note">Most severe first. Checks that need data this report was generated without '
        "did not run.</p>" + body
    )


def decisions_block(reviews):
    """One collapsible table per review; <details> needs no script."""
    blocks = []
    for review in reviews:
        items = review.get("latestDecisions")
        if not items:
            continue

        def person(item, key):
            value = item.get(key) if isinstance(item.get(key), dict) else {}
            return value.get("displayName") or value.get("id")

        rows = []
        for item in items:
            decision = str(item.get("decision") or "NotReviewed")
            decided = decision != "NotReviewed"
            rows.append(
                [
                    f"<strong>{esc(person(item, 'principal'))}</strong>",
                    badge(DECISION_LABELS.get(decision, decision), DECISION_TONES.get(decision, "idle")),
                    esc(DECISION_LABELS.get(str(item.get("recommendation")), item.get("recommendation"))),
                    esc(person(item, "reviewedBy") if decided else None),
                    esc(item.get("justification")),
                ]
            )
        headers = [("Principal", False), ("Decision", False), ("Recommended", False)]
        headers += [("Reviewed by", False), ("Justification", False)]
        instance = review.get("latestInstance") if isinstance(review.get("latestInstance"), dict) else {}
        start_str = str(instance["startDateTime"])[:10] if instance.get("startDateTime") else "-"
        end_str = str(instance["endDateTime"])[:10] if instance.get("endDateTime") else "-"
        period = f"{start_str} → {end_str}"
        blocks.append(
            f"<details><summary><strong>{esc(review.get('displayName'))}</strong>"
            f'<span class="sub"> · {esc(period)} · {len(items)} item(s)</span></summary>'
            + table(headers, rows, "")
            + "</details>"
        )
    if not blocks:
        return ""
    return (
        "<h2>Decisions in the latest instances</h2>"
        '<p class="note">Open a review to see who decided what, and why.</p>' + "".join(blocks)
    )


def html_report(
    data, *, tenant, generated, demo=False, findings=None, title=None, today=None, days=180, history=None
):
    roles, reviews, rows = data["roles"], data["reviews"], data["coverage"]
    counted = any(row.get("assignments") is not None for row in rows)
    has_eligible = any(row.get("eligibleAssignments") is not None for row in rows)
    deep = any("latestInstance" in review for review in reviews)
    covered = sum(row["covered"] for row in rows)
    missing = len(rows) - covered
    percent = round(100 * covered / len(rows)) if rows else 0
    active = sum(str(r.get("status")) == "InProgress" for r in reviews)
    tiles = [
        tile(
            "Roles with a review", f"{percent}%", f"{covered} of {len(rows)} role definitions", ring=percent
        ),
        tile("Roles without a review", missing, "No definition names these roles"),
        tile("Review definitions", len(reviews), f"{active} in progress"),
    ]
    if counted or has_eligible:
        exposed = sum(
            (row.get("assignments") or 0) + (row.get("eligibleAssignments") or 0)
            for row in rows
            if not row["covered"]
        )
        scope_note = (
            "Direct active and PIM eligible assignments to uncovered roles"
            if counted and has_eligible
            else "PIM eligible assignments to uncovered roles"
            if has_eligible
            else "Direct active assignments to uncovered roles"
        )
        tiles.append(tile("Unreviewed assignments", exposed, scope_note))
    if findings is not None:
        high = sum(item["severity"] == "high" for item in findings)
        tiles.append(tile("Findings", len(findings), f"{high} high severity", extra=severity_bar(findings)))
    most = max([row.get("assignments") or 0 for row in rows] or [0])
    most_el = max([row.get("eligibleAssignments") or 0 for row in rows] or [0])

    def order(row):
        return (
            row["covered"],
            -((row.get("assignments") or 0) + (row.get("eligibleAssignments") or 0)),
            str(row["role"].get("displayName", "")),
        )

    role_headers = [("Role", False), ("Type", False), ("Coverage", False), ("Reviews", True)]
    role_headers += [("Direct assignments", True)] if counted else []
    role_headers += [("Eligible assignments", True)] if has_eligible else []
    role_headers += [("Role ID", False)]
    role_rows = []
    for row in sorted(rows, key=order):
        role = row["role"]
        kind = role_kind(role)
        cells = [
            f"<strong>{esc(role.get('displayName'))}</strong>",
            esc(kind),
            badge("Covered", "good") if row["covered"] else badge("No review", "warn"),
            str(len(row["reviews"])),
        ]
        if counted:
            count = row.get("assignments")
            width = round(100 * count / most) if count and most else 0
            cells.append(
                f'<span class="qty"><i style="width:{width}%"></i></span>{esc(count)}'
                if count is not None
                else esc(None)
            )
        if has_eligible:
            count = row.get("eligibleAssignments")
            width = round(100 * count / most_el) if count and most_el else 0
            cells.append(
                f'<span class="qty"><i style="width:{width}%"></i></span>{esc(count)}'
                if count is not None
                else esc(None)
            )
        cells.append(f'<span class="id">{esc(role.get("id"))}</span>')
        role_rows.append(cells)

    review_headers = [("Review", False), ("Status", False), ("Schedule", False)]
    review_headers += [("Reviewers", True), ("Automatic decisions", False)]
    review_headers += [("Latest instance", False), ("Decisions", False)] if deep else []
    review_rows = []
    for review in reviews:
        settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
        automatic = settings.get("autoApplyDecisionsEnabled") or settings.get("defaultDecisionEnabled")
        status = str(review.get("status") or "-")
        reviewers = review.get("reviewers") if isinstance(review.get("reviewers"), list) else []
        cells = [
            f"<strong>{esc(review.get('displayName'))}</strong>"
            f'<br><span class="sub">Role: {esc(role_name(roles, review) or "other scope")}</span>'
            f'<br><span class="id">{esc(review.get("id"))}</span>',
            badge(status, STATUS_TONES.get(status, "idle")),
            esc(schedule_label(review)),
            str(len(reviewers)),
            badge("Enabled", "warn") if automatic else badge("Off", "good") if settings else esc(None),
        ]
        if deep:
            instance = review.get("latestInstance")
            if isinstance(instance, dict):
                state = str(instance.get("status") or "-")
                start_str = str(instance["startDateTime"])[:10] if instance.get("startDateTime") else "-"
                end_str = str(instance["endDateTime"])[:10] if instance.get("endDateTime") else "-"
                span = f"{esc(start_str)} → {esc(end_str)}"
                cells.append(f"{span}<br>{badge(state, STATUS_TONES.get(state, 'idle'))}")
                cells.append(decision_bar(review.get("decisionCounts", {})))
            else:
                cells += [esc(None), esc(None)]
        review_rows.append(cells)

    marker = '<span class="demo">Fictional demo data</span>' if demo else ""
    if counted and has_eligible:
        assign_footer = (
            "Assignment counts include direct active and PIM eligible assignments; "
            "group members are not counted."
        )
    elif has_eligible:
        assign_footer = (
            "Assignment counts include PIM eligible assignments only; direct active assignments "
            "and group members were not counted."
        )
    else:
        assign_footer = (
            "Assignment counts are direct active assignments only; eligible assignments and group "
            "members are not counted."
        )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Access review coverage report</title><style>{STYLE}</style></head><body><main>"
        '<header><div><div class="eyebrow">Entra ID access review</div>'
        f"<h1>{esc(title or 'Role review coverage')}{marker}</h1>"
        '<div class="sub">Which directory roles are covered by an access review, and which are not.</div>'
        f'</div><div class="meta">Tenant <strong>{esc(tenant)}</strong><br>Generated {esc(generated)}</div>'
        f'</header><section class="tiles">{"".join(tiles)}</section>'
        + findings_block(findings)
        + "<h2>Roles</h2>"
        '<p class="note">Roles without a review come first'
        + (", most assignments first" if counted or has_eligible else "")
        + ".</p>"
        + table(role_headers, role_rows, "No role definitions returned.")
        + "<h2>Review definitions</h2>"
        '<p class="note">Every access review definition in the tenant, including other scopes.</p>'
        + table(review_headers, review_rows, "No review definitions returned.")
        + decisions_block(reviews)
        + schedule_block(reviews, today, days)
        + trend_block(history)
        + "<footer><ul>"
        "<li>Coverage means a review definition names the role. It does not prove that the review is "
        "current, complete or that its decisions were applied.</li>"
        "<li>Reviews of groups that hold a role are not matched to that role.</li>"
        f"<li>{assign_footer}</li>"
        "<li>This file contains tenant data. Share it as you would any access record.</li>"
        "</ul></footer></main></body></html>\n"
    )


def md(value):
    """One table-safe Markdown cell: no line breaks, markup characters escaped."""
    cell = " ".join(str("-" if value is None or value == "" else value).split())
    cell = "".join(c for c in cell if c.isprintable())
    for char in "\\`*_[]<>|#~":
        cell = cell.replace(char, "\\" + char)
    # No @mentions or autolinks from tenant text in tickets and pull requests.
    return cell.replace("@", "\\@").replace("://", ":\\/\\/").replace("www.", "www\\.")


def md_table(headers, rows, empty):
    if not rows:
        return f"_{empty}_\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    lines += ["| " + " | ".join(md(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def markdown_report(data, *, tenant, generated, demo=False, findings=None, title=None):
    """The same report for tickets, wikis and pull requests."""
    roles, reviews, rows = data["roles"], data["reviews"], data["coverage"]
    covered = sum(row["covered"] for row in rows)
    counted = any(row.get("assignments") is not None for row in rows)
    has_eligible = any(row.get("eligibleAssignments") is not None for row in rows)
    percent = round(100 * covered / len(rows)) if rows else 0
    parts = [
        f"# {md(title or 'Role review coverage')}\n",
        f"Tenant **{md(tenant)}** · generated {md(generated)}"
        + (" · fictional demo data" if demo else "")
        + "\n",
        f"- **{percent}%** of roles have a review ({covered} of {len(rows)})",
        f"- **{len(rows) - covered}** role(s) without a review",
        f"- **{len(reviews)}** review definition(s)",
    ]
    if findings is not None:
        high = sum(item["severity"] == "high" for item in findings)
        parts.append(f"- **{len(findings)}** finding(s), {high} high severity")
        parts.append("\n## What needs attention\n")
        parts.append(
            md_table(
                ["Severity", "Finding", "Subject", "Detail", "Next"],
                [[f["severity"], f["title"], f["subject"], f["detail"], f["action"]] for f in findings],
                "Nothing to report for the checks that ran.",
            )
        )
    headers = (
        ["Role", "Type", "Coverage", "Reviews"]
        + (["Direct assignments"] if counted else [])
        + (["Eligible assignments"] if has_eligible else [])
        + ["Role ID"]
    )
    role_rows = []
    for row in sorted(
        rows,
        key=lambda r: (r["covered"], -((r.get("assignments") or 0) + (r.get("eligibleAssignments") or 0))),
    ):
        role = row["role"]
        kind = role_kind(role)
        cells = [
            role.get("displayName"),
            kind,
            "Covered" if row["covered"] else "NO REVIEW",
            len(row["reviews"]),
        ]
        cells += [row.get("assignments")] if counted else []
        cells += [row.get("eligibleAssignments")] if has_eligible else []
        role_rows.append([*cells, role.get("id")])
    parts += ["\n## Roles\n", md_table(headers, role_rows, "No role definitions returned.")]
    review_rows = []
    for review in reviews:
        counts = review.get("decisionCounts")
        progress = None
        if counts:
            progress = ", ".join(f"{DECISION_LABELS.get(k, k)} {n}" for k, n in counts.items() if n)
        review_rows.append(
            [
                review.get("displayName"),
                review.get("status"),
                schedule_label(review),
                role_name(roles, review) or "other scope",
                progress,
                review.get("id"),
            ]
        )
    parts += [
        "\n## Review definitions\n",
        md_table(
            ["Review", "Status", "Schedule", "Role", "Latest decisions", "Review ID"],
            review_rows,
            "No review definitions returned.",
        ),
        "\nCoverage means a review definition names the role. It does not prove that the review is "
        "current, complete or that its decisions were applied. This file contains tenant data.",
    ]
    return "\n".join(parts) + "\n"


SARIF_LEVELS = {"high": "error", "medium": "warning", "low": "note"}


def sarif_report(findings, *, version, tenant=None, artifact_uri=None):
    """Build a SARIF v2.1.0 document for GitHub Code Scanning and Azure DevOps."""
    import hashlib

    from audit import CHECKS

    # GitHub Code Scanning requires a repo-relative physicalLocation.artifactLocation.uri.
    raw_uri = (artifact_uri or "entra-access-review").replace("\\", "/")
    parts = [part for part in raw_uri.split("/") if part and part != "."]
    if raw_uri.startswith("/") or not parts or ".." in parts or ":" in parts[0]:
        uri = "entra-access-review"
    else:
        uri = "/".join(parts)

    rules = []
    for code, (severity, title, needs) in CHECKS.items():
        base_level = SARIF_LEVELS.get(severity.split("/")[0], "warning")
        rules.append(
            {
                "id": code,
                "name": "".join(part.capitalize() for part in code.split("-")),
                "shortDescription": {"text": title},
                "defaultConfiguration": {"level": base_level},
                "properties": {"needs": needs or "none"},
            }
        )
    results = []
    for item in findings:
        code = str(item.get("code") or "finding")
        subject_id = str(item.get("subjectId") or "-")
        subject = str(item.get("subject") or "-")
        severity = str(item.get("severity") or "medium")
        fqn = f"{code}/{subject}/{subject_id}" if code == "expired-exception" else f"{code}/{subject_id}"
        fingerprint = hashlib.sha256(fqn.encode()).hexdigest()[:16]
        props = {
            "severity": severity,
            "subject": subject,
            "subjectId": subject_id,
            "action": str(item.get("action") or ""),
        }
        if item.get("critical"):
            props["critical"] = True
        results.append(
            {
                "ruleId": code,
                "level": SARIF_LEVELS.get(severity, "warning"),
                "message": {
                    "text": (
                        f"{item.get('title', code)}: {subject} ({subject_id}) — "
                        f"{item.get('detail', '')} Next: {item.get('action', '')}"
                    ).strip()
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": 1},
                        },
                        "logicalLocations": [
                            {
                                "name": subject,
                                "fullyQualifiedName": fqn,
                                "kind": "resource",
                            }
                        ],
                    }
                ],
                "partialFingerprints": {"primaryLocationLineHash": fingerprint},
                "properties": props,
            }
        )
    run = {
        "tool": {
            "driver": {
                "name": "EntraIDAccessReviewTool",
                "version": version,
                "informationUri": "https://github.com/p4pryk/EntraIDAccessReviewTool",
                "rules": rules,
            }
        },
        "results": results,
    }
    if tenant:
        run["properties"] = {"tenant": tenant}
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [run],
    }
