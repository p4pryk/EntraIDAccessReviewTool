"""Real HTTP to loopback, never a tenant. Same Graph client and CLI code paths."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock

import requests

from app import main
from entra_access_review import DEFINITIONS, GRAPH, ROLES, GraphClient, confirmation, create_plan, delete_plan
from test_core import ROLE, REVIEWER


# Save the real transport before the autouse network guard is installed.
REAL_REQUEST = requests.sessions.Session.request


class LoopbackTransport:
    def __init__(self, port):
        self.port = port

    def request(self, method, url, **kwargs):
        parts = urlsplit(url)
        assert parts.netloc == "graph.microsoft.com"
        assert kwargs["headers"]["Authorization"] == "Bearer fixture-token"
        path = parts.path + ("?" + parts.query if parts.query else "")
        return REAL_REQUEST(requests.Session(), method, f"http://127.0.0.1:{self.port}{path}", **kwargs)


def test_local_graph_lifecycle_and_cli(monkeypatch, capsys):
    state = {"reviews": [], "calls": [], "throttled": False}
    role = {"id": ROLE, "displayName": "Demo role"}
    review_id = "55555555-5555-4555-8555-555555555555"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data=None, **headers):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if data is not None:
                self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            state["calls"].append(("GET", self.path))
            if self.path == "/v1.0" + ROLES:
                if not state["throttled"]:
                    state["throttled"] = True
                    return self.reply(429, {}, **{"Retry-After": "0"})
                return self.reply(
                    200, {"value": [role], "@odata.nextLink": GRAPH + ROLES + "?$skiptoken=page2"}
                )
            if "skiptoken" in self.path:
                return self.reply(200, {"value": [{"id": REVIEWER, "displayName": "Second role"}]})
            if self.path == "/v1.0" + ROLES + "/" + ROLE:
                return self.reply(200, role)
            if self.path.startswith("/v1.0/roleManagement/directory/roleAssignments?"):
                fields = parse_qs(urlsplit(self.path).query)["$select"][0].split(",")
                if "appScopeId" in fields:
                    return self.reply(400, {"error": {"code": "Request_BadRequest"}})
                return self.reply(
                    200,
                    {
                        "value": [
                            {
                                "id": "assignment",
                                "principalId": REVIEWER,
                                "roleDefinitionId": ROLE,
                                "directoryScopeId": "/",
                            }
                        ]
                    },
                )
            if self.path.endswith("/instances"):
                return self.reply(200, {"value": [{"id": "instance", "status": "InProgress"}]})
            if self.path == "/v1.0" + DEFINITIONS:
                return self.reply(200, {"value": state["reviews"]})
            if self.path.endswith(review_id) and state["reviews"]:
                return self.reply(200, state["reviews"][0])
            return self.reply(404, {})

        def do_POST(self):
            state["calls"].append(("POST", self.path))
            assert self.path == "/v1.0" + DEFINITIONS
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["settings"]["autoApplyDecisionsEnabled"] is False
            assert body["scope"]["query"] == ROLES + "/" + ROLE
            row = dict(body, id=review_id, status="NotStarted")
            state["reviews"].append(row)
            self.reply(201, row)

        def do_DELETE(self):
            state["calls"].append(("DELETE", self.path))
            assert self.path == "/v1.0" + DEFINITIONS + "/" + review_id
            state["reviews"].clear()
            self.reply(204)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        sleep = Mock()
        client = GraphClient("fixture-token", session=LoopbackTransport(server.server_port), sleep=sleep)
        assert len(client.roles()) == 2
        assert main(["--demo", "assignments", "--role", ROLE], client=client) == 0
        assert client.assignments(ROLE)[0]["principalId"] == REVIEWER
        sleep.assert_called_once_with(0)
        monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
        args = ["create", "--role", ROLE, "--reviewer", REVIEWER, "--start", "2099-01-01"]
        assert main(args, client=client) == 0
        assert state["reviews"] == []
        plan = create_plan(client, ROLE, ROLE, [REVIEWER], "once", "2099-01-01", "all")
        assert main(args + ["--apply"], client=client, input_fn=lambda _: confirmation(plan)) == 0
        assert len(client.reviews()) == 1
        assert client.details(review_id)["instances"][0]["status"] == "InProgress"
        delete = delete_plan(client, ROLE, review_id)
        assert (
            main(["delete", review_id, "--apply"], client=client, input_fn=lambda _: confirmation(delete))
            == 0
        )
        assert state["reviews"] == []
        assert [method for method, _ in state["calls"] if method != "GET"] == ["POST", "DELETE"]
        assert "Graph confirmed" in capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_local_graph_v14_endpoints_over_http(monkeypatch, capsys):
    from entra_access_review import (
        DIRECTORY_GET_BY_IDS,
        ELIGIBLE,
        remind_plan,
        stop_plan,
        update_plan,
    )

    review_id = "55555555-5555-4555-8555-555555555555"
    inst_id = "aaaaaaaa-aaaa-4aaa-8aaa-000000000099"
    state = {
        "review": {
            "id": review_id,
            "displayName": "Demo review",
            "status": "InProgress",
            "reviewers": [{"query": f"/users/{REVIEWER}", "queryType": "MicrosoftGraph"}],
            "settings": {"instanceDurationInDays": 7, "mailNotificationsEnabled": False},
        },
        "instance": {
            "id": inst_id,
            "status": "InProgress",
            "startDateTime": "2026-10-01T00:00:00Z",
            "endDateTime": "2026-10-08T00:00:00Z",
        },
        "calls": [],
    }

    class UsGovLoopback:
        def __init__(self, port):
            self.port = port

        def request(self, method, url, **kwargs):
            parts = urlsplit(url)
            assert parts.netloc == "graph.microsoft.us"
            assert kwargs["headers"]["Authorization"] == "Bearer gov-token"
            path = parts.path + ("?" + parts.query if parts.query else "")
            return REAL_REQUEST(requests.Session(), method, f"http://127.0.0.1:{self.port}{path}", **kwargs)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if data is not None:
                self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            state["calls"].append(("GET", self.path))
            if self.path.startswith("/v1.0" + ELIGIBLE):
                return self.reply(
                    200,
                    {
                        "value": [
                            {
                                "id": "elig-1",
                                "principalId": REVIEWER,
                                "roleDefinitionId": ROLE,
                                "directoryScopeId": "/",
                                "endDateTime": "2027-01-01T00:00:00Z",
                            }
                        ]
                    },
                )
            if self.path == f"/v1.0{DEFINITIONS}/{review_id}":
                return self.reply(200, state["review"])
            if self.path == f"/v1.0{DEFINITIONS}/{review_id}/instances":
                return self.reply(200, {"value": [state["instance"]]})
            return self.reply(404, {})

        def do_PATCH(self):
            state["calls"].append(("PATCH", self.path))
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["review"].update(body)
            return self.reply(200, state["review"])

        def do_POST(self):
            state["calls"].append(("POST", self.path))
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            if self.path == "/v1.0" + DIRECTORY_GET_BY_IDS:
                assert body["ids"] == [REVIEWER]
                return self.reply(
                    200,
                    {
                        "value": [
                            {
                                "@odata.type": "#microsoft.graph.user",
                                "id": REVIEWER,
                                "displayName": "Gov Reviewer",
                                "userPrincipalName": "gov@example.us",
                            }
                        ]
                    },
                )
            if self.path == f"/v1.0{DEFINITIONS}/{review_id}/instances/{inst_id}/sendReminder":
                return self.reply(204)
            if self.path == f"/v1.0{DEFINITIONS}/{review_id}/instances/{inst_id}/stop":
                state["instance"]["status"] = "Completed"
                return self.reply(204)
            return self.reply(404, {})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = GraphClient(
            "gov-token", session=UsGovLoopback(server.server_port), sleep=Mock(), cloud="usgov"
        )
        assert len(client.eligible_assignments(ROLE)) == 1
        resolved = client.resolve_principals([REVIEWER])
        assert resolved[REVIEWER]["displayName"] == "Gov Reviewer"

        monkeypatch.setenv("AZURE_TENANT_ID", ROLE)
        uplan = update_plan(client, ROLE, review_id, title="Updated Gov Review")
        assert (
            main(
                ["--cloud", "usgov", "update", review_id, "--name", "Updated Gov Review", "--apply"],
                client=client,
                input_fn=lambda _: confirmation(uplan),
            )
            == 0
        )
        assert state["review"]["displayName"] == "Updated Gov Review"

        rplan = remind_plan(client, ROLE, review_id)
        assert (
            main(
                ["--cloud", "usgov", "remind", review_id, "--apply"],
                client=client,
                input_fn=lambda _: confirmation(rplan),
            )
            == 0
        )

        splan = stop_plan(client, ROLE, review_id)
        assert (
            main(
                ["--cloud", "usgov", "stop", review_id, "--apply"],
                client=client,
                input_fn=lambda _: confirmation(splan),
            )
            == 0
        )
        assert state["instance"]["status"] == "Completed"
        assert "Graph confirmed" in capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
