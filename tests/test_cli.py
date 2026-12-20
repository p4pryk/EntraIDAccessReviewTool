import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import main
from entra_access_review import DemoClient, ReviewError, confirmation, create_plan
from test_core import REVIEW, REVIEWER, ROLE

CREATE = ["--demo", "create", "--role", ROLE, "--reviewer", REVIEWER]


def test_demo_dry_run_without_credentials(capsys):
    client = DemoClient()
    assert main(CREATE, client=client) == 0
    assert "DRY RUN: no change sent" in capsys.readouterr().out
    assert len(client.reviews()) == 3


def test_main_flow(capsys):
    client = DemoClient()
    for command in ("roles", "reviews"):
        assert main(["--demo", command], client=client) == 0
    assert main(["--demo", "assignments", "--role", ROLE], client=client) == 0
    assert main(["--demo", "details", REVIEW], client=client) == 0
    plan = create_plan(client, "DEMO — fictional tenant", ROLE, [REVIEWER], "once", "2026-10-17", "all")
    assert main(CREATE + ["--apply"], client=client, input_fn=lambda _: confirmation(plan)) == 0
    assert len(client.reviews()) == 4
    assert main(["--demo", "delete", REVIEW], client=client) == 0
    assert len(client.reviews()) == 4
    assert "simulated change" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["y", "yes", "POST wrong", ""])
def test_confirmation_refuses_wrong_input(answer, capsys):
    client = DemoClient()
    assert main(CREATE + ["--apply"], client=client, input_fn=lambda _: answer) == 1
    assert len(client.reviews()) == 3
    assert "Confirmation did not match" in capsys.readouterr().err


def test_eof_and_past_date(capsys):
    def eof(_):
        raise EOFError

    assert main(CREATE + ["--apply"], input_fn=eof) == 1
    assert main(CREATE + ["--start", "2020-01-01"]) == 1
    assert main(["--demo", "details", "not-a-uuid"]) == 1


def test_real_demo_subprocess_repeatable():
    root = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("AZURE_")}
    outputs = [
        subprocess.run(  # noqa: S603 - constant local script, no shell
            [sys.executable, "app.py", *CREATE],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
        for _ in range(2)
    ]
    assert outputs[0] == outputs[1]
    assert "DEMO / NO NETWORK" in outputs[0]
    assert "DRY RUN" in outputs[0]


def test_demo_fixtures_are_fictional():
    data = DemoClient().data
    assert all(r["displayName"].startswith("Demo") for r in data["roles"] + data["reviews"])
    assert json.loads(json.dumps(data)) == data


def test_full_demo_walkthrough_has_no_network(capsys):
    import runpy

    runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples" / "demo.py"), run_name="__main__")
    output = capsys.readouterr().out
    assert "Demo complete: three fictional reviews remain" in output
    assert output.count("DEMO: simulated change") == 2


def test_delete_wrong_confirmation(capsys):
    client = DemoClient()
    assert main(["--demo", "delete", REVIEW, "--apply"], client=client, input_fn=lambda _: "yes") == 1
    assert len(client.reviews()) == 3


@pytest.mark.parametrize(
    "args", [["roles"], ["reviews"], ["assignments", "--role", ROLE], ["details", REVIEW]]
)
def test_json_mode_is_parseable_without_banner(args, capsys):
    assert main(["--demo", *args, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert isinstance(result, (list, dict))


def test_inventory_names_cannot_inject_terminal_controls(capsys):
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "malicious\x1b[2J\nROLE"
    assert main(["--demo", "roles"], client=client) == 0
    output = capsys.readouterr().out
    assert "\x1b" not in output
    assert "\\u001b" in output and "\\nROLE" in output


def test_empty_inventory_and_long_names(capsys):
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "Long role " * 20
    assert main(["--demo", "roles"], client=client) == 0
    assert "..." in capsys.readouterr().out
    client.data["roles"] = []
    assert main(["--demo", "roles"], client=client) == 0
    assert "No results." in capsys.readouterr().out


def test_no_arguments_shows_help_without_credentials(capsys):
    assert main([]) == 0
    assert "usage:" in capsys.readouterr().out


PRIVILEGED = "22222222-2222-4222-8222-222222222222"


def test_coverage_reports_gaps_and_exit_status(capsys):
    assert main(["--demo", "coverage"]) == 0
    output = capsys.readouterr().out
    assert "2 of 4 role(s) have a review; 2 without." in output
    assert output.count("NO REVIEW") == 2 and "Covered" in output
    assert main(["--demo", "coverage", "--gaps", "--fail-on-gaps"]) == 2
    assert "Covered" not in capsys.readouterr().out
    assert main(["--demo", "coverage", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["covered"] for row in rows] == [False, True, False, True]
    client = DemoClient()
    client.data["roles"] = client.data["roles"][1:2]
    assert main(["--demo", "coverage", "--fail-on-gaps"], client=client) == 0


def test_inventory_filters(capsys):
    assert main(["--demo", "roles", "--search", "PRIV", "--json"]) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == [PRIVILEGED]
    assert main(["--demo", "reviews", "--status", "inprogress", "--role", PRIVILEGED]) == 0
    assert "Quarterly" in capsys.readouterr().out
    assert main(["--demo", "reviews", "--status", "Applied"]) == 0
    assert "No results." in capsys.readouterr().out
    assert main(["--demo", "reviews", "--role", ROLE, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_details_summary_and_instances(capsys):
    assert main(["--demo", "details", REVIEW]) == 0
    output = capsys.readouterr().out
    assert "Quarterly / starts 2026-07-01" in output
    assert "Role         " + PRIVILEGED in output
    assert "2 instance(s)" in output and "2026-10-08" in output
    client = DemoClient()
    client.data["instances"] = {}
    client.data["reviews"][0].update(scope="odd", settings={"autoApplyDecisionsEnabled": True})
    assert main(["--demo", "details", REVIEW], client=client) == 0
    output = capsys.readouterr().out
    assert "No instances yet." in output and "Auto-apply ON" in output


def test_create_preview_warns_about_existing_review(capsys):
    args = ["--demo", "create", "--role", PRIVILEGED, "--reviewer", REVIEWER]
    assert main(args) == 0
    assert "WARNING: 1 review(s) already target this role: " + REVIEW in capsys.readouterr().out
    assert main(CREATE) == 0
    assert "No review targets this role yet." in capsys.readouterr().out

    class RoleOnly(DemoClient):
        def reviews(self):
            raise ReviewError("Graph HTTP 403. Check application permissions, consent and licensing.")

    assert main(args, client=RoleOnly()) == 0
    assert "Not checked" in capsys.readouterr().out


def test_color_is_opt_in_and_never_passes_remote_controls(capsys, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "evil\x1b[2J"
    assert main(["--demo", "coverage"], client=client) == 0
    output = capsys.readouterr().out
    assert "\x1b[33mNO REVIEW\x1b[0m" in output and "\x1b[2J" not in output
    assert main(["--demo", "roles", "--json"], client=client) == 0
    assert "\x1b" not in capsys.readouterr().out
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["--demo", "coverage"]) == 0
    assert "\x1b" not in capsys.readouterr().out
    assert main(["--demo", "details", "not-a-uuid"]) == 1


def test_overview_summarises_gaps_and_ranks_by_assignments(capsys, monkeypatch):
    assert main(["--demo", "overview", "--assignments"]) == 0
    output = capsys.readouterr().out
    assert "50%  2 of 4 role(s) have a review" in output
    assert "3 built-in / 1 custom" in output and "1 InProgress, 1 Completed, 1 NotStarted" in output
    assert output.index("Demo Helpdesk Administrator") < output.index("Demo Security Reader")
    assert "Next: python app.py --demo suggest" in output
    assert main(["--demo", "overview", "--json"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"roles", "reviews", "coverage"}
    client = DemoClient()
    client.data["roles"] = client.data["roles"][1:2]
    assert main(["--demo", "overview"], client=client) == 0
    assert "Every role is named by at least one review definition." in capsys.readouterr().out
    client.data["roles"], client.data["reviews"] = [], []
    assert main(["--demo", "overview"], client=client) == 0
    assert "0%  0 of 0" in capsys.readouterr().out

    class Legacy:
        encoding = "cp1252"
        write = staticmethod(lambda text: None)
        isatty = staticmethod(lambda: False)

    import app

    monkeypatch.setattr(app.sys, "stdout", Legacy())
    assert app.meter(1, 2, False, width=4) == "##.."


def test_decisions_default_to_latest_instance(capsys):
    assert main(["--demo", "decisions", REVIEW]) == 0
    output = capsys.readouterr().out
    assert "aaaaaaaa-aaaa-4aaa-8aaa-000000000002" in output and "1 of 3 decided" in output
    assert "1 approved / 0 denied / 0 don't know / 2 not reviewed" in output
    first = "aaaaaaaa-aaaa-4aaa-8aaa-000000000001"
    assert main(["--demo", "decisions", REVIEW, "--instance", first, "--decision", "Deny"]) == 0
    output = capsys.readouterr().out
    assert "Demo Operator Linus" in output and "Demo Operator Ada" not in output
    assert "3 of 3 decided" in output
    assert main(["--demo", "decisions", REVIEW, "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 3
    assert main(["--demo", "decisions", REVIEW, "--csv"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("PRINCIPAL,DECISION") and len(lines) == 4
    client = DemoClient()
    client.data["instances"] = {}
    assert main(["--demo", "decisions", REVIEW], client=client) == 1
    assert "no instances yet" in capsys.readouterr().err


def test_csv_neutralises_spreadsheet_formulas(capsys):
    client = DemoClient()
    client.data["roles"][0]["displayName"] = '=HYPERLINK("http://example.invalid")\nDemo'
    client.data["roles"][1]["displayName"] = "\x1b[2J@SUM(A1)"
    assert main(["--demo", "roles", "--type", "builtin", "--csv"], client=client) == 0
    output = capsys.readouterr().out
    assert "ENTRA ID" not in output and "\x1b" not in output
    lines = output.splitlines()
    assert lines[0] == "ROLE,TYPE,ROLE ID" and len(lines) == 4
    assert lines[1].startswith("\"'=HYPERLINK") and lines[2].startswith("[2J@SUM(A1),")
    assert main(["--demo", "roles", "--type", "custom", "--csv"]) == 0
    assert "Demo Billing Auditor,Custom" in capsys.readouterr().out
    for command in (["reviews"], ["coverage", "--assignments"], ["assignments", "--role", ROLE]):
        assert main(["--demo", *command, "--csv"]) == 0
        assert capsys.readouterr().out.count("\n") >= 2
    with pytest.raises(SystemExit):
        main(["--demo", "roles", "--csv", "--json"])


def test_report_is_static_escaped_and_never_overwrites(tmp_path, capsys):
    target = tmp_path / "report.html"
    client = DemoClient()
    client.data["roles"][0]["displayName"] = "Demo <script>alert(1)</script>"
    args = ["--demo", "report", "--out", str(target), "--assignments", "--deep"]
    assert main(args, client=client) == 0
    page = target.read_text(encoding="utf-8")
    assert "<script" not in page and "&lt;script&gt;" in page
    assert "http://" not in page and "https://" not in page
    assert "default-src 'none'" in page and "Fictional demo data" in page
    assert "Unreviewed assignments" in page and "Not reviewed 2" in page
    assert "1 of 3 decided" in page
    assert main(args, client=client) == 1
    assert "already exists" in capsys.readouterr().err
    assert main([*args, "--force"], client=client) == 0
    assert main(["--demo", "report", "--out", str(tmp_path / "missing" / "r.html")]) == 1
    assert "Could not write" in capsys.readouterr().err
    plain = tmp_path / "plain.html"
    empty = DemoClient()
    empty.data.update(roles=[], reviews=[])
    assert main(["--demo", "report", "--out", str(plain)], client=empty) == 0
    assert "No role definitions returned." in plain.read_text(encoding="utf-8")


def test_create_options_are_visible_in_the_plan(capsys):
    args = [*CREATE, "--frequency", "monthly", "--duration", "14", "--end", "2027-10-17"]
    assert main([*args, "--name", "Demo custom name"]) == 0
    output = capsys.readouterr().out
    assert "Demo custom name" in output and "14 days per review" in output
    assert "until 2027-10-17" in output and '"endDate": "2027-10-17"' in output
    for bad in (
        ["--duration", "0"],
        ["--duration", "28", "--frequency", "monthly"],
        ["--end", "2027-01-01"],
        ["--frequency", "weekly", "--end", "2026-10-17"],
        ["--frequency", "weekly", "--end", "soon"],
        ["--name", "   "],
        ["--name", "bad\x07name"],
    ):
        assert main([*CREATE, *bad]) == 1
    assert main([*CREATE, "--duration", "30"]) == 0
    assert '"endDate": "2026-11-16"' in capsys.readouterr().out


def test_color_flag_overrides_environment(capsys, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["--color", "always", "--demo", "overview"]) == 0
    assert "\x1b[1mOVERVIEW\x1b[0m" in capsys.readouterr().out
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert main(["--color", "never", "--demo", "overview"]) == 0
    assert "\x1b" not in capsys.readouterr().out
