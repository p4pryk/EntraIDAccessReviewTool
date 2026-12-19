"""Shareable exports: a self-contained HTML report and spreadsheet-safe CSV.

The report is a static file: no scripts, no external requests, every remote value escaped.
"""

import csv
import html
import io

from entra_access_review import ReviewError, coverage, guid, schedule_label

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
    """The instance that started last; ISO timestamps sort as text."""
    dated = [i for i in instances if isinstance(i.get("startDateTime"), str)]
    return max(dated, key=lambda i: i["startDateTime"]) if dated else (instances[-1] if instances else None)


def snapshot(client, *, assignments=False, deep=False):
    """Collect one consistent picture of roles and reviews. Extra detail costs extra requests."""
    roles, reviews = client.roles(), client.reviews()
    rows = coverage(roles, reviews)
    if assignments:
        for row in rows:
            try:
                row["assignments"] = len(client.assignments(row["role"].get("id")))
            except ReviewError:
                row["assignments"] = None
    if deep:
        for review in reviews:
            try:
                instance = latest_instance(client.details(review.get("id"))["instances"])
                review["latestInstance"] = instance
                if instance:
                    review["decisionCounts"] = tally(client.decisions(review["id"], instance.get("id")))
            except ReviewError:
                review["latestInstance"] = None
    return {"roles": roles, "reviews": reviews, "coverage": rows}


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
            cells.append("'" + cell if cell[:1] in ("=", "+", "-", "@") else cell)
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


def tile(label, value, hint, meter=None):
    bar = ""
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
    scope = review.get("scope")
    query = str(scope.get("query") if isinstance(scope, dict) else "").lower()
    for role in roles:
        try:
            if guid(role.get("id")) in query:
                return role.get("displayName")
        except ReviewError:
            continue
    return None


def html_report(data, *, tenant, generated, demo=False):
    roles, reviews, rows = data["roles"], data["reviews"], data["coverage"]
    counted = any("assignments" in row for row in rows)
    deep = any("latestInstance" in review for review in reviews)
    covered = sum(row["covered"] for row in rows)
    missing = len(rows) - covered
    percent = round(100 * covered / len(rows)) if rows else 0
    active = sum(str(r.get("status")) == "InProgress" for r in reviews)
    tiles = [
        tile("Roles with a review", f"{percent}%", f"{covered} of {len(rows)} role definitions", percent),
        tile("Roles without a review", missing, "No definition names these roles"),
        tile("Review definitions", len(reviews), f"{active} in progress"),
    ]
    if counted:
        exposed = sum(row.get("assignments") or 0 for row in rows if not row["covered"])
        tiles.append(tile("Unreviewed assignments", exposed, "Direct active assignments to uncovered roles"))

    def order(row):
        return (row["covered"], -(row.get("assignments") or 0), str(row["role"].get("displayName", "")))

    role_headers = [("Role", False), ("Type", False), ("Coverage", False), ("Reviews", True)]
    role_headers += [("Direct assignments", True)] if counted else []
    role_headers += [("Role ID", False)]
    role_rows = []
    for row in sorted(rows, key=order):
        role = row["role"]
        kind = {True: "Built-in", False: "Custom"}.get(role.get("isBuiltIn"))
        cells = [
            f"<strong>{esc(role.get('displayName'))}</strong>",
            esc(kind),
            badge("Covered", "good") if row["covered"] else badge("No review", "warn"),
            str(len(row["reviews"])),
        ]
        if counted:
            cells.append(esc(row.get("assignments")))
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
            if instance:
                state = str(instance.get("status") or "-")
                span = f"{esc(str(instance.get('startDateTime'))[:10])} → "
                span += esc(str(instance.get("endDateTime"))[:10])
                cells.append(f"{span}<br>{badge(state, STATUS_TONES.get(state, 'idle'))}")
                cells.append(decision_bar(review.get("decisionCounts", {})))
            else:
                cells += [esc(None), esc(None)]
        review_rows.append(cells)

    marker = '<span class="demo">Fictional demo data</span>' if demo else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Access review coverage report</title><style>{STYLE}</style></head><body><main>"
        '<header><div><div class="eyebrow">Entra ID access review</div>'
        f"<h1>Role review coverage{marker}</h1>"
        '<div class="sub">Which directory roles are covered by an access review, and which are not.</div>'
        f'</div><div class="meta">Tenant <strong>{esc(tenant)}</strong><br>Generated {esc(generated)}</div>'
        f'</header><section class="tiles">{"".join(tiles)}</section>'
        "<h2>Roles</h2>"
        '<p class="note">Roles without a review come first'
        + (", most direct assignments first" if counted else "")
        + ".</p>"
        + table(role_headers, role_rows, "No role definitions returned.")
        + "<h2>Review definitions</h2>"
        '<p class="note">Every access review definition in the tenant, including other scopes.</p>'
        + table(review_headers, review_rows, "No review definitions returned.")
        + "<footer><ul>"
        "<li>Coverage means a review definition names the role. It does not prove that the review is "
        "current, complete or that its decisions were applied.</li>"
        "<li>Reviews of groups that hold a role are not matched to that role.</li>"
        "<li>Assignment counts are direct active assignments only; eligible assignments and group "
        "members are not counted.</li>"
        "<li>This file contains tenant data. Share it as you would any access record.</li>"
        "</ul></footer></main></body></html>\n"
    )
