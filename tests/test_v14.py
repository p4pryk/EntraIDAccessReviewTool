"""Tests for v1.4 features: bulk fetches, PIM eligible, auth/clouds, lifecycle, policy, SARIF, name resolution."""

import json
from unittest.mock import Mock

import pytest

from app import main
from entra_access_review import ASSIGNMENTS, DEFINITIONS, ELIGIBLE, DemoClient, GraphClient, ReviewError
from report import html_report, markdown_report, snapshot
from test_core import REVIEW, REVIEWER, ROLE, response


def test_bulk_assignments_and_direct_instances_reduce_graph_calls():
    calls = []

    class CountingDemo(DemoClient):
        def request(self, method, path, payload=None):
            calls.append((method, path))
            return super().request(method, path, payload)

    data = snapshot(CountingDemo(), assignments=True, eligible=True, deep=True)
    assignment_calls = [p for _, p in calls if p.startswith(ASSIGNMENTS)]
    eligible_calls = [p for _, p in calls if p.startswith(ELIGIBLE)]
    definition_detail_calls = [
        p
        for _, p in calls
        if p.startswith(DEFINITIONS + "/") and not p.endswith(("/instances", "/decisions"))
    ]
    assert len(assignment_calls) == 1
    assert len(eligible_calls) == 1
    assert definition_detail_calls == []
    by_id = {row["role"]["id"]: row for row in data["coverage"]}
    assert by_id[ROLE]["assignments"] == 2
    assert by_id[ROLE]["eligibleAssignments"] == 1
    assert "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee" in by_id[ROLE]["principals"]


def test_bulk_fallback_to_per_role_when_unfiltered_denied():
    class PerRoleOnly(DemoClient):
        def request(self, method, path, payload=None):
            if path.startswith(ASSIGNMENTS) and "$filter=" not in path:
                raise ReviewError("Graph HTTP 403.")
            if path.startswith(ELIGIBLE) and "$filter=" not in path:
                raise ReviewError("Graph HTTP 403.")
            return super().request(method, path, payload)

    data = snapshot(PerRoleOnly(), assignments=True, eligible=True)
    by_id = {row["role"]["id"]: row for row in data["coverage"]}
    assert by_id[ROLE]["assignments"] == 2
    assert by_id[ROLE]["eligibleAssignments"] == 1

    class NoEligible(DemoClient):
        def eligible_assignments(self, role_id=None):
            raise ReviewError("Graph HTTP 403.")

    partial = snapshot(NoEligible(), eligible=True)
    assert all(row["eligibleAssignments"] is None for row in partial["coverage"])


def test_eligible_cli_commands_and_conflict_detection(capsys, tmp_path):
    assert main(["--demo", "assignments", "--role", ROLE, "--eligible"]) == 0
    out = capsys.readouterr().out
    assert "Active" in out and "Eligible" in out and "2027-01-01" in out

    assert main(["--demo", "assignments", "--role", ROLE, "--eligible", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["assignmentType"] for r in rows] == ["Active", "Active", "Eligible"]

    assert main(["--demo", "coverage", "--assignments", "--eligible"]) == 0
    out = capsys.readouterr().out
    assert "ELIGIBLE" in out

    assert main(["--demo", "overview", "--eligible"]) == 0
    out = capsys.readouterr().out
    assert "ELIGIBLE" in out

    assert main(["--demo", "suggest", "--assignments", "--eligible"]) == 0
    out = capsys.readouterr().out
    assert "1 eligible assignment(s)" in out

    # Billing Auditor (9999...) has eligible principal 4444... who is also reviewer of review 3333...34.
    assert main(["--demo", "audit", "--eligible", "--json"]) == 0
    findings = json.loads(capsys.readouterr().out)
    codes = {(f["code"], f["subjectId"]) for f in findings}
    assert ("unreviewed-assignments", ROLE) in codes
    assert ("reviewer-holds-role", "33333333-3333-4333-8333-333333333334") in codes
    assert any("PIM eligible assignment(s)" in f["detail"] for f in findings)

    # Combined --assignments --eligible wording + zero-assignment role detail
    client = DemoClient()
    client.data["assignments"] = []
    client.data["eligibleAssignments"] = []
    assert main(["--demo", "audit", "--assignments", "--eligible", "--json"], client=client) == 0
    empty_findings = json.loads(capsys.readouterr().out)
    assert any("no direct or PIM eligible assignments" in f["detail"] for f in empty_findings)

    # Both active and eligible on uncovered role
    assert main(["--demo", "audit", "--assignments", "--eligible", "--json"]) == 0
    both = json.loads(capsys.readouterr().out)
    assert any("2 direct and 1 PIM eligible assignment(s)" in f["detail"] for f in both)

    # role dossier and reviewers with --eligible
    assert main(["--demo", "role", "99999999-9999-4999-8999-999999999999", "--eligible"]) == 0
    out = capsys.readouterr().out
    assert "PIM ELIGIBLE ASSIGNMENTS (1)" in out and "permanent" in out and "also a reviewer" in out

    assert main(["--demo", "role", ROLE, "--eligible", "--json"]) == 0
    dossier = json.loads(capsys.readouterr().out)
    assert len(dossier["eligibleAssignmentList"]) == 1

    assert main(["--demo", "reviewers", "--eligible", "--json"]) == 0
    rev_rows = json.loads(capsys.readouterr().out)
    by_rev = {r["id"]: r for r in rev_rows}
    assert by_rev[REVIEWER]["conflicts"] == 1

    # HTML and Markdown reports with --eligible
    html_file = tmp_path / "r.html"
    md_file = tmp_path / "r.md"
    assert main(["--demo", "report", "--assignments", "--eligible", "--out", str(html_file)]) == 0
    assert main(["--demo", "report", "--assignments", "--eligible", "--out", str(md_file)]) == 0
    assert "Eligible assignments" in html_file.read_text(encoding="utf-8")
    assert "Eligible assignments" in md_file.read_text(encoding="utf-8")
    # Also test eligible-only HTML report tile wording
    data_el = snapshot(DemoClient(), eligible=True)
    page = html_report(data_el, tenant="t", generated="now")
    assert "PIM eligible assignments to uncovered roles" in page
    md_text = markdown_report(data_el, tenant="t", generated="now")
    assert "Eligible assignments" in md_text


def test_graph_client_eligible_and_instances_urls():
    session = Mock()
    session.request.side_effect = [
        response(body={"value": []}),
        response(body={"value": []}),
        response(body={"value": []}),
        response(body={"value": []}),
    ]
    client = GraphClient("tok", session=session, sleep=Mock())
    assert client.all_assignments() == []
    assert client.eligible_assignments() == []
    assert client.eligible_assignments(ROLE) == []
    assert client.instances(REVIEW) == []
    urls = [call.args[1] for call in session.request.call_args_list]
    assert urls[0].endswith(f"{ASSIGNMENTS}?$select=id,principalId,roleDefinitionId,directoryScopeId")
    assert ELIGIBLE in urls[1] and "$filter=" not in urls[1]
    assert ELIGIBLE in urls[2] and f"roleDefinitionId eq '{ROLE}'" in urls[2]
    assert urls[3].endswith(f"{DEFINITIONS}/{REVIEW}/instances")
    with pytest.raises(ReviewError):
        client.eligible_assignments("bad-uuid")
