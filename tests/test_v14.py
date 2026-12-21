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
    assert claims["exp"] - claims["nbf"] == 300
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

    # Live CLI path invokes get_token with cloud & auth & device-code scopes
    fake_tok = Mock(return_value="live-tok")
    monkeypatch.setattr("app.get_token", fake_tok)
    fake_client = DemoClient()
    monkeypatch.setattr("app.GraphClient", Mock(return_value=fake_client))
    assert main(["--cloud", "usgov", "--auth", "device-code", "roles"]) == 0
    out = capsys.readouterr().out
    assert "LIVE (USGOV)" in out
    assert fake_tok.call_args.kwargs["cloud"] == "usgov"
    assert fake_tok.call_args.kwargs["auth"] == "device-code"
    assert "https://graph.microsoft.us/AccessReview.Read.All" in fake_tok.call_args.kwargs["scopes"]
