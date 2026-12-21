"""Regression tests for remote-data edge cases and CLI validation order (offline only)."""

import os
import time
from datetime import date
from unittest.mock import Mock

import pytest
import requests

from app import main, role_of
from audit import audit, is_live, review_findings
from entra_access_review import DemoClient, ReviewError, get_token
from report import csv_text, snapshot
from schedule import lane, occurrences, upcoming
from test_core import REVIEWER, ROLE, graph, response

TODAY = "2026-10-17"
GROUP_REVIEW = "33333333-3333-4333-8333-333333333335"


def recurring(start, *, kind="weekly", interval=1, span=None, duration=None):
    settings = {
        "recurrence": {
            "pattern": {"type": kind, "interval": interval},
            "range": {"type": "noEnd", "startDate": start, **(span or {})},
        }
    }
    if duration is not None:
        settings["instanceDurationInDays"] = duration
    return {"id": "r", "displayName": "R", "status": "Completed", "settings": settings}


@pytest.mark.parametrize("duration", [10**9, -5, 0, 3651])
def test_hostile_duration_neither_crashes_nor_stalls(duration):
    review = recurring("2026-01-01", duration=duration)
    started = time.monotonic()
    rows = upcoming([review], TODAY, 30)
    assert rows and all(row["duration"] == 0 and row["closes"] == "-" for row in rows)
    assert len(lane(rows, 30, 60)) == 60
    assert time.monotonic() - started < 2


def test_lane_visits_only_the_window():
    rows = [{"inDays": -10, "duration": 10**9}]
    started = time.monotonic()
    assert lane(rows, 30, 10) == "█" * 10
    assert time.monotonic() - started < 2


def test_numbered_range_stops_after_its_count():
    review = recurring("2026-01-05", span={"type": "numbered", "numberOfOccurrences": 3})
    found = occurrences(review, date(2026, 1, 1), date(2026, 12, 31))
    assert found == [date(2026, 1, 5), date(2026, 1, 12), date(2026, 1, 19)]
    assert occurrences(review, date(2026, 1, 13), date(2026, 12, 31)) == [date(2026, 1, 19)]
    assert not is_live(review, TODAY)
    assert is_live(review, "2026-01-10")
    zero = recurring("2026-01-05", span={"type": "numbered", "numberOfOccurrences": 0})
    assert occurrences(zero, date(2026, 1, 1), date(2026, 12, 31)) == []


def test_numbered_coverage_is_reported_as_historical():
    client = DemoClient()
    quarterly = next(r for r in client.data["reviews"] if r["id"].endswith("3333"))
    quarterly["status"] = "Completed"
    quarterly["settings"]["recurrence"]["range"] = {
        "type": "numbered",
        "numberOfOccurrences": 1,
        "startDate": "2025-01-01",
    }
    assert "stale-coverage" in [f["code"] for f in audit(snapshot(client), TODAY)]


@pytest.mark.parametrize(
    "start,kind,interval,day",
    [
        ("1990-01-01", "weekly", 1, None),
        ("1990-01-03", "weekly", 3, None),
        ("1990-01-31", "absoluteMonthly", 1, 31),
        ("1990-02-28", "absoluteMonthly", 3, 31),
        ("2026-10-20", "absoluteMonthly", 6, None),
    ],
)
def test_skip_ahead_matches_walking_from_the_start(start, kind, interval, day):
    from datetime import timedelta

    from schedule import add_months

    review = recurring(start, kind=kind, interval=interval)
    if day:
        review["settings"]["recurrence"]["pattern"]["dayOfMonth"] = day
    first, last = date(2026, 10, 17), date(2027, 6, 30)
    origin, expected, step = date.fromisoformat(start), [], 0
    while True:
        if kind == "weekly":
            current = origin + timedelta(weeks=interval * step)
        else:
            current = add_months(origin, interval * step, day or origin.day)
        if current > last:
            break
        if current >= first:
            expected.append(current)
        step += 1
    assert expected and occurrences(review, first, last) == expected


def test_ancient_start_is_fast():
    review = recurring("0001-01-01")
    started = time.monotonic()
    assert len(upcoming([review], TODAY, 30)) == 5
    assert time.monotonic() - started < 2


def test_group_review_has_no_role(capsys):
    client = DemoClient()
    group = next(r for r in client.data["reviews"] if r["id"] == GROUP_REVIEW)
    assert role_of(group) == "-"
    active = {"scope": {"query": f"/roleManagement/x?$filter=(roleDefinitionId eq '{ROLE.upper()}')"}}
    assert role_of(active) == ROLE
    assert role_of({"scope": {"query": f"/roleManagement/directory/roleDefinitions/{ROLE}"}}) == ROLE
    assert role_of({"scope": "odd"}) == "-"
    assert main(["--demo", "reviews", "--csv"]) == 0
    line = next(row for row in capsys.readouterr().out.splitlines() if GROUP_REVIEW in row)
    assert line.endswith(",-")
    assert main(["--demo", "details", GROUP_REVIEW]) == 0
    assert "dddddddd-0000" not in next(r for r in capsys.readouterr().out.splitlines() if "Role " in r)


def test_single_reviewer_only_for_one_named_user():
    def codes(reviewers):
        return [f["code"] for f in review_findings({"reviewers": reviewers}, [], TODAY)]

    assert "single-reviewer" in codes([{"query": f"/users/{REVIEWER}"}])
    assert "single-reviewer" not in codes([{"query": f"/groups/{ROLE}/transitiveMembers"}])
    assert "single-reviewer" not in codes([{"query": "./manager"}])


def test_csv_keeps_placeholder_dash_readable():
    body = csv_text([{"a": "-", "b": "-1", "c": "=1"}], [("A", "a"), ("B", "b"), ("C", "c")])
    assert body == "A,B,C\n-,'-1,'=1\n"


def test_create_rejects_malformed_start_before_any_request(capsys):
    client = Mock()
    code = main(["--demo", "create", "--role", ROLE, "--reviewer", REVIEWER, "--start", "1"], client=client)
    assert code == 1 and "YYYY-MM-DD" in capsys.readouterr().err
    client.request.assert_not_called()


@pytest.mark.parametrize(
    "extra,message",
    [
        (["--days", "0"], "--days"),
        (["--format", "md", "--history", "examples/history/2026-04-17.json"], "HTML report"),
        (["--history", "missing.json"], "snapshot"),
    ],
)
def test_report_validates_options_before_reading_the_tenant(extra, message, capsys, tmp_path):
    client = Mock()
    out = str(tmp_path / "report.html")
    assert main(["--demo", "report", "--out", out, *extra], client=client) == 1
    assert message in capsys.readouterr().err
    client.roles.assert_not_called()


def test_missing_environment_names_the_variable(monkeypatch, capsys):
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    assert main(["roles"]) == 1
    assert "AZURE_TENANT_ID" in capsys.readouterr().err
    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", "not-a-uuid")
    with pytest.raises(ReviewError, match="AZURE_CLIENT_ID"):
        get_token()


def test_error_output_honours_color_choice(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert main(["--demo", "--color", "never", "details", ROLE]) == 1
    assert "\x1b[" not in capsys.readouterr().err
    assert main(["--demo", "--color", "always", "details", ROLE]) == 1
    assert "\x1b[31m" in capsys.readouterr().err


def test_get_retries_transient_connection_failures():
    client, session, sleep = graph(requests.ConnectionError("x"), response(body={"value": []}))
    assert client.roles() == []
    assert session.request.call_count == 2 and sleep.call_count == 1
    client, session, _ = graph(*[requests.Timeout("test-token") for _ in range(3)])
    with pytest.raises(ReviewError, match="connection failed") as error:
        client.roles()
    assert session.request.call_count == 3 and "test-token" not in str(error.value)


def test_decisions_instance_match_ignores_case(capsys):
    client = DemoClient()
    review_id = next(iter(client.data["instances"]))
    instance = client.data["instances"][review_id][0]
    instance["id"] = instance["id"].upper()
    client.data.setdefault("decisions", {})[instance["id"].lower()] = []
    assert main(["--demo", "decisions", review_id, "--instance", instance["id"]], client=client) == 0
    assert "Period" in capsys.readouterr().out


def test_role_of_ignores_malformed_ids():
    assert role_of({"scope": {"query": "/roleManagement/directory/roleDefinitions/" + "-" * 36}}) == "-"


def test_numeric_sort_survives_placeholders(capsys):
    client = DemoClient()
    roles = client.data["roles"]
    counts = {roles[0]["id"]: 10, roles[1]["id"]: 9}
    client.data["assignments"] = [
        {"id": f"a{n}-{role}", "principalId": f"p{n}", "roleDefinitionId": role, "directoryScopeId": "/"}
        for role, total in counts.items()
        for n in range(total)
    ]
    original = client.assignments

    def flaky(role_id):
        if role_id == roles[-1]["id"]:
            raise ReviewError("Graph HTTP 403.")
        return original(role_id)

    client.assignments = flaky
    for order in ([], ["--desc"]):
        args = ["--demo", "coverage", "--assignments", "--csv", "--sort", "assignments", *order]
        assert main(args, client=client) == 0
        cells = [line.split(",")[4] for line in capsys.readouterr().out.splitlines()[1:]]
        assert cells[-1] == "-"
        numbers = [int(c) for c in cells[:-1]]
        assert numbers == sorted(numbers, reverse=bool(order)) and 10 in numbers and 9 in numbers


@pytest.mark.parametrize(
    "url",
    [
        "https://graph.microsoft.com/v1.0/roles/..",
        "https://graph.microsoft.com/v1.0/.",
        "https://graph.microsoft.com/v1.0/roles\\..\\beta",
    ],
)
def test_trailing_dot_segments_never_receive_the_token(url):
    client, session, _ = graph(response(body={"value": [], "@odata.nextLink": url}))
    with pytest.raises(ReviewError, match="unsafe"):
        client.roles()
    assert session.request.call_count == 1


def test_late_month_start_is_flagged_in_the_preview(capsys):
    base = ["--demo", "create", "--role", ROLE, "--reviewer", REVIEWER, "--frequency", "monthly"]
    assert main([*base, "--start", "2026-10-31"]) == 0
    assert "Day 31 is missing in some months" in capsys.readouterr().out
    assert main([*base, "--start", "2026-10-28"]) == 0
    assert "missing in some months" not in capsys.readouterr().out


def test_details_escapes_remote_schedule_text(capsys):
    client = DemoClient()
    review = client.data["reviews"][0]
    review["settings"]["recurrence"]["pattern"] = {"type": "\x1b]52;c;evil\x07", "interval": [3]}
    assert main(["--demo", "details", review["id"]], client=client) == 0
    assert "\x1b" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["roles"][0].update(isBuiltIn={"x": 1}),
        lambda d: d["reviews"][0]["settings"]["recurrence"]["pattern"].update(interval={"x": 1}),
        lambda d: d["reviews"][0].update(id=["not", "a", "string"]),
    ],
)
def test_odd_remote_shapes_never_raise(mutate, capsys):
    for command in (["roles"], ["reviews"], ["schedule"], ["audit", "--assignments"], ["reviewers"]):
        client = DemoClient()
        mutate(client.data)
        assert main(["--demo", *command], client=client) in (0, 1)
    out = capsys.readouterr()
    assert "Traceback" not in out.err


def test_unexpected_shape_ends_with_a_short_error(capsys):
    client = Mock()
    client.roles.return_value = [None]
    assert main(["--demo", "roles"], client=client) == 1
    assert "unexpected shape" in capsys.readouterr().err


def test_fail_on_new_ignores_unknown_severities(capsys, tmp_path):
    import json

    paths = []
    for name, findings in (("old", []), ("new", [{"code": "x"}, {"severity": "critical", "code": "y"}])):
        data = snapshot(DemoClient())
        saved = {"format": "entra-access-review-snapshot/1", "tenant": "t", "taken": TODAY}
        saved.update(data=data, findings=findings)
        paths.append(tmp_path / f"{name}.json")
        paths[-1].write_text(json.dumps(saved), encoding="utf-8")
    assert main(["diff", str(paths[0]), "--with", str(paths[1]), "--fail-on-new", "low"]) == 0


def test_deeply_nested_snapshot_is_rejected_cleanly(capsys, tmp_path):
    path = tmp_path / "deep.json"
    path.write_text("[" * 100_000, encoding="utf-8")
    assert main(["trend", str(path)]) == 1
    assert "Could not read a snapshot" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs extra rights on Windows")
def test_exports_never_follow_a_dangling_symlink(capsys, tmp_path):
    victim = tmp_path / "victim.txt"
    link = tmp_path / "out.json"
    link.symlink_to(victim)
    assert main(["--demo", "roles", "--json", "--out", str(link)]) == 1
    assert not victim.exists()
    assert main(["--demo", "report", "--out", str(link)]) == 1
    assert main(["--demo", "snapshot", "--out", str(link)]) == 1
    assert not victim.exists() and "already exists" in capsys.readouterr().err


def test_report_write_is_no_clobber_even_after_the_check(tmp_path, monkeypatch, capsys):
    import app

    target = tmp_path / "r.html"
    real = app.snapshot

    def racing(*args, **kwargs):
        target.write_text("someone else's file", encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(app, "snapshot", racing)
    assert main(["--demo", "report", "--out", str(target)]) == 1
    assert target.read_text(encoding="utf-8") == "someone else's file"


def test_markdown_neutralises_mentions_and_links():
    from report import md

    cell = md("@octo-org/admins see https://evil.example or www.evil.example")
    assert cell.startswith("\\@octo") and "https://" not in cell and "www.e" not in cell


def test_membership_scoped_role_review_counts_as_coverage():
    from entra_access_review import coverage
    from report import role_name

    review = {
        "id": "r",
        "scope": {
            "@odata.type": "#microsoft.graph.principalResourceMembershipsScope",
            "principalScopes": [{"query": "/users", "queryType": "MicrosoftGraph"}],
            "resourceScopes": [{"query": f"/roleManagement/directory/roleDefinitions/{ROLE}"}],
        },
    }
    role = {"id": ROLE, "displayName": "Role"}
    assert coverage([role], [review])[0]["covered"]
    assert role_of(review) == ROLE and role_name([role], review) == "Role"


@pytest.mark.parametrize(
    "command,message",
    [
        (["schedule", "--days", "0"], "--days"),
        (["roles", "--limit", "0"], "--limit"),
        (["roles", "--out", "x.txt"], "--out together"),
        (["snapshot", "--out", "EXISTING"], "already exists"),
        (["audit", "--json", "--out", "EXISTING"], "already exists"),
    ],
)
def test_local_options_fail_before_sign_in(command, message, monkeypatch, capsys, tmp_path):
    import app

    existing = tmp_path / "existing.json"
    existing.write_text("{}", encoding="utf-8")
    command = [str(existing) if part == "EXISTING" else part for part in command]
    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setattr(app, "get_token", Mock(side_effect=AssertionError("signed in")))
    assert main(command) == 1
    assert message in capsys.readouterr().err


def test_trend_and_history_refuse_mixed_tenants(capsys, tmp_path):
    import json

    paths = []
    for tenant in ("a", "b"):
        data = snapshot(DemoClient())
        saved = {"format": "entra-access-review-snapshot/1", "tenant": tenant, "taken": TODAY}
        saved.update(data=data, findings=[])
        paths.append(str(tmp_path / f"{tenant}.json"))
        pathlib_write(paths[-1], json.dumps(saved))
    assert main(["trend", *paths]) == 1
    assert "different tenants" in capsys.readouterr().err
    out = str(tmp_path / "r.html")
    assert main(["--demo", "report", "--out", out, "--history", paths[0]]) == 1
    assert "different tenants" in capsys.readouterr().err
    history = ["examples/history/2026-04-17.json", "examples/history/2026-10-17.json"]
    assert main(["--demo", "report", "--out", out, "--history", *history]) == 0


def pathlib_write(path, body):
    from pathlib import Path

    Path(path).write_text(body, encoding="utf-8")
