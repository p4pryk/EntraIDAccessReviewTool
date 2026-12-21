"""Audit findings, schedule, exports, snapshots and report formats (offline fixture only)."""

import json
from datetime import date

import pytest

from app import main
from audit import audit, compare, is_live, reviewer_ids, worst
from entra_access_review import DemoClient
from report import html_report, markdown_report, md, snapshot
from schedule import add_months, lane, occurrences, ruler, upcoming
from test_core import REVIEW, REVIEWER, ROLE

TODAY = "2026-10-17"
GROUP_REVIEW = "33333333-3333-4333-8333-333333333335"


def codes(findings):
    return [(item["severity"], item["code"]) for item in findings]


def test_audit_runs_only_the_checks_its_data_supports():
    shallow = codes(audit(snapshot(DemoClient()), TODAY))
    assert ("medium", "unreviewed-role") in shallow and ("high", "default-decision") in shallow
    assert not any(code in ("overdue-decisions", "reviewer-holds-role") for _, code in shallow)
    full = audit(snapshot(DemoClient(), assignments=True, deep=True), TODAY)
    assert codes(full)[:2] == [("high", "unreviewed-assignments")] * 2
    assert full[0]["subject"] == "Demo Helpdesk Administrator"
    for code in ("overdue-decisions", "denied-not-applied", "stale-coverage", "reviewer-holds-role"):
        assert code in [item["code"] for item in full]
    assert [item["severity"] for item in full] == sorted(
        (item["severity"] for item in full), key=("high", "medium", "low").index
    )
    assert worst(full, "high") and not worst([f for f in full if f["severity"] == "low"], "medium")


def test_audit_settings_and_reviewer_variants():
    client = DemoClient()
    client.data["assignments"] = [a for a in client.data["assignments"] if not a["id"].endswith("f")]
    quarterly, billing, group = client.data["reviews"]
    quarterly["settings"].update(autoApplyDecisionsEnabled=True, defaultDecisionEnabled=True)
    quarterly["reviewers"] = []
    billing["reviewers"] = [{"query": "/groups/x"}, {"query": "/users/not-a-uuid"}, "odd", {"query": 5}]
    group["settings"]["recurrence"]["range"].update(type="endDate", endDate="2026-01-01")
    client.data["instances"][REVIEW][1]["endDateTime"] = "2026-12-01T00:00:00Z"
    found = codes(audit(snapshot(client, assignments=True, deep=True), TODAY))
    assert ("medium", "default-decision") in found and ("low", "auto-apply") in found
    assert ("medium", "self-review") in found and ("medium", "pending-decisions") in found
    assert ("low", "unreviewed-empty-role") not in found
    group["status"] = "Completed"
    assert reviewer_ids(billing) == [] and not is_live(group, TODAY)
    assert is_live({"settings": {"recurrence": {"pattern": {}}}}, TODAY)
    client.data["assignments"] = []
    found = codes(audit(snapshot(client, assignments=True), TODAY))
    assert found.count(("low", "unreviewed-empty-role")) == 2


def test_audit_command_modes_and_exit_status(capsys, tmp_path):
    assert main(["--demo", "audit"]) == 0
    output = capsys.readouterr().out
    assert "Some checks were skipped. Add --assignments and --deep" in output
    assert main(["--demo", "audit", "--assignments", "--deep", "--fail-on", "high"]) == 2
    output = capsys.readouterr().out
    assert "AUDIT  8 finding(s)" in output and "skipped" not in output
    assert main(["--demo", "audit", "--severity", "high", "--fail-on", "low", "--json"]) == 2
    assert {item["severity"] for item in json.loads(capsys.readouterr().out)} == {"high"}
    assert main(["--demo", "audit", "--sort", "finding", "--limit", "2"]) == 0
    assert "2 finding(s)" in capsys.readouterr().out
    target = tmp_path / "findings.csv"
    assert main(["--demo", "audit", "--csv", "--out", str(target)]) == 0
    assert target.read_text(encoding="utf-8").startswith(
        "SEVERITY,FINDING,SUBJECT,SUBJECT ID,DETAIL,ACTION\n"
    )
    assert main(["--demo", "audit", "--out", str(target)]) == 1
    clean = DemoClient()
    clean.data.update(roles=[], reviews=[])
    assert main(["--demo", "audit", "--assignments", "--deep"], client=clean) == 0
    assert "Nothing to report" in capsys.readouterr().out


def test_list_options_sort_limit_wide_and_out(capsys, tmp_path):
    assert (
        main(["--demo", "coverage", "--assignments", "--sort", "assignments", "--desc", "--limit", "1"]) == 0
    )
    output = capsys.readouterr().out
    assert "Demo Helpdesk Administrator" in output and "Demo Security Reader" not in output
    assert main(["--demo", "roles", "--sort", "role", "--json"]) == 0
    names = [row["displayName"] for row in json.loads(capsys.readouterr().out)]
    assert names == sorted(names)
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "Demo " + "long " * 20
    assert main(["--demo", "roles", "--wide"], client=client) == 0
    assert "..." not in capsys.readouterr().out
    target = tmp_path / "roles.json"
    assert main(["--demo", "roles", "--json", "--out", str(target)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and "Wrote 4 role(s)" in captured.err
    assert len(json.loads(target.read_text(encoding="utf-8"))) == 4
    for bad in (
        ["roles", "--json", "--out", str(target)],
        ["roles", "--out", str(target), "--force"],
        ["roles", "--json", "--out", str(tmp_path / "none" / "x.json")],
        ["roles", "--sort", "nothing"],
        ["roles", "--limit", "0"],
    ):
        assert main(["--demo", *bad]) == 1
    assert "Unknown sort column. Choose one of: role, type, role id." in capsys.readouterr().err
    assert main(["--demo", "roles", "--json", "--out", str(target), "--force"]) == 0


def test_schedule_occurrences_and_timeline(capsys):
    reviews = DemoClient().reviews()
    rows = upcoming(reviews, TODAY, 120)
    assert [row["opens"] for row in rows] == [
        "2026-11-01",
        "2026-12-01",
        "2027-01-01",
        "2027-01-01",
        "2027-02-01",
    ]
    assert rows[0]["closes"] == "2026-11-06" and rows[0]["inDays"] == 15
    strip = lane([rows[0]], 120, 60, ("#", "."))
    assert len(strip) == 60 and strip.count("#") >= 2 and strip.startswith(".")
    assert ruler(TODAY, 120, 60).startswith("Oct")
    assert add_months(date(2026, 1, 31), 1, 31) == date(2026, 2, 28)

    def review(pattern, span):
        return {"settings": {"recurrence": {"pattern": pattern, "range": span}}}

    first, last = date(2026, 10, 17), date(2026, 12, 31)
    weekly = review({"type": "weekly", "interval": 2}, {"startDate": "2026-10-20"})
    assert len(occurrences(weekly, first, last)) == 6
    ended = review(
        {"type": "weekly", "interval": 1},
        {"startDate": "2026-10-20", "type": "endDate", "endDate": "2026-10-28"},
    )
    assert len(occurrences(ended, first, last)) == 2
    once = {"settings": {"recurrence": {"range": {"startDate": "2026-11-02"}}}}
    assert occurrences(once, first, last) == [date(2026, 11, 2)]
    for odd in (
        {},
        {"settings": {"recurrence": {"range": {"startDate": "soon"}}}},
        review({"type": "weekly", "interval": 0}, {"startDate": "2026-10-20"}),
        review({"type": "relativeMonthly", "interval": 1}, {"startDate": "2026-10-20"}),
        review({"type": "absoluteMonthly", "interval": 1200}, {"startDate": "9990-01-01"}),
    ):
        assert occurrences(odd, first, date(9999, 1, 1) if "9990" in str(odd) else last) in (
            [],
            [date(9990, 1, 1)],
        )
    assert main(["--demo", "schedule", "--days", "120"]) == 0
    output = capsys.readouterr().out
    assert "next 120 days from 2026-10-17" in output and "5 instance(s)" in output and "█" in output
    assert main(["--demo", "schedule", "--role", ROLE]) == 0
    assert "No review opens in this window" in capsys.readouterr().out
    assert main(["--demo", "schedule", "--csv", "--limit", "1"]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("2026-11-01,15,2026-11-06,Demo admins")
    assert main(["--demo", "schedule", "--days", "0"]) == 1


def test_suggest_prints_commands_without_running_them(capsys):
    client = DemoClient()
    assert main(["--demo", "suggest", "--assignments", "--reviewer", REVIEWER], client=client) == 0
    output = capsys.readouterr().out
    assert "2 role(s) without a review" in output and "(4 direct assignment(s))" in output
    assert (
        f"create --role 88888888-8888-4888-8888-888888888888 --reviewer {REVIEWER} --frequency quarterly"
        in output
    )
    assert len(client.reviews()) == 3 and "USER_UUID" not in output
    assert main(["--demo", "suggest", "--frequency", "monthly"]) == 0
    assert "Replace USER_UUID" in capsys.readouterr().out
    client.data["roles"] = client.data["roles"][1:2]
    assert main(["--demo", "suggest"], client=client) == 0
    assert "Every role is named" in capsys.readouterr().out


def test_snapshot_and_diff_track_changes(capsys, tmp_path):
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    client = DemoClient()
    deep = ["--assignments", "--deep"]
    assert main(["--demo", "snapshot", "--out", str(old), *deep], client=client) == 0
    assert main(["--demo", "diff", str(old), *deep], client=client) == 0
    assert "No differences" in capsys.readouterr().out
    client.data["reviews"][0]["status"] = "Completed"
    del client.data["reviews"][1]
    client.data["roles"].append({"id": REVIEWER, "displayName": "Demo new role", "isBuiltIn": False})
    del client.data["roles"][0]
    client.data["reviews"].append(
        {
            "id": ROLE,
            "displayName": "Demo helpdesk review",
            "status": "NotStarted",
            "reviewers": [{}, {}],
            "scope": {
                "query": "/roleManagement/directory/roleDefinitions/88888888-8888-4888-8888-888888888888"
            },
        }
    )
    assert main(["--demo", "diff", str(old), *deep, "--fail-on-new", "medium"], client=client) == 2
    output = capsys.readouterr().out
    for expected in (
        "2 of 4 to 2 of 4 role(s)",
        "Coverage gained (1)",
        "Coverage lost (1)",
        "Roles added (1)",
        "Roles removed (1)",
        "Reviews added (1)",
        "Reviews removed (1)",
        "Demo quarterly access review: InProgress to Completed",
        "New findings",
        "Resolved findings",
    ):
        assert expected in output
    assert main(["--demo", "snapshot", "--out", str(new), *deep], client=client) == 0
    assert main(["--demo", "snapshot", "--out", str(new)], client=client) == 1
    capsys.readouterr()
    assert main(["diff", str(old), "--with", str(new), "--json", "--fail-on-new", "high"]) == 2
    assert capsys.readouterr().out.lstrip().startswith("{")
    assert main(["diff", str(old), "--with", str(new)]) == 0
    assert "| OFFLINE / two saved snapshots" in capsys.readouterr().out
    assert main(["--demo", "diff", str(old), "--with", str(new), "--json"]) == 0
    change = json.loads(capsys.readouterr().out)
    assert change["coverageLost"][0]["name"] == "Demo Billing Auditor"
    assert compare({}, {}, [], [])["coveredAfter"] == 0
    other = json.loads(new.read_text(encoding="utf-8"))
    other["tenant"] = "someone else"
    new.write_text(json.dumps(other), encoding="utf-8")
    assert main(["--demo", "diff", str(old), "--with", str(new)]) == 1
    assert "different tenants" in capsys.readouterr().err
    for body in (
        "not json",
        "{}",
        '{"format": "x", "data": {}, "findings": []}',
        json.dumps({**other, "findings": [1]}),
    ):
        new.write_text(body, encoding="utf-8")
        assert main(["--demo", "diff", str(new)]) == 1
    assert main(["--demo", "diff", str(tmp_path / "missing.json")]) == 1
    assert "Could not read a snapshot" in capsys.readouterr().err


def test_report_formats_title_findings_and_open(capsys, tmp_path):
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "Demo |pipe| <b>*bold*</b>"
    page, text = tmp_path / "r.html", tmp_path / "r.md"
    opened = []
    import app

    args = app.parser().parse_args(
        [
            "--demo",
            "report",
            "--assignments",
            "--deep",
            "--out",
            str(page),
            "--title",
            "Demo Q4 <review>",
            "--open",
        ]
    )
    app.write_report(args, client, "DEMO", False, opener=opened.append)
    html = page.read_text(encoding="utf-8")
    assert opened == [page.resolve().as_uri()]
    assert "Demo Q4 &lt;review&gt;" in html and "What needs attention" in html and "<details>" in html
    assert "Denied access was not removed" in html and "Demo Reviewer Grace" in html
    assert "<b>" not in html and "<script" not in html
    assert main(["--demo", "report", "--assignments", "--deep", "--out", str(text)], client=client) == 0
    markdown = text.read_text(encoding="utf-8")
    assert markdown.startswith("# Role review coverage\n") and "Markdown." in capsys.readouterr().out
    assert (
        "Demo \\|pipe\\| \\<b\\>\\*bold\\*\\</b\\>" in markdown
        and "| high | Assigned role has no review |" in markdown
    )
    assert "Approved 1, Not reviewed 2" in markdown and "other scope" in markdown
    assert main(["--demo", "report", "--format", "md", "--out", str(tmp_path / "x.txt")]) == 0
    assert (tmp_path / "x.txt").read_text(encoding="utf-8").startswith("# ")
    assert main(["--demo", "report", "--title", " ", "--out", str(tmp_path / "t.html")]) == 1
    empty = {"roles": [], "reviews": [], "coverage": []}
    assert "_No role definitions returned._" in markdown_report(
        empty, tenant="t", generated="now", findings=[]
    )
    assert "Nothing to report" in html_report(empty, tenant="t", generated="now", findings=[])
    assert "Findings" not in markdown_report(empty, tenant="t", generated="now")
    assert md(None) == "-" and md("a\nb\x1b") == "a b"


def test_overview_lists_what_needs_attention(capsys):
    assert main(["--demo", "overview", "--assignments"]) == 0
    output = capsys.readouterr().out
    assert (
        "NEEDS ATTENTION" in output
        and "HIGH    Assigned role has no review: Demo Helpdesk Administrator" in output
    )
    assert "more. Full list: audit --assignments --deep" in output


@pytest.mark.parametrize("command", [["audit"], ["schedule"], ["roles"]])
def test_new_commands_have_plain_ascii_fallback(command, capsys, monkeypatch):
    import app

    monkeypatch.setattr(app, "unicode_ok", lambda: False)
    assert main(["--demo", *command]) == 0
    assert capsys.readouterr().out.isascii()


PRIVILEGED = "22222222-2222-4222-8222-222222222222"


def test_role_dossier_gathers_assignments_reviews_and_findings(capsys):
    assert main(["--demo", "role", PRIVILEGED, "--deep"]) == 0
    output = capsys.readouterr().out
    assert "Covered by 1 review(s)" in output and "Next review  2027-01-01 (in 76 days)" in output
    assert "also a reviewer of this role" in output and "Review period ended with open decisions" in output
    assert main(["--demo", "role", ROLE]) == 0
    output = capsys.readouterr().out
    assert "NO REVIEW" in output and "none scheduled" in output and "Add --deep" in output
    assert main(["--demo", "role", PRIVILEGED, "--json"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert len(record["assignmentList"]) == 3 and record["upcoming"][0] == "2027-01-01"
    assert main(["--demo", "role", REVIEWER]) == 1
    client = DemoClient()
    client.data["assignments"], client.data["reviews"] = [], []
    client.data["roles"][0]["id"] = REVIEWER
    assert main(["--demo", "role", REVIEWER], client=client) == 0

    class Wrong(DemoClient):
        def request(self, method, path, payload=None):
            return {"id": REVIEWER}

    assert main(["--demo", "role", ROLE], client=Wrong()) == 1


def test_reviewer_workload_counts_open_items_and_conflicts(capsys):
    assert main(["--demo", "reviewers", "--assignments", "--deep"]) == 0
    output = capsys.readouterr().out
    grace = next(line for line in output.splitlines() if "Demo Reviewer Grace" in line)
    assert grace.split()[-3:] == ["3", "2", "1"] and "Add --assignments" not in output
    assert main(["--demo", "reviewers"]) == 0
    assert "Add --assignments and --deep" in capsys.readouterr().out
    assert main(["--demo", "reviewers", "--deep", "--csv"]) == 0
    assert "REVIEW NAMES" in capsys.readouterr().out.splitlines()[0]


def test_markdown_output_mode_and_check_catalogue(capsys, monkeypatch):
    assert main(["--demo", "roles", "--md"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["| Role | Type | Role id |", "| --- | --- | --- |"] and len(lines) == 6
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    assert main(["audit", "--checks"]) == 0
    output = capsys.readouterr().out
    assert "OFFLINE / no tenant contacted" in output and "denied-not-applied" in output
    assert main(["--demo", "audit", "--only", "single-reviewer", "--json"]) == 0
    assert [f["code"] for f in json.loads(capsys.readouterr().out)] == ["single-reviewer"]
    assert main(["--demo", "audit", "--ignore", "default-decision", "--fail-on", "high"]) == 0
    assert "decided automatically" not in capsys.readouterr().out
    assert main(["--demo", "audit", "--ignore", "nonsense"]) == 1
    assert "Unknown check 'nonsense'" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and "entra-access-review 1." in capsys.readouterr().out


def test_trend_reads_snapshots_without_a_tenant(capsys, tmp_path, monkeypatch):
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    paths = []
    for index, taken in enumerate(("2026-07-01", "2026-04-01", "2026-10-01")):
        client = DemoClient()
        client.data["reviews"] = client.data["reviews"][: {0: 1, 1: 0, 2: 3}[index]]
        data = snapshot(client)
        saved = {
            "format": "entra-access-review-snapshot/1",
            "tenant": "DEMO — fictional tenant",
            "taken": taken,
        }
        saved.update(data=data, findings=audit(data, taken) + [{"severity": "odd"}])
        paths.append(tmp_path / f"{index}.json")
        paths[-1].write_text(json.dumps(saved), encoding="utf-8")
    names = [str(path) for path in paths]
    assert main(["trend", *names]) == 0
    output = capsys.readouterr().out
    assert output.index("2026-04-01") < output.index("2026-07-01") < output.index("2026-10-01")
    assert "Coverage up 50 points since 2026-04-01" in output and "2/4" in output
    assert main(["trend", names[0]]) == 0 and "since" not in capsys.readouterr().out
    assert main(["trend", names[2], names[1]]) == 0
    assert main(["trend", names[0], names[0]]) == 0
    assert "Coverage unchanged" in capsys.readouterr().out
    assert main(["trend", *names, "--json"]) == 0
    assert [row["percent"] for row in json.loads(capsys.readouterr().out)] == [0, 25, 50]
    assert main(["trend", *names, "--sort", "taken", "--desc", "--limit", "1"]) == 0
    assert main(["trend", *names, "--out", str(tmp_path / "x")]) == 1
    assert main(["trend", str(tmp_path / "missing.json")]) == 1
    page = tmp_path / "r.html"
    assert main(["--demo", "report", "--out", str(page), "--history", *names, "--days", "400"]) == 0
    html = page.read_text(encoding="utf-8")
    assert "<h2>Trend</h2>" in html and "Upcoming reviews" in html and 'class="donut"' in html
    assert html.count("<circle") == 5 and "<script" not in html
    assert main(["--demo", "report", "--out", str(page), "--force", "--days", "0"]) == 1
    client = DemoClient()
    client.data["reviews"] = client.data["reviews"][1:2]
    assert main(["--demo", "report", "--out", str(page), "--force"], client=client) == 0
    assert "No review opens in this window." in page.read_text(encoding="utf-8")
    capsys.readouterr()
    flat = [
        {"taken": "a", "roles": 0, "covered": 0, "percent": 0, "reviews": 0, "high": 0, "medium": 0, "low": 0}
    ]
    assert "<circle" in html_report(
        {"roles": [], "reviews": [], "coverage": []}, tenant="t", generated="n", history=flat
    )


def test_notify_is_opt_in_and_visible(capsys):
    args = ["--demo", "create", "--role", ROLE, "--reviewer", REVIEWER]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "email OFF" in output and '"mailNotificationsEnabled": false' in output
    assert main([*args, "--notify"]) == 0
    output = capsys.readouterr().out
    assert "email ON" in output and '"reminderNotificationsEnabled": true' in output
