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


def test_sovereign_clouds_and_origin_isolation(monkeypatch):
    from entra_access_review import CLOUDS, cloud_endpoints, get_token

    for name, (auth_host, graph_host) in CLOUDS.items():
        assert cloud_endpoints(name) == (auth_host, graph_host)
        session = Mock()
        session.request.return_value = response(body={"value": []})
        client = GraphClient("tok", session=session, sleep=Mock(), cloud=name)
        assert client.roles() == []
        assert (
            session.request.call_args.args[1] == f"{graph_host}/v1.0/roleManagement/directory/roleDefinitions"
        )
        # Cross-cloud pagination link is rejected.
        other = "usgov" if name == "global" else "global"
        session.request.return_value = response(
            body={
                "value": [],
                "@odata.nextLink": f"{CLOUDS[other][1]}/v1.0/roleManagement/directory/roleDefinitions",
            }
        )
        with pytest.raises(ReviewError, match="unsafe"):
            client.roles()
    with pytest.raises(ReviewError, match="Unsupported cloud"):
        cloud_endpoints("mars")

    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", REVIEWER)
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "fixture-secret")
    post = Mock(return_value=response(body={"access_token": "gov-token"}))
    monkeypatch.setattr("entra_access_review.requests.post", post)
    assert get_token(cloud="usgov") == "gov-token"
    assert post.call_args.args[0].startswith("https://login.microsoftonline.us/")
    assert post.call_args.kwargs["data"]["scope"] == "https://graph.microsoft.us/.default"


def test_oidc_authentication_sources(monkeypatch, tmp_path):
    import requests as req

    from entra_access_review import JWT_BEARER, get_token

    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", REVIEWER)
    monkeypatch.delenv("AZURE_CLIENT_SECRET", raising=False)
    for var in (
        "AZURE_FEDERATED_TOKEN",
        "AZURE_FEDERATED_TOKEN_FILE",
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
        "AZURE_CLIENT_CERTIFICATE_PATH",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1. Direct env token (auto picks oidc)
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN", "oidc.jwt.token")
    post = Mock(return_value=response(body={"access_token": "tok1"}))
    monkeypatch.setattr(req, "post", post)
    assert get_token() == "tok1"
    assert post.call_args.kwargs["data"]["client_assertion_type"] == JWT_BEARER
    assert post.call_args.kwargs["data"]["client_assertion"] == "oidc.jwt.token"

    # 2. Token file
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN")
    tf = tmp_path / "fed.jwt"
    tf.write_text("file.jwt.token\n", encoding="utf-8")
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN_FILE", str(tf))
    assert get_token(auth="oidc") == "tok1"
    assert post.call_args.kwargs["data"]["client_assertion"] == "file.jwt.token"

    tf.write_text("", encoding="utf-8")
    with pytest.raises(ReviewError, match="empty"):
        get_token(auth="oidc")
    tf.write_bytes(b"a" * 70_000)
    with pytest.raises(ReviewError, match="large"):
        get_token(auth="oidc")
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN_FILE", str(tmp_path / "missing.jwt"))
    with pytest.raises(ReviewError, match="Could not read"):
        get_token(auth="oidc")

    # 3. GitHub Actions OIDC endpoint
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN_FILE")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.actions.example/id?x=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "gh-bearer")
    get = Mock(return_value=response(body={"value": "gh.oidc.jwt"}))
    monkeypatch.setattr(req, "get", get)
    assert get_token(auth="oidc") == "tok1"
    assert "audience=api://AzureADTokenExchange" in get.call_args.args[0]
    assert post.call_args.kwargs["data"]["client_assertion"] == "gh.oidc.jwt"

    # Reject non-HTTPS OIDC URL & bad responses
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "http://insecure.example/id")
    with pytest.raises(ReviewError, match="HTTPS"):
        get_token(auth="oidc")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.actions.example/id")
    monkeypatch.setattr(req, "get", Mock(return_value=response(500)))
    with pytest.raises(ReviewError, match="failed"):
        get_token(auth="oidc")
    monkeypatch.setattr(req, "get", Mock(return_value=response(body={"value": ""})))
    with pytest.raises(ReviewError, match="invalid"):
        get_token(auth="oidc")
    monkeypatch.setattr(req, "get", Mock(side_effect=req.Timeout("boom")))
    with pytest.raises(ReviewError, match="unavailable"):
        get_token(auth="oidc")
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    with pytest.raises(ReviewError, match="AZURE_FEDERATED_TOKEN"):
        get_token(auth="oidc")


def test_certificate_authentication_assertion_and_errors(monkeypatch, tmp_path):
    import base64

    import requests as req

    from entra_access_review import build_client_assertion, get_token

    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", REVIEWER)
    monkeypatch.delenv("AZURE_CLIENT_SECRET", raising=False)
    for var in ("AZURE_FEDERATED_TOKEN", "AZURE_FEDERATED_TOKEN_FILE", "ACTIONS_ID_TOKEN_REQUEST_URL"):
        monkeypatch.delenv(var, raising=False)

    fake_der = b"fake-certificate-der-bytes"
    pem = tmp_path / "app.pem"
    pem.write_text(
        "-----BEGIN CERTIFICATE-----\n"
        + base64.b64encode(fake_der).decode()
        + "\n-----END CERTIFICATE-----\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AZURE_CLIENT_CERTIFICATE_PATH", str(pem))
    post = Mock(return_value=response(body={"access_token": "cert-token"}))
    monkeypatch.setattr(req, "post", post)
    signer = Mock(return_value=b"sig-bytes")
    assert get_token(signer=signer) == "cert-token"
    assertion = post.call_args.kwargs["data"]["client_assertion"]
    hdr_b64, claims_b64, sig_b64 = assertion.split(".")
    hdr = json.loads(base64.urlsafe_b64decode(hdr_b64 + "=="))
    claims = json.loads(base64.urlsafe_b64decode(claims_b64 + "=="))
    assert hdr["alg"] == "RS256" and "x5t" in hdr and "x5t#S256" in hdr
    assert claims["iss"] == REVIEWER and claims["sub"] == REVIEWER
    assert claims["exp"] - claims["iat"] == 300
    assert claims["iat"] - claims["nbf"] == 60
    assert sig_b64

    # Thumbprint via env (SHA-1 and SHA-256)
    key_only = tmp_path / "key.pem"
    key_only.write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n", encoding="utf-8")
    monkeypatch.setenv("AZURE_CLIENT_CERTIFICATE_THUMBPRINT", "aa" * 20)
    jwt1 = build_client_assertion("https://login.example/tok", REVIEWER, key_only, now=100, signer=signer)
    hdr1 = json.loads(base64.urlsafe_b64decode(jwt1.split(".")[0] + "=="))
    assert "x5t" in hdr1 and "x5t#S256" not in hdr1
    monkeypatch.setenv("AZURE_CLIENT_CERTIFICATE_THUMBPRINT", "bb" * 32)
    jwt2 = build_client_assertion("https://login.example/tok", REVIEWER, key_only, now=100, signer=signer)
    hdr2 = json.loads(base64.urlsafe_b64decode(jwt2.split(".")[0] + "=="))
    assert "x5t#S256" in hdr2 and "x5t" not in hdr2

    # Invalid cert inputs
    monkeypatch.setenv("AZURE_CLIENT_CERTIFICATE_THUMBPRINT", "not-hex!")
    with pytest.raises(ReviewError, match="hex"):
        build_client_assertion("https://login.example/tok", REVIEWER, key_only, signer=signer)
    monkeypatch.setenv("AZURE_CLIENT_CERTIFICATE_THUMBPRINT", "abcd")
    with pytest.raises(ReviewError, match="SHA-1"):
        build_client_assertion("https://login.example/tok", REVIEWER, key_only, signer=signer)
    monkeypatch.delenv("AZURE_CLIENT_CERTIFICATE_THUMBPRINT")
    with pytest.raises(ReviewError, match="CERTIFICATE"):
        build_client_assertion("https://login.example/tok", REVIEWER, key_only, signer=signer)
    bad_pem = tmp_path / "bad.pem"
    bad_pem.write_text("-----BEGIN CERTIFICATE-----\n!!!\n-----END CERTIFICATE-----\n", encoding="utf-8")
    with pytest.raises(ReviewError, match="invalid"):
        build_client_assertion("https://login.example/tok", REVIEWER, bad_pem, signer=signer)
    bin_pem = tmp_path / "bin.pem"
    bin_pem.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ReviewError, match="UTF-8"):
        build_client_assertion("https://login.example/tok", REVIEWER, bin_pem, signer=signer)
    big_pem = tmp_path / "big.pem"
    big_pem.write_bytes(b"x" * 300_000)
    with pytest.raises(ReviewError, match="large"):
        build_client_assertion("https://login.example/tok", REVIEWER, big_pem, signer=signer)
    with pytest.raises(ReviewError, match="Could not read"):
        build_client_assertion("https://login.example/tok", REVIEWER, tmp_path / "none.pem", signer=signer)
    monkeypatch.delenv("AZURE_CLIENT_CERTIFICATE_PATH")
    with pytest.raises(ReviewError, match="AZURE_CLIENT_CERTIFICATE_PATH"):
        get_token(auth="certificate")


def test_device_code_authentication_and_cli_flags(monkeypatch, capsys):
    import requests as req

    from entra_access_review import get_token

    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", REVIEWER)
    monkeypatch.delenv("AZURE_CLIENT_SECRET", raising=False)
    sleep = Mock()
    clock = iter([0.0, 1.0, 2.0, 3.0, 4.0]).__next__
    notices = []
    post = Mock(
        side_effect=[
            response(
                body={
                    "device_code": "dev-123",
                    "user_code": "ABCD-1234",
                    "verification_uri": "https://microsoft.com/devicelogin",
                    "interval": 2,
                    "expires_in": 60,
                }
            ),
            response(400, {"error": "authorization_pending"}),
            response(400, {"error": "slow_down"}),
            response(200, {"access_token": "dc-token"}),
        ]
    )
    monkeypatch.setattr(req, "post", post)
    assert get_token(auth="device-code", sleep=sleep, monotonic=clock, notify=notices.append) == "dc-token"
    assert notices == ["Sign in at https://microsoft.com/devicelogin and enter code: ABCD-1234"]
    assert [c.args[0] for c in sleep.call_args_list] == [2, 2, 7]

    # Error states: declined, expired, unknown error, timeout, start failure
    for err, expected in (
        ("authorization_declined", "declined"),
        ("expired_token", "expired"),
        ("bad_verification_code", "failed"),
    ):
        post.side_effect = [
            response(body={"device_code": "d", "user_code": "U", "verification_uri": "https://m/d"}),
            response(400, {"error": err}),
        ]
        with pytest.raises(ReviewError, match=expected):
            get_token(
                auth="device-code", sleep=Mock(), monotonic=iter([0.0, 1.0]).__next__, notify=lambda _: None
            )

    post.side_effect = [response(400, {})]
    with pytest.raises(ReviewError, match="could not start"):
        get_token(auth="device-code", sleep=Mock(), notify=lambda _: None)

    post.side_effect = [
        response(body={"device_code": "d", "user_code": "U", "verification_uri": "https://m/d"})
    ]
    with pytest.raises(ReviewError, match="timed out"):
        get_token(
            auth="device-code", sleep=Mock(), monotonic=iter([0.0, 9999.0]).__next__, notify=lambda _: None
        )

    with pytest.raises(ReviewError, match="Unsupported auth mode"):
        get_token(auth="kerberos")

    # CLI --cloud and --auth flags
    monkeypatch.setenv("AZURE_CLOUD", "invalid-cloud")
    assert main(["--demo", "roles"]) == 1
    assert "Unsupported cloud" in capsys.readouterr().err
    monkeypatch.delenv("AZURE_CLOUD")
    monkeypatch.setenv("AZURE_AUTH", "invalid-auth")
    assert main(["--demo", "roles"]) == 1
    assert "Unsupported auth mode" in capsys.readouterr().err
    monkeypatch.delenv("AZURE_AUTH")
    assert main(["--demo", "--cloud", "usgov", "--auth", "oidc", "roles"]) == 0
    capsys.readouterr()

    # Live CLI path invokes get_token with cloud & auth & least-privilege device-code scopes
    fake_tok = Mock(return_value="live-tok")
    monkeypatch.setattr("app.get_token", fake_tok)
    fake_client = DemoClient()
    monkeypatch.setattr("app.GraphClient", Mock(return_value=fake_client))
    assert main(["--cloud", "usgov", "--auth", "device-code", "roles"]) == 0
    out = capsys.readouterr().out
    assert "LIVE (USGOV)" in out
    assert fake_tok.call_args.kwargs["cloud"] == "usgov"
    assert fake_tok.call_args.kwargs["auth"] == "device-code"
    assert fake_tok.call_args.kwargs["scopes"] == "https://graph.microsoft.us/RoleManagement.Read.Directory"
    assert (
        main(
            [
                "--cloud",
                "usgov",
                "--auth",
                "device-code",
                "audit",
                "--eligible",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert fake_tok.call_args.kwargs["scopes"] == (
        "https://graph.microsoft.us/RoleManagement.Read.Directory "
        "https://graph.microsoft.us/RoleEligibilitySchedule.Read.Directory "
        "https://graph.microsoft.us/AccessReview.Read.All"
    )
    assert main(["--cloud", "usgov", "--auth", "device-code", "reviewers", "--resolve-names"]) == 0
    capsys.readouterr()
    assert "https://graph.microsoft.us/Directory.Read.All" in fake_tok.call_args.kwargs["scopes"]


def test_create_with_reviewer_groups_and_fallback_reviewers(capsys):
    from entra_access_review import build_payload

    group = "dddddddd-0000-4000-8000-dddddddddddd"
    fallback = "55555555-5555-4555-8555-555555555555"

    # Group-only review + fallback reviewer
    payload = build_payload(
        {"id": ROLE, "displayName": "Role"},
        None,
        "quarterly",
        "2026-10-17",
        reviewer_groups=[group],
        fallback_reviewers=[fallback],
    )
    assert payload["reviewers"] == [
        {"query": f"/groups/{group}/transitiveMembers/microsoft.graph.user", "queryType": "MicrosoftGraph"}
    ]
    assert payload["fallbackReviewers"] == [{"query": f"/users/{fallback}", "queryType": "MicrosoftGraph"}]

    # CLI dry-run with group only and mixed user + group + fallback
    assert (
        main(["--demo", "create", "--role", ROLE, "--reviewer-group", group, "--fallback-reviewer", fallback])
        == 0
    )
    out = capsys.readouterr().out
    assert "1 explicit group(s)" in out and "Fallback" in out

    assert (
        main(
            [
                "--demo",
                "create",
                "--role",
                ROLE,
                "--reviewer",
                REVIEWER,
                "--reviewer-group",
                group,
            ]
        )
        == 0
    )
    assert "1 explicit user(s), 1 group(s)" in capsys.readouterr().out

    # Missing both --reviewer and --reviewer-group fails before Graph
    assert main(["--demo", "create", "--role", ROLE]) == 1
    assert "--reviewer-group" in capsys.readouterr().err

    with pytest.raises(ReviewError, match="1–10"):
        build_payload(
            {"id": ROLE, "displayName": "Role"},
            [REVIEWER] * 6,
            "once",
            "2026-10-17",
            reviewer_groups=[group] * 5,
        )
    with pytest.raises(ReviewError, match="fallback"):
        build_payload(
            {"id": ROLE, "displayName": "Role"},
            [REVIEWER],
            "once",
            "2026-10-17",
            fallback_reviewers=[fallback] * 11,
        )


def test_update_remind_and_stop_lifecycle(capsys):
    import requests as req

    from entra_access_review import apply_plan, confirmation, remind_plan, stop_plan, update_plan

    client = DemoClient()
    second = "55555555-5555-4555-8555-555555555555"
    group = "dddddddd-0000-4000-8000-dddddddddddd"

    # Empty update refused
    assert main(["--demo", "update", REVIEW], client=client) == 1
    assert "at least one change" in capsys.readouterr().err
    with pytest.raises(ReviewError, match="1 and 89"):
        update_plan(client, "demo", REVIEW, duration=0)
    with pytest.raises(ReviewError, match="1 and 89"):
        update_plan(client, "demo", REVIEW, duration=90)

    # Dry run update
    args = [
        "--demo",
        "update",
        REVIEW,
        "--reviewer",
        REVIEWER,
        "--reviewer",
        second,
        "--reviewer-group",
        group,
        "--fallback-reviewer",
        second,
        "--name",
        "Demo updated quarterly",
        "--duration",
        "10",
        "--notify",
    ]
    assert main(args, client=client) == 0
    out = capsys.readouterr().out
    assert "CHANGE PREVIEW — update review definition" in out
    assert "PUT" in out
    assert "DRY RUN" in out
    assert client.data["reviews"][0]["displayName"] == "Demo quarterly access review"

    # Apply update with exact confirmation and verify PUT preserves recurrence & safeguards
    plan = update_plan(
        client,
        "DEMO — fictional tenant",
        REVIEW,
        reviewers=[REVIEWER, second],
        reviewer_groups=[group],
        fallback_reviewers=[second],
        title="Demo updated quarterly",
        duration=10,
        notify=True,
    )
    assert plan["method"] == "PUT"
    assert "recurrence" in plan["payload"]["settings"]
    assert plan["payload"]["settings"]["autoApplyDecisionsEnabled"] is False
    assert main(args + ["--apply"], client=client, input_fn=lambda _: confirmation(plan)) == 0
    out = capsys.readouterr().out
    assert "simulated change" in out
    assert client.data["reviews"][0]["displayName"] == "Demo updated quarterly"
    assert client.data["reviews"][0]["settings"]["instanceDurationInDays"] == 10
    assert client.data["reviews"][0]["settings"]["mailNotificationsEnabled"] is True
    assert "recurrence" in client.data["reviews"][0]["settings"]
    assert len(client.data["reviews"][0]["reviewers"]) == 3

    # Stale PUT plan refused if review changed between preview and apply
    stale = update_plan(client, "demo", REVIEW, notify=False)
    client.data["reviews"][0]["displayName"] = "Drifted"
    with pytest.raises(ReviewError, match="changed since preview"):
        apply_plan(client, stale, confirmation(stale))

    # Remind: dry run and apply
    assert main(["--demo", "remind", REVIEW], client=client) == 0
    out = capsys.readouterr().out
    assert "CHANGE PREVIEW — send reminder to reviewers" in out and "DRY RUN" in out
    rplan = remind_plan(client, "DEMO — fictional tenant", REVIEW)
    assert (
        main(["--demo", "remind", REVIEW, "--apply"], client=client, input_fn=lambda _: confirmation(rplan))
        == 0
    )
    assert "simulated change" in capsys.readouterr().out

    # Remind on Completed review fails
    assert main(["--demo", "remind", "33333333-3333-4333-8333-333333333334"], client=client) == 1
    assert "not InProgress" in capsys.readouterr().err
    # Remind on review with no instances fails
    assert main(["--demo", "remind", "33333333-3333-4333-8333-333333333335"], client=client) == 1
    assert "no matching instance" in capsys.readouterr().err

    # Stop: dry run, stale check, apply, and verify instance transitions to Completed
    inst_id = "aaaaaaaa-aaaa-4aaa-8aaa-000000000002"
    assert main(["--demo", "stop", REVIEW, "--instance", inst_id], client=client) == 0
    assert "stop active review instance" in capsys.readouterr().out
    splan = stop_plan(client, "DEMO — fictional tenant", REVIEW, inst_id)
    assert (
        main(
            ["--demo", "stop", REVIEW, "--instance", inst_id, "--apply"],
            client=client,
            input_fn=lambda _: confirmation(splan),
        )
        == 0
    )
    assert client.data["instances"][REVIEW][-1]["status"] == "Completed"
    # Re-applying stale stop plan now fails because instance is no longer InProgress
    with pytest.raises(ReviewError, match="Instance changed"):
        apply_plan(client, splan, confirmation(splan))

    # GraphClient PUT/PATCH 204 and non-replay on 503/Timeout
    session = Mock()
    session.request.return_value = response(204)
    gc = GraphClient("tok", session=session, sleep=Mock())
    assert gc.request("PUT", f"{DEFINITIONS}/{REVIEW}", {"displayName": "X"}) is None
    assert gc.request("PATCH", f"{DEFINITIONS}/{REVIEW}", {"displayName": "X"}) is None
    assert gc.request("POST", f"{DEFINITIONS}/{REVIEW}/instances/{inst_id}/sendReminder") is None
    session.request.side_effect = [response(503)]
    with pytest.raises(ReviewError, match="Outcome unknown"):
        gc.request("PUT", f"{DEFINITIONS}/{REVIEW}", {"displayName": "X"})
    session.request.side_effect = [req.Timeout("boom")]
    with pytest.raises(ReviewError, match="Outcome unknown"):
        gc.request("PUT", f"{DEFINITIONS}/{REVIEW}", {"displayName": "X"})


def test_policy_toml_json_elevation_suppression_and_expiry(capsys, tmp_path):
    from policy import apply_policy, load_policy

    # Example policy.toml works out of the box against demo
    assert main(["--demo", "audit", "--assignments", "--deep", "--policy", "examples/policy.toml"]) == 0
    out = capsys.readouterr().out
    assert "[Critical role]" in out
    assert "suppressed by active policy exception" in out

    # JSON policy with critical role (elevates medium/low -> high), active exception, and expired exception
    pol_file = tmp_path / "policy.json"
    pol_file.write_text(
        json.dumps(
            {
                "critical_roles": ["Demo Helpdesk Administrator", "22222222-2222-4222-8222-222222222222"],
                "exceptions": [
                    {
                        "code": "unreviewed-role",
                        "subject": "*",
                        "reason": "Tracked in Q4 rollout",
                        "expires": "2026-12-31",
                    },
                    {
                        "code": "default-decision",
                        "subject": "33333333-3333-4333-8333-333333333335",
                        "reason": "Temporary exception",
                        "expires": "2026-01-01",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    assert main(["--demo", "audit", "--policy", str(pol_file), "--json"]) == 0
    findings = json.loads(capsys.readouterr().out)
    codes = {f["code"] for f in findings}
    # Active wildcard exception suppressed unreviewed-role
    assert "unreviewed-role" not in codes
    # Expired exception did NOT suppress default-decision and emitted expired-exception
    assert "default-decision" in codes
    assert "expired-exception" in codes
    # Critical role 2222... elevated review 3333...33's single-reviewer (low -> high)
    sr = next(f for f in findings if f["code"] == "single-reviewer")
    assert sr["severity"] == "high" and sr["critical"] is True and "[Critical role]" in sr["detail"]

    # Policy works with overview, report, snapshot, and diff
    assert main(["--demo", "overview", "--policy", str(pol_file)]) == 0
    capsys.readouterr()
    snap = tmp_path / "snap.json"
    assert main(["--demo", "snapshot", "--policy", str(pol_file), "--out", str(snap)]) == 0
    capsys.readouterr()
    assert "expired-exception" in snap.read_text(encoding="utf-8")
    rep = tmp_path / "rep.html"
    assert main(["--demo", "report", "--policy", str(pol_file), "--out", str(rep)]) == 0
    capsys.readouterr()
    assert "[Critical role]" in rep.read_text(encoding="utf-8")

    # apply_policy with None is a no-op
    assert apply_policy([{"code": "x"}], {}, None, "2026-10-17") == ([{"code": "x"}], [])

    # Validation errors on bad policy files
    for idx, content in enumerate(
        [
            "not valid = [toml",
            'unknown_key = ["x"]',
            'critical_roles = [""]',
            "exceptions = 'not-a-list'",
            "exceptions = ['not-a-dict']",
            '[[exceptions]]\ncode = "unknown-code"\nsubject = "*"\nreason = "r"\nexpires = "2027-01-01"',
            '[[exceptions]]\ncode = "single-reviewer"\nsubject = ""\nreason = "r"\nexpires = "2027-01-01"',
            '[[exceptions]]\ncode = "single-reviewer"\nsubject = "*"\nreason = ""\nexpires = "2027-01-01"',
            '[[exceptions]]\ncode = "single-reviewer"\nsubject = "*"\nreason = "r"\nexpires = "2027-99-99"',
            '[[exceptions]]\ncode = "single-reviewer"\nsubject = "*"\nreason = "r"\nexpires = "2027-01-01"\nextra = 1',
        ]
    ):
        bad = tmp_path / f"bad_{idx}.toml"
        bad.write_text(content, encoding="utf-8")
        with pytest.raises(ReviewError):
            load_policy(bad)
    # TOML native date value is accepted
    native_date = tmp_path / "native.toml"
    native_date.write_text(
        '[[exceptions]]\ncode = "single-reviewer"\nsubject = "*"\nreason = "ok"\nexpires = 2027-05-01\n',
        encoding="utf-8",
    )
    assert load_policy(native_date)["exceptions"][0]["expires"] == "2027-05-01"

    bad_json_root = tmp_path / "arr.json"
    bad_json_root.write_text("[]", encoding="utf-8")
    with pytest.raises(ReviewError, match="top level"):
        load_policy(bad_json_root)
    big = tmp_path / "big.toml"
    big.write_bytes(b" " * 1_100_000)
    with pytest.raises(ReviewError, match="too large"):
        load_policy(big)
    with pytest.raises(ReviewError, match="Could not read"):
        load_policy(tmp_path / "missing.toml")


def test_sarif_export_stdout_file_and_fail_on(capsys, tmp_path):
    assert (
        main(
            [
                "--demo",
                "audit",
                "--assignments",
                "--deep",
                "--policy",
                "examples/policy.toml",
                "--sarif",
                "--fail-on",
                "high",
            ]
        )
        == 2
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["version"] == "2.1.0"
    assert doc["$schema"].endswith("sarif-2.1.0.json")
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "EntraIDAccessReviewTool"
    assert len(run["tool"]["driver"]["rules"]) >= 13
    assert run["properties"]["tenant"] == "DEMO — fictional tenant"
    assert any(r["level"] == "error" for r in run["results"])
    assert any(r["properties"].get("critical") for r in run["results"])
    assert all("primaryLocationLineHash" in r["partialFingerprints"] for r in run["results"])

    # Writing SARIF to --out file with no-clobber protection
    out_file = tmp_path / "audit.sarif"
    assert main(["--demo", "audit", "--sarif", "--out", str(out_file)]) == 0
    assert "Wrote" in capsys.readouterr().err
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["version"] == "2.1.0"
    assert main(["--demo", "audit", "--sarif", "--out", str(out_file)]) == 1
    assert "already exists" in capsys.readouterr().err


def test_resolve_principals_and_cli_resolve_names(capsys):
    from entra_access_review import DIRECTORY_GET_BY_IDS

    # GraphClient.resolve_principals: empty/invalid -> no HTTP call; valid -> batched getByIds
    session = Mock()
    client = GraphClient("tok", session=session, sleep=Mock())
    assert client.resolve_principals(["not-a-uuid", None]) == {}
    session.request.assert_not_called()

    session.request.return_value = response(
        body={
            "value": [
                {
                    "@odata.type": "#microsoft.graph.user",
                    "id": REVIEWER.upper(),
                    "displayName": "Grace",
                    "userPrincipalName": "grace@example.com",
                },
                {
                    "@odata.type": "#microsoft.graph.group",
                    "id": ROLE,
                    "displayName": "Security Team",
                },
                {"displayName": "Missing ID"},
            ]
        }
    )
    resolved = client.resolve_principals([REVIEWER, REVIEWER, ROLE, "bad"])
    assert session.request.call_count == 1
    assert session.request.call_args.args[0] == "POST"
    assert session.request.call_args.args[1].endswith(DIRECTORY_GET_BY_IDS)
    assert resolved[REVIEWER] == {
        "displayName": "Grace",
        "userPrincipalName": "grace@example.com",
        "type": "User",
    }
    assert resolved[ROLE] == {"displayName": "Security Team", "userPrincipalName": "", "type": "Group"}

    session.request.return_value = response(body={"value": "bad"})
    with pytest.raises(ReviewError, match="directoryObjects"):
        client.resolve_principals([REVIEWER])

    # CLI --resolve-names on assignments, role, and reviewers
    assert main(["--demo", "assignments", "--role", ROLE, "--eligible", "--resolve-names"]) == 0
    out = capsys.readouterr().out
    assert "Demo Operator Edsger" in out and "Demo Operator Barbara" in out and "User" in out

    assert main(["--demo", "assignments", "--role", ROLE, "--resolve-names", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert any("edsger@demo.example" in r["principalName"] for r in rows)

    assert main(["--demo", "role", ROLE, "--eligible", "--resolve-names"]) == 0
    out = capsys.readouterr().out
    assert "Demo Operator Edsger" in out and "Demo Operator Barbara" in out

    assert main(["--demo", "role", ROLE, "--resolve-names", "--json"]) == 0
    dossier = json.loads(capsys.readouterr().out)
    assert "resolvedPrincipals" in dossier

    assert main(["--demo", "reviewers", "--resolve-names"]) == 0
    out = capsys.readouterr().out
    assert "Demo Reviewer Grace" in out and "Demo Reviewer Alan" in out


def test_pyproject_metadata_matches_version():
    import tomllib
    from pathlib import Path

    from entra_access_review import __version__

    meta = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["version"] == __version__
    assert meta["project"]["scripts"]["entra-review"] == "app:cli"


def test_audit_fixes_instances_duration_and_stop_warning(capsys):
    from entra_access_review import remind_plan, stop_plan, update_plan
    from report import latest_instance

    # latest_instance and _open_instance prefer active/completed over future pre-created NotStarted
    instances = [
        "corrupt-entry",
        {
            "id": "aaaaaaaa-aaaa-4aaa-8aaa-000000000001",
            "status": "InProgress",
            "startDateTime": "2026-10-01T00:00:00Z",
            "endDateTime": "2026-10-15T00:00:00Z",
        },
        {
            "id": "aaaaaaaa-aaaa-4aaa-8aaa-000000000099",
            "status": "NotStarted",
            "startDateTime": "2027-01-01T00:00:00Z",
            "endDateTime": "2027-01-15T00:00:00Z",
        },
    ]
    assert latest_instance(instances)["id"] == "aaaaaaaa-aaaa-4aaa-8aaa-000000000001"
    assert latest_instance(["not-a-dict", instances[2]])["id"] == "aaaaaaaa-aaaa-4aaa-8aaa-000000000099"

    client = DemoClient()
    client.data["instances"][REVIEW].append(instances[2])
    rplan = remind_plan(client, "demo", REVIEW)
    assert rplan["target"]["instanceId"] == "aaaaaaaa-aaaa-4aaa-8aaa-000000000002"

    # Non-list reviewers in remote JSON does not crash remind_plan
    client.data["reviews"][0]["reviewers"] = 42
    assert remind_plan(client, "demo", REVIEW)["target"]["reviewers"] == 0

    # stop preview warns loudly when autoApplyDecisionsEnabled is ON
    client.data["reviews"][0]["settings"]["autoApplyDecisionsEnabled"] = True
    assert main(["--demo", "stop", REVIEW], client=client) == 0
    out = capsys.readouterr().out
    assert "autoApplyDecisionsEnabled is ON" in out
    assert stop_plan(client, "demo", REVIEW)["target"]["autoApply"] is True

    client.data["reviews"][0]["settings"]["autoApplyDecisionsEnabled"] = False
    assert main(["--demo", "stop", REVIEW], client=client) == 0
    assert "Auto-apply is OFF" in capsys.readouterr().out

    # Recurrence-aware max duration checks in update_plan (weekly=6, monthly=27, yearly=180)
    for pattern, too_long, limit_str in (
        ({"type": "weekly", "interval": 1}, 7, "6"),
        ({"type": "absoluteMonthly", "interval": 1}, 28, "27"),
        ({"type": "absoluteMonthly", "interval": 12}, 181, "180"),
    ):
        client.data["reviews"][0]["settings"]["recurrence"] = {"pattern": pattern}
        with pytest.raises(ReviewError, match=f"1 and {limit_str}"):
            update_plan(client, "demo", REVIEW, duration=too_long)


def test_audit_fixes_eligible_only_snapshot_and_reports():
    from audit import audit
    from report import deepen, html_report, markdown_report, snapshot

    # Eligible-only (no --assignments) with 0 eligible must NOT downgrade to unreviewed-empty-role
    data = {
        "roles": [{"id": ROLE, "displayName": "Scoped Role", "isBuiltIn": True}],
        "reviews": [],
        "coverage": [
            {
                "role": {"id": ROLE, "displayName": "Scoped Role", "isBuiltIn": True},
                "reviews": [],
                "covered": False,
                "eligibleAssignments": 0,
                "eligiblePrincipals": [],
            }
        ],
    }
    findings = audit(data, "2026-10-17")
    assert len(findings) == 1
    assert findings[0]["code"] == "unreviewed-role"
    assert findings[0]["severity"] == "medium"
    assert "No PIM eligible assignments found" in findings[0]["detail"]

    # Report rendering with eligible-only and with None timestamps / None assignments (403)
    html_el = html_report(data, tenant="t", generated="2026-10-17", findings=findings, today="2026-10-17")
    md_el = markdown_report(data, tenant="t", generated="2026-10-17", findings=findings)
    assert "Assignment counts include PIM eligible assignments only" in html_el
    assert "| Eligible assignments |" in md_el and "| Direct assignments |" not in md_el

    data_none = {
        "roles": [{"id": ROLE, "displayName": "R", "isBuiltIn": True}],
        "reviews": [
            {
                "id": REVIEW,
                "displayName": "Rev",
                "status": "InProgress",
                "scope": {
                    "query": f"/roleManagement/directory/roleAssignments?$filter=roleDefinitionId eq '{ROLE}'"
                },
                "latestInstance": {"id": "aaaaaaaa-aaaa-4aaa-8aaa-000000000001", "status": "InProgress"},
                "decisionCounts": {"Approve": 1},
            }
        ],
        "coverage": [
            {
                "role": {"id": ROLE, "displayName": "R", "isBuiltIn": True},
                "reviews": [],
                "covered": False,
                "assignments": None,
                "eligibleAssignments": None,
            }
        ],
    }
    html_none = html_report(data_none, tenant="t", generated="2026-10-17", findings=[], today="2026-10-17")
    assert "None to None" not in html_none
    assert "Direct assignments" not in html_none and "Eligible</th>" not in html_none

    # snapshot() stops per-role fallback after bulk + first per-role 403 instead of spamming every role
    roles = [{"id": f"11111111-1111-4111-8111-00000000000{i}", "displayName": f"R{i}"} for i in range(5)]
    session = Mock()

    def _route(method, url, **kwargs):
        if "/roleDefinitions" in url:
            return response(200, {"value": roles})
        if "/accessReviews/definitions" in url:
            return response(200, {"value": []})
        return response(403, {})

    session.request.side_effect = _route
    gc_403 = GraphClient("tok", session=session, sleep=Mock())
    snap = snapshot(gc_403, assignments=True, eligible=True)
    # 1 roles + 1 reviews + 2 assignments (bulk+1st) + 2 eligible (bulk+1st) = 6 HTTP calls (not 14)
    assert session.request.call_count == 6
    assert all(row["assignments"] is None and row["eligibleAssignments"] is None for row in snap["coverage"])

    # deepen() counts AppliedWithUnknownFailure, ApplyNotSupported, and New as deniedNotApplied
    fake_deep = Mock()
    fake_deep.details.return_value = {
        "instances": [
            {
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-000000000001",
                "status": "Applied",
                "endDateTime": "2026-10-10T00:00:00Z",
            }
        ]
    }
    fake_deep.decisions.return_value = [
        {"decision": "Deny", "applyResult": "AppliedSuccessfully"},
        {"decision": "Deny", "applyResult": "AppliedSuccessfullyButObjectNotFound"},
        {"decision": "Deny", "applyResult": "AppliedWithUnknownFailure"},
        {"decision": "Deny", "applyResult": "ApplyNotSupported"},
        {"decision": "Deny", "applyResult": "New"},
        {"decision": "Deny", "applyResult": "Failed"},
    ]
    revs = [{"id": REVIEW, "displayName": "Rev", "settings": {"autoApplyDecisionsEnabled": True}}]
    deepen(fake_deep, revs)
    assert revs[0]["deniedNotApplied"] == 4


def test_audit_fixes_case_policy_sarif_and_role_policy(capsys, tmp_path):
    from audit import audit, compare, reviewer_load
    from policy import apply_policy, load_policy
    from report import sarif_report

    # Case-insensitive principalId conflict detection across audit, reviewer_load, and role
    review = {
        "id": REVIEW.upper(),
        "displayName": "Mixed Case Review",
        "status": "InProgress",
        "scope": {"query": f"/roleManagement/directory/roleAssignments?$filter=roleDefinitionId eq '{ROLE}'"},
        "reviewers": [{"query": f"/users/{REVIEWER.lower()}"}],
        "settings": {"instanceDurationInDays": 14, "mailNotificationsEnabled": True},
    }
    data = {
        "roles": [{"id": ROLE, "displayName": "Role A", "isBuiltIn": True}],
        "reviews": [review],
        "coverage": [
            {
                "role": {"id": ROLE, "displayName": "Role A", "isBuiltIn": True},
                "reviews": [review],
                "covered": True,
                "assignments": 1,
                "principals": [REVIEWER.upper()],
            }
        ],
    }
    assert any(f["code"] == "reviewer-holds-role" for f in audit(data, "2026-10-17"))
    assert reviewer_load(data)[0]["conflicts"] == 1

    # role --policy elevates findings and suppresses active exceptions
    pol = tmp_path / "role-policy.toml"
    pol.write_text(
        'critical_roles = ["Demo Global Administrator"]\n'
        "[[exceptions]]\n"
        'code = "single-reviewer"\n'
        'subject = "*"\n'
        'reason = "Approved"\n'
        'expires = "2027-01-01"\n',
        encoding="utf-8",
    )
    assert main(["--demo", "role", "22222222-2222-4222-8222-222222222222", "--policy", str(pol)]) == 0
    out = capsys.readouterr().out
    assert "suppressed by active policy exception" in out

    # Policy rejects TOML datetime, non-UTF-8 bytes, and tolerates malformed data without crashing
    bad_dt = tmp_path / "dt.toml"
    bad_dt.write_text(
        '[[exceptions]]\ncode = "single-reviewer"\nsubject = "*"\nreason = "r"\nexpires = 2027-01-01T00:00:00Z\n',
        encoding="utf-8",
    )
    with pytest.raises(ReviewError, match="YYYY-MM-DD"):
        load_policy(bad_dt)
    bad_utf8 = tmp_path / "bin.toml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(ReviewError, match="UTF-8"):
        load_policy(bad_utf8)
    weird_findings, weird_sup = apply_policy(
        [],
        {"coverage": ["bad", {"role": "bad", "reviews": "bad"}]},
        {
            "critical_roles": ["Role A"],
            "exceptions": [
                {"code": "a", "subject": ROLE, "reason": "r1", "expires": "2026-01-01"},
                {"code": "b", "subject": ROLE, "reason": "r2", "expires": "2026-01-01"},
            ],
        },
        "2026-10-17",
    )
    assert len(weird_findings) == 2 and weird_sup == []

    # Multiple expired-exception findings on same subjectId stay distinct in compare() and sarif_report()
    diff = compare(
        {"roles": [], "reviews": [], "coverage": []},
        {"roles": [], "reviews": [], "coverage": []},
        [weird_findings[0]],
        weird_findings,
    )
    assert len(diff["findingsNew"]) == 1
    sarif = sarif_report(weird_findings, version="1.4.0", artifact_uri="examples/policy.toml")
    results = sarif["runs"][0]["results"]
    assert len({r["partialFingerprints"]["primaryLocationLineHash"] for r in results}) == 2
    assert results[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "examples/policy.toml"
    assert results[0]["locations"][0]["physicalLocation"]["region"]["startLine"] == 1
    # Absolute, traversal, and Windows drive paths fall back to safe relative URI
    for unsafe in ("/etc/policy.toml", "../secret.toml", r"C:\Users\me\policy.toml"):
        fallback = sarif_report(weird_findings, version="1.4.0", artifact_uri=unsafe)
        assert (
            fallback["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            == "entra-access-review"
        )

    # audit --sarif respects --sort, --desc, and --limit
    assert main(["--demo", "audit", "--sarif", "--sort", "subject", "--desc", "--limit", "2"]) == 0
    sarif_limited = json.loads(capsys.readouterr().out)
    assert len(sarif_limited["runs"][0]["results"]) == 2


def test_audit_fixes_auth_url_and_idempotency(monkeypatch, tmp_path, capsys):
    import requests as req

    from entra_access_review import get_token

    monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
    monkeypatch.setenv("AZURE_CLIENT_ID", REVIEWER)
    monkeypatch.delenv("AZURE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN", raising=False)
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN_FILE", raising=False)
    monkeypatch.delenv("AZURE_CLIENT_CERTIFICATE_PATH", raising=False)

    # OIDC sovereign audience + custom audience override + URL validation
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://oidc.example/tok")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "req-tok")
    get_mock = Mock(return_value=response(body={"value": "oidc-jwt"}))
    post_mock = Mock(return_value=response(body={"access_token": "tok"}))
    monkeypatch.setattr(req, "get", get_mock)
    monkeypatch.setattr(req, "post", post_mock)
    assert get_token(cloud="usgov", auth="oidc") == "tok"
    assert "audience=api://AzureADTokenExchangeUSGov" in get_mock.call_args.args[0]
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN_AUDIENCE", "api://CustomAudience")
    assert get_token(cloud="china", auth="oidc") == "tok"
    assert "audience=api://CustomAudience" in get_mock.call_args.args[0]
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN_AUDIENCE")

    for bad_url in (
        "https://oidc.example/tok#frag",
        "https://oidc.example/tok\nX: 1",
        "https://oidc.example/t ok",
    ):
        monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", bad_url)
        with pytest.raises(ReviewError, match="HTTPS URL"):
            get_token(auth="oidc")

    # auto mode requires both URL and TOKEN; falls back cleanly to secret when token missing
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://oidc.example/tok")
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "s3cr3t")
    assert get_token(auth="auto") == "tok"
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    monkeypatch.delenv("AZURE_CLIENT_SECRET")

    # Non-UTF-8 AZURE_FEDERATED_TOKEN_FILE raises ReviewError
    bad_tok = tmp_path / "tok.bin"
    bad_tok.write_bytes(b"\xff\xfe")
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN_FILE", str(bad_tok))
    with pytest.raises(ReviewError, match="UTF-8"):
        get_token(auth="oidc")
    monkeypatch.delenv("AZURE_FEDERATED_TOKEN_FILE")

    # AZURE_SCOPES takes precedence over CLI-computed scopes; 503 during polling is retried; interval capped at 60s
    monkeypatch.setenv("AZURE_SCOPES", "https://graph.microsoft.com/.default")
    post_mock.reset_mock()
    sleep = Mock()
    clock = iter([0.0, 1.0, 2.0, 3.0]).__next__
    post_mock.side_effect = [
        response(
            body={
                "device_code": "d",
                "user_code": "U",
                "verification_uri": "https://m/d",
                "interval": 999,
                "expires_in": 120,
            }
        ),
        response(503, {}),
        response(200, {"access_token": "dc-ok"}),
    ]
    assert (
        get_token(
            auth="device-code",
            scopes="https://graph.microsoft.com/RoleManagement.Read.Directory",
            sleep=sleep,
            monotonic=clock,
            notify=lambda _: None,
        )
        == "dc-ok"
    )
    assert post_mock.call_args_list[0].kwargs["data"]["scope"] == "https://graph.microsoft.com/.default"
    assert all(call.args[0] <= 60 for call in sleep.call_args_list)
    monkeypatch.delenv("AZURE_SCOPES")

    # GraphClient._url rejects control/whitespace chars; resolve_principals retries 503 (idempotent=True)
    session = Mock()
    gc = GraphClient("tok", session=session, sleep=Mock())
    for bad_path in ("/roles\tbad", "/roles\r\nHost: evil"):
        with pytest.raises(ReviewError, match="unsafe Graph URL"):
            gc.request("GET", bad_path)

    session.request.side_effect = [
        response(503),
        response(
            200,
            {
                "value": [
                    {
                        "@odata.type": "#microsoft.graph.user",
                        "id": REVIEWER,
                        "displayName": 123,
                        "userPrincipalName": ["bad"],
                    }
                ]
            },
        ),
    ]
    res = gc.resolve_principals([REVIEWER])
    assert session.request.call_count == 2
    assert res[REVIEWER] == {"displayName": "-", "userPrincipalName": "", "type": "User"}

    # show_reviewers --deep --resolve-names keeps --deep display name when resolve returns empty name
    demo = DemoClient()
    demo.resolve_principals = Mock(
        return_value={REVIEWER: {"displayName": "", "userPrincipalName": "", "type": "User"}}
    )
    assert main(["--demo", "reviewers", "--deep", "--resolve-names"], client=demo) == 0
    assert "Demo Reviewer Grace" in capsys.readouterr().out


def test_audit_fixes_precheck_sanitization_and_snapshots(monkeypatch, capsys, tmp_path):
    from app import load_baseline
    from audit import trend, worst

    # precheck rejects bad combinations and local options before env vars or network
    snap_a = tmp_path / "a.json"
    snap_b = tmp_path / "b.json"
    for bad_argv, expected in (
        (["audit", "--checks", "--sarif"], "--sarif"),
        (["audit", "--only", "no-such-check"], "Unknown check"),
        (["diff", str(snap_a), "--with", str(snap_b), "--policy", "examples/policy.toml"], "--with"),
        (["diff", str(snap_a), "--with", str(snap_b), "--assignments"], "--with"),
        (["create", "--role", ROLE, "--reviewer", REVIEWER, "--start", "2020-01-01"], "past"),
        (
            ["create", "--role", ROLE, "--reviewer", REVIEWER, "--frequency", "once", "--end", "2027-01-01"],
            "One-time",
        ),
        (
            ["create", "--role", ROLE, "--reviewer", REVIEWER, "--frequency", "weekly", "--duration", "10"],
            "1–6",
        ),
        (["create", "--role", ROLE, "--reviewer", REVIEWER, "--name", "bad\x1bname"], "printable"),
        (["update", REVIEW, "--duration", "999"], "1 and 180"),
        (["update", REVIEW, "--name", "bad\nname"], "printable"),
    ):
        assert main(bad_argv) == 1
        assert expected in capsys.readouterr().err

    # Terminal escape characters in ReviewError are sanitized on stderr while preserving readable UTF-8
    monkeypatch.setenv("AZURE_CLOUD", "bad\x1b[31m\ncloud")
    assert main(["--demo", "roles"]) == 1
    err = capsys.readouterr().err
    assert "\x1b[" not in err and "\\u001b" in err
    monkeypatch.delenv("AZURE_CLOUD")

    # details displays fallbackReviewers when present
    demo = DemoClient()
    demo.data["reviews"][0]["fallbackReviewers"] = [
        {"query": f"/users/{REVIEWER}", "queryType": "MicrosoftGraph"}
    ]
    assert main(["--demo", "details", REVIEW], client=demo) == 0
    assert "Fallback" in capsys.readouterr().out

    # load_baseline rejects non-UTF-8 and unhashable finding fields; worst/trend handle weird shapes
    bin_snap = tmp_path / "bin.json"
    bin_snap.write_bytes(b"\xff\xfe")
    with pytest.raises(ReviewError, match="snapshot"):
        load_baseline(bin_snap)
    bad_snap = tmp_path / "bad_finding.json"
    bad_snap.write_text(
        json.dumps(
            {
                "format": "entra-access-review-snapshot/1",
                "tenant": "t",
                "taken": "2026-10-17",
                "data": {"roles": [], "reviews": [], "coverage": []},
                "findings": [{"code": ["unhashable"], "severity": "high"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ReviewError, match="snapshot"):
        load_baseline(bad_snap)

    assert worst([{"severity": ["bad"]}, {"severity": "low"}], "medium") is False
    assert (
        trend(
            [
                {
                    "taken": None,
                    "data": {"roles": [], "reviews": [], "coverage": []},
                    "findings": [{"severity": 1}],
                }
            ]
        )[0]["high"]
        == 0
    )
