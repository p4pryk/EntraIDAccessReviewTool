"""Small Microsoft Graph client and explicit, conservative review plans."""

import base64
import copy
import hashlib
import json
import os
import re
import site
import sys
import sysconfig
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import requests

__version__ = "1.4.0"
CLOUDS = {
    "global": ("https://login.microsoftonline.com", "https://graph.microsoft.com"),
    "usgov": ("https://login.microsoftonline.us", "https://graph.microsoft.us"),
    "china": ("https://login.chinacloudapi.cn", "https://microsoftgraph.chinacloudapi.cn"),
}
OIDC_AUDIENCES = {
    "global": "api://AzureADTokenExchange",
    "usgov": "api://AzureADTokenExchangeUSGov",
    "china": "api://AzureADTokenExchangeChina",
}
AUTH_MODES = ("auto", "secret", "oidc", "certificate", "device-code")
GRAPH = CLOUDS["global"][1] + "/v1.0"
DEFINITIONS = "/identityGovernance/accessReviews/definitions"
ROLES = "/roleManagement/directory/roleDefinitions"
ASSIGNMENTS = "/roleManagement/directory/roleAssignments"
ELIGIBLE = "/roleManagement/directory/roleEligibilityScheduleInstances"
DIRECTORY_GET_BY_IDS = "/directoryObjects/getByIds"
TIMEOUT = (5, 30)
JWT_BEARER = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


class ReviewError(Exception):
    """Safe to display: never contains remote bodies, credentials or URLs."""


_UNSAFE_TERMINAL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def sanitize_text(value):
    """Escape control and bidi-override characters so untrusted text cannot inject terminal escapes."""
    return _UNSAFE_TERMINAL_CHARS.sub(lambda m: f"\\u{ord(m.group(0)):04x}", str(value))


def read_limited_bytes(path, limit, label):
    """Read a regular local file up to limit bytes; reject pipes, devices, directories and oversized files."""
    target = Path(path)
    try:
        if not target.is_file():
            raise ReviewError(f"Could not read {label}.")
        with target.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise ReviewError(f"Could not read {label}.") from None
    if len(data) > limit:
        raise ReviewError(f"{label} is too large.")
    return data


def read_limited_text(path, limit, label):
    """Read a regular UTF-8 local file up to limit bytes."""
    data = read_limited_bytes(path, limit, label)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReviewError(f"{label} must be a UTF-8 text file.") from None


def cloud_endpoints(cloud="global"):
    """Return (authority_origin, graph_origin) for a supported Entra cloud."""
    name = (cloud or "global").strip().lower()
    if name not in CLOUDS:
        choices = ", ".join(CLOUDS)
        raise ReviewError(f"Unsupported cloud '{sanitize_text(cloud)}'. Choose one of: {choices}.")
    return CLOUDS[name]


def guid(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ReviewError("Expected a UUID identifier.") from None


def env_guid(name):
    """A UUID from the process environment, with an error that names the variable."""
    try:
        return guid(os.environ.get(name))
    except ReviewError:
        raise ReviewError(f"Set {name} to a UUID in the process environment.") from None


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _parse_token_response(response):
    if response.status_code != 200:
        raise ReviewError("Authentication failed. Check credentials and admin consent.")
    body = response.json()
    if not isinstance(body, dict):
        raise ReviewError("Authentication returned an invalid response.")
    token = body.get("access_token")
    if not isinstance(token, str) or not token.strip() or any(c.isspace() for c in token):
        raise ReviewError("Authentication returned an invalid token.")
    return token


def _fetch_oidc_assertion(cloud="global"):
    """Obtain an OIDC federated token from env, file, or GitHub Actions OIDC endpoint."""
    direct = os.environ.get("AZURE_FEDERATED_TOKEN", "").strip()
    if direct:
        return direct
    token_file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE", "").strip()
    if token_file:
        value = read_limited_text(token_file, 65_536, "AZURE_FEDERATED_TOKEN_FILE").strip()
        if not value:
            raise ReviewError("AZURE_FEDERATED_TOKEN_FILE is empty.")
        return value
    req_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "").strip()
    req_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "").strip()
    if req_url and req_token:
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in req_url):
            raise ReviewError("ACTIONS_ID_TOKEN_REQUEST_URL must be an HTTPS URL.")
        parts = urlsplit(req_url)
        if parts.scheme != "https" or not parts.netloc or parts.fragment:
            raise ReviewError("ACTIONS_ID_TOKEN_REQUEST_URL must be an HTTPS URL.")
        audience = os.environ.get("AZURE_FEDERATED_TOKEN_AUDIENCE", "").strip() or OIDC_AUDIENCES.get(
            cloud, OIDC_AUDIENCES["global"]
        )
        sep = "&" if parts.query else "?"
        url = f"{req_url}{sep}audience={audience}"
        try:
            reply = requests.get(
                url,
                headers={"Authorization": f"Bearer {req_token}"},
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            if reply.status_code != 200:
                raise ReviewError("OIDC token request failed.")
            body = reply.json()
            value = body.get("value") if isinstance(body, dict) else None
            if not isinstance(value, str) or not value.strip():
                raise ReviewError("OIDC token endpoint returned an invalid response.")
            return value.strip()
        except (requests.RequestException, ValueError, RecursionError):
            raise ReviewError("OIDC token endpoint unavailable or response invalid.") from None
    raise ReviewError(
        "Set AZURE_FEDERATED_TOKEN, AZURE_FEDERATED_TOKEN_FILE, or GitHub Actions OIDC variables."
    )


def _cert_thumbprints(pem_text):
    """Return (x5t_sha1_b64url, x5t_s256_b64url) from a PEM certificate block or env thumbprint."""
    match = re.search(
        r"-----BEGIN CERTIFICATE-----\s+(.*?)\s+-----END CERTIFICATE-----",
        pem_text,
        re.DOTALL,
    )
    if match:
        try:
            der = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
        except ValueError:
            raise ReviewError("Certificate block in AZURE_CLIENT_CERTIFICATE_PATH is invalid.") from None
        return _b64url(hashlib.sha1(der).digest()), _b64url(hashlib.sha256(der).digest())  # noqa: S324 - RFC 7515 x5t
    thumb = os.environ.get("AZURE_CLIENT_CERTIFICATE_THUMBPRINT", "").strip().replace(":", "")
    if thumb:
        try:
            raw = bytes.fromhex(thumb)
        except ValueError:
            raise ReviewError("AZURE_CLIENT_CERTIFICATE_THUMBPRINT must be a hex digest.") from None
        if len(raw) == 20:
            return _b64url(raw), None
        if len(raw) == 32:
            return None, _b64url(raw)
        raise ReviewError("AZURE_CLIENT_CERTIFICATE_THUMBPRINT must be a SHA-1 (40 hex) or SHA-256 (64 hex).")
    raise ReviewError(
        "Include a CERTIFICATE block in AZURE_CLIENT_CERTIFICATE_PATH or set AZURE_CLIENT_CERTIFICATE_THUMBPRINT."
    )


def _sign_rs256(pem_bytes, signing_input, password=None):  # pragma: no cover - optional cryptography dep
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        raise ReviewError(
            "Certificate authentication requires the optional 'cryptography' package: pip install cryptography."
        ) from None
    try:
        key = serialization.load_pem_private_key(
            pem_bytes, password=password.encode("utf-8") if password else None
        )
        return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception:
        raise ReviewError("Could not sign client assertion with AZURE_CLIENT_CERTIFICATE_PATH.") from None


def build_client_assertion(token_url, client_id, cert_path, *, now=None, signer=None, password=None):
    """Build an RS256 client assertion JWT for Entra certificate authentication."""
    pem_bytes = read_limited_bytes(cert_path, 262_144, "AZURE_CLIENT_CERTIFICATE_PATH")
    try:
        pem_text = pem_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ReviewError("AZURE_CLIENT_CERTIFICATE_PATH must be a UTF-8 PEM file.") from None
    x5t, x5t_s256 = _cert_thumbprints(pem_text)
    header = {"alg": "RS256", "typ": "JWT"}
    if x5t:
        header["x5t"] = x5t
    if x5t_s256:
        header["x5t#S256"] = x5t_s256
    issued = int(time.time() if now is None else now)
    claims = {
        "aud": token_url,
        "iss": client_id,
        "sub": client_id,
        "jti": str(uuid4()),
        "iat": issued,
        "nbf": issued - 60,
        "exp": issued + 300,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    )
    signature = (signer or _sign_rs256)(pem_bytes, signing_input.encode("ascii"), password)
    return f"{signing_input}.{_b64url(signature)}"


def _device_code_token(
    authority,
    graph_origin,
    tenant,
    client,
    *,
    scopes=None,
    sleep=time.sleep,
    monotonic=time.monotonic,
    notify=None,
):
    """Interactive OAuth 2.0 device authorization grant; prints instructions to stderr."""
    scope = (
        os.environ.get("AZURE_SCOPES", "").strip()
        or scopes
        or f"{graph_origin}/RoleManagement.Read.Directory {graph_origin}/AccessReview.Read.All"
    )
    try:
        start = requests.post(
            f"{authority}/{tenant}/oauth2/v2.0/devicecode",
            data={"client_id": client, "scope": scope},
            timeout=TIMEOUT,
            allow_redirects=False,
        )
        if start.status_code != 200:
            raise ReviewError("Device-code sign-in could not start. Check AZURE_CLIENT_ID and tenant.")
        body = start.json()
        if not isinstance(body, dict):
            raise ValueError
        device_code = body.get("device_code")
        user_code = body.get("user_code")
        verify_url = body.get("verification_uri") or body.get("verification_url")
        if not all(isinstance(v, str) and v.strip() for v in (device_code, user_code, verify_url)):
            raise ValueError
        interval = body.get("interval", 5)
        interval = (
            min(interval, 60)
            if isinstance(interval, int) and not isinstance(interval, bool) and interval > 0
            else 5
        )
        expires_in = body.get("expires_in", 900)
        expires_in = (
            min(expires_in, 900)
            if isinstance(expires_in, int) and not isinstance(expires_in, bool) and expires_in > 0
            else 900
        )
    except (requests.RequestException, ValueError, RecursionError):
        raise ReviewError("Device-code sign-in unavailable or response invalid.") from None
    safe_url = "".join(c for c in verify_url if c.isprintable() and not c.isspace())
    safe_code = "".join(c for c in user_code if c.isprintable() and not c.isspace())
    notice = f"Sign in at {safe_url} and enter code: {safe_code}"
    if notify:
        notify(notice)
    else:
        print(notice, file=sys.stderr, flush=True)
    deadline = monotonic() + expires_in
    token_url = f"{authority}/{tenant}/oauth2/v2.0/token"
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(interval, remaining))
        try:
            reply = requests.post(
                token_url,
                data={"grant_type": DEVICE_GRANT, "client_id": client, "device_code": device_code},
                timeout=TIMEOUT,
                allow_redirects=False,
            )
            if reply.status_code in (502, 503, 504):
                continue
            payload = reply.json()
        except (requests.RequestException, ValueError, RecursionError):
            raise ReviewError("Device-code polling unavailable or response invalid.") from None
        if reply.status_code == 200:
            return _parse_token_response(reply)
        err = payload.get("error") if isinstance(payload, dict) else None
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval = min(interval + 5, 60)
            continue
        if err == "expired_token":
            raise ReviewError("Device-code sign-in expired before completion.")
        if err in ("authorization_declined", "access_denied"):
            raise ReviewError("Device-code sign-in was declined.")
        raise ReviewError("Device-code authentication failed.")
    raise ReviewError("Device-code sign-in timed out.")


def get_token(
    *,
    cloud="global",
    auth="auto",
    scopes=None,
    signer=None,
    sleep=time.sleep,
    monotonic=time.monotonic,
    notify=None,
):
    """Acquire a Graph access token from process environment (secret, OIDC, certificate, or device code)."""
    mode = (auth or "auto").strip().lower()
    if mode not in AUTH_MODES:
        raise ReviewError(
            f"Unsupported auth mode '{sanitize_text(auth)}'. Choose one of: {', '.join(AUTH_MODES)}."
        )
    cloud_name = (cloud or "global").strip().lower()
    authority, graph_origin = cloud_endpoints(cloud_name)
    tenant = env_guid("AZURE_TENANT_ID")
    client = env_guid("AZURE_CLIENT_ID")
    if mode == "auto":
        has_actions_oidc = bool(
            os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "").strip()
            and os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "").strip()
        )
        if os.environ.get("AZURE_CLIENT_SECRET", "").strip():
            mode = "secret"
        elif (
            os.environ.get("AZURE_FEDERATED_TOKEN", "").strip()
            or os.environ.get("AZURE_FEDERATED_TOKEN_FILE", "").strip()
            or has_actions_oidc
        ):
            mode = "oidc"
        elif os.environ.get("AZURE_CLIENT_CERTIFICATE_PATH", "").strip():
            mode = "certificate"
        else:
            raise ReviewError(
                "Set AZURE_CLIENT_SECRET in the process environment "
                "(or configure OIDC/certificate env vars, or use --auth device-code)."
            )
    if mode == "device-code":
        return _device_code_token(
            authority,
            graph_origin,
            tenant,
            client,
            scopes=scopes,
            sleep=sleep,
            monotonic=monotonic,
            notify=notify,
        )
    token_url = f"{authority}/{tenant}/oauth2/v2.0/token"
    form = {
        "client_id": client,
        "scope": f"{graph_origin}/.default",
        "grant_type": "client_credentials",
    }
    if mode == "secret":
        secret = os.environ.get("AZURE_CLIENT_SECRET", "")
        if not secret.strip():
            raise ReviewError("Set AZURE_CLIENT_SECRET in the process environment.")
        form["client_secret"] = secret
    elif mode == "oidc":
        form["client_assertion_type"] = JWT_BEARER
        form["client_assertion"] = _fetch_oidc_assertion(cloud_name)
    elif mode == "certificate":
        cert_path = os.environ.get("AZURE_CLIENT_CERTIFICATE_PATH", "").strip()
        if not cert_path:
            raise ReviewError("Set AZURE_CLIENT_CERTIFICATE_PATH in the process environment.")
        password = os.environ.get("AZURE_CLIENT_CERTIFICATE_PASSWORD") or None
        form["client_assertion_type"] = JWT_BEARER
        form["client_assertion"] = build_client_assertion(
            token_url, client, cert_path, signer=signer, password=password
        )
    try:
        response = requests.post(
            token_url,
            data=form,
            timeout=TIMEOUT,
            allow_redirects=False,
        )
        return _parse_token_response(response)
    except (requests.RequestException, ValueError, RecursionError):
        raise ReviewError("Authentication unavailable or response invalid.") from None


def retry_delay(value, attempt):
    """Honor Retry-After; abort rather than retry earlier than a long server delay."""
    if value is None:
        return min(2**attempt, 30)
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return min(2**attempt, 30)
    if not 0 <= delay <= 30:
        raise ReviewError("Graph requested a long/invalid retry delay. Try again later.")
    return delay


class GraphClient:
    _graph = GRAPH
    _graph_host = urlsplit(CLOUDS["global"][1]).netloc

    def __init__(self, token, *, session=None, sleep=time.sleep, cloud="global"):
        self._token = token
        self._session = session or requests.Session()
        self._sleep = sleep
        self._cloud = (cloud or "global").strip().lower()
        _, graph_origin = cloud_endpoints(self._cloud)
        self._graph = graph_origin + "/v1.0"
        self._graph_host = urlsplit(graph_origin).netloc

    def _url(self, path):
        url = path if path.startswith("https://") else self._graph + path
        if any(ord(c) < 32 or ord(c) == 127 or c in "\t\r\n" for c in url):
            raise ReviewError("Rejected an unsafe Graph URL.")
        try:
            parts = urlsplit(url)
        except ValueError:
            raise ReviewError("Rejected an invalid Graph URL.") from None
        # Pagination is untrusted input. Never forward credentials to another origin,
        # API version, encoded path or fragment; never follow HTTP redirects.
        if (
            parts.scheme != "https"
            or parts.netloc != self._graph_host
            or not parts.path.startswith("/v1.0/")
            or parts.fragment
            or "%" in parts.path
            or "\\" in parts.path
            or any(segment in (".", "..") for segment in parts.path.split("/"))
        ):
            raise ReviewError("Rejected an unsafe Graph URL.")
        return url

    def request(self, method, path, payload=None, *, idempotent=False):
        url = self._url(path)
        can_retry = method == "GET" or idempotent
        is_write = method != "GET" and not idempotent
        for attempt in range(3):
            try:
                response = self._session.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {self._token}"},
                    json=payload,
                    timeout=TIMEOUT,
                    allow_redirects=False,
                )
            except requests.RequestException:
                # Reads are idempotent: a dropped connection or timeout is retried, bounded.
                if can_retry and attempt < 2:
                    self._sleep(retry_delay(None, attempt))
                    continue
                message = "Graph connection failed."
                if is_write:
                    message += " Outcome unknown; inspect reviews before trying again."
                raise ReviewError(message) from None
            # A mutating write is replayed only after an explicit rejection by throttling.
            # Never replay ambiguous writes on timeouts or 5xx responses.
            if response.status_code == 429 or (can_retry and response.status_code in (502, 503, 504)):
                if attempt < 2:
                    self._sleep(retry_delay(response.headers.get("Retry-After"), attempt))
                    continue
            expected = {
                "GET": (200,),
                "POST": (200, 201, 204),
                "PUT": (200, 204),
                "PATCH": (200, 204),
                "DELETE": (204,),
            }[method]
            if response.status_code not in expected:
                hint = {
                    401: "Token expired or invalid.",
                    403: "Check application permissions, consent and licensing.",
                    404: "Resource not found.",
                    429: "Retry limit reached; try later.",
                }.get(response.status_code, "Request rejected.")
                if is_write and response.status_code >= 500:
                    hint = "Outcome unknown; inspect reviews before trying again."
                raise ReviewError(f"Graph HTTP {response.status_code}. {hint}")
            if response.status_code == 204:
                return None
            try:
                result = response.json()
                if not isinstance(result, dict):
                    raise ValueError
                return result
            except (ValueError, RecursionError):
                suffix = " Outcome unknown; inspect reviews before trying again." if is_write else ""
                raise ReviewError("Invalid Graph JSON response." + suffix) from None
        raise ReviewError("Graph retry limit reached.")

    def collection(self, path):
        items, seen = [], set()
        while path:
            url = self._url(path)
            if url in seen or len(seen) >= 100:
                raise ReviewError(
                    "Graph pagination loop or 100-page safety limit reached; results incomplete."
                )
            seen.add(url)
            page = self.request("GET", path)
            values = page.get("value")
            if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
                raise ReviewError("Invalid Graph collection response.")
            items.extend(values)
            path = page.get("@odata.nextLink")
            if path is not None and (not isinstance(path, str) or not path.startswith("https://")):
                raise ReviewError("Invalid Graph pagination link.")
        return items

    def roles(self):
        return self.collection(ROLES)

    def assignments(self, role_id):
        role_id = guid(role_id)
        return self.collection(
            f"{ASSIGNMENTS}?$filter=roleDefinitionId eq '{role_id}'"
            "&$select=id,principalId,roleDefinitionId,directoryScopeId"
        )

    def all_assignments(self):
        """Fetch all direct active directory role assignments in one paginated pass."""
        return self.collection(f"{ASSIGNMENTS}?$select=id,principalId,roleDefinitionId,directoryScopeId")

    def eligible_assignments(self, role_id=None):
        """Fetch PIM eligible directory role assignments (all, or filtered to one role)."""
        select = "$select=id,principalId,roleDefinitionId,directoryScopeId,startDateTime,endDateTime"
        if role_id is None:
            return self.collection(f"{ELIGIBLE}?{select}")
        role_id = guid(role_id)
        return self.collection(f"{ELIGIBLE}?$filter=roleDefinitionId eq '{role_id}'&{select}")

    def reviews(self):
        return self.collection(DEFINITIONS)

    def instances(self, review_id):
        return self.collection(f"{DEFINITIONS}/{guid(review_id)}/instances")

    def details(self, review_id):
        path = f"{DEFINITIONS}/{guid(review_id)}"
        result = self.request("GET", path)
        result["instances"] = self.instances(review_id)
        return result

    def decisions(self, review_id, instance_id):
        return self.collection(f"{DEFINITIONS}/{guid(review_id)}/instances/{guid(instance_id)}/decisions")

    def resolve_principals(self, principal_ids):
        """Opt-in batch name/type lookup via /directoryObjects/getByIds (up to 1000 IDs per request)."""
        valid = []
        seen = set()
        for raw in principal_ids:
            try:
                norm = guid(raw)
            except ReviewError:
                continue
            if norm not in seen:
                seen.add(norm)
                valid.append(norm)
        if not valid:
            return {}
        types_map = {
            "#microsoft.graph.user": "User",
            "#microsoft.graph.group": "Group",
            "#microsoft.graph.servicePrincipal": "ServicePrincipal",
        }
        resolved = {}
        for offset in range(0, len(valid), 1000):
            batch = valid[offset : offset + 1000]
            body = self.request(
                "POST",
                DIRECTORY_GET_BY_IDS,
                {"ids": batch, "types": ["user", "group", "servicePrincipal"]},
                idempotent=True,
            )
            values = body.get("value") if isinstance(body, dict) else None
            if not isinstance(values, list):
                raise ReviewError("Invalid Graph directoryObjects response.")
            for obj in values:
                if not isinstance(obj, dict) or not obj.get("id"):
                    continue
                display = obj.get("displayName")
                upn = obj.get("userPrincipalName")
                resolved[str(obj["id"]).lower()] = {
                    "displayName": display.strip() if isinstance(display, str) and display.strip() else "-",
                    "userPrincipalName": upn.strip() if isinstance(upn, str) and upn.strip() else "",
                    "type": types_map.get(str(obj.get("@odata.type") or ""), "-"),
                }
        return resolved


LONGEST_REVIEW = {"once": 180, "weekly": 6, "monthly": 27, "quarterly": 89, "halfyearly": 180}


def _validate_title(title):
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise ReviewError("Review name must contain 1–120 characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise ReviewError("Review name must not contain control characters.")
    return title.strip()


def _build_reviewers(reviewer_ids=None, reviewer_groups=None):
    raw_users = list(reviewer_ids or [])
    raw_groups = list(reviewer_groups or [])
    if not (raw_users or raw_groups) or len(raw_users) + len(raw_groups) > 10:
        raise ReviewError("Specify 1–10 explicit reviewer user or group UUIDs.")
    users = list(dict.fromkeys(guid(r) for r in raw_users))
    groups = list(dict.fromkeys(guid(g) for g in raw_groups))
    return [{"query": f"/users/{u}", "queryType": "MicrosoftGraph"} for u in users] + [
        {"query": f"/groups/{g}/transitiveMembers/microsoft.graph.user", "queryType": "MicrosoftGraph"}
        for g in groups
    ]


def _build_fallback_reviewers(fallback_ids):
    raw = list(fallback_ids or [])
    if not raw or len(raw) > 10:
        raise ReviewError("Specify 1–10 explicit fallback reviewer user UUIDs.")
    users = list(dict.fromkeys(guid(r) for r in raw))
    return [{"query": f"/users/{u}", "queryType": "MicrosoftGraph"} for u in users]


def build_payload(
    role,
    reviewer_ids,
    frequency,
    start,
    assignment="all",
    *,
    duration=None,
    end=None,
    title=None,
    notify=False,
    reviewer_groups=None,
    fallback_reviewers=None,
):
    role_id = guid(role["id"])
    name = role.get("displayName")
    if not isinstance(name, str) or not 1 <= len(name) <= 120:
        raise ReviewError("Role name must contain 1–120 characters.")
    reviewers_list = _build_reviewers(reviewer_ids, reviewer_groups)
    fallback_list = _build_fallback_reviewers(fallback_reviewers) if fallback_reviewers else None
    custom = _validate_title(title) if title is not None else None
    try:
        start_date = date.fromisoformat(start)
        if start_date.isoformat() != start:
            raise ValueError
    except (ValueError, TypeError):
        raise ReviewError("Start date must use YYYY-MM-DD.") from None
    if frequency not in ("once", "weekly", "monthly", "quarterly", "halfyearly"):
        raise ReviewError("Unsupported review frequency.")
    if assignment not in ("all", "active", "eligible"):
        raise ReviewError("Unsupported assignment scope.")
    query = f"{ROLES}/{role_id}"
    if assignment != "all":
        kind = (
            "roleAssignmentScheduleInstances"
            if assignment == "active"
            else "roleEligibilityScheduleInstances"
        )
        active = "assignmentType eq 'Assigned' and " if assignment == "active" else ""
        query = (
            f"/roleManagement/directory/{kind}?$expand=principal&$filter=("
            f"{active}isof(principal,'microsoft.graph.user') and roleDefinitionId eq '{role_id}')"
        )
    if duration is None:
        duration = 3 if frequency == "weekly" else 7
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 1:
        raise ReviewError("Review duration must be a whole number of days, at least 1.")
    if duration > LONGEST_REVIEW[frequency]:
        raise ReviewError(f"A {frequency} review can stay open for at most {LONGEST_REVIEW[frequency]} days.")
    title = f"Review: {name}" if custom is None else custom
    series_end = None
    if end is not None:
        if frequency == "once":
            raise ReviewError("A one-time review ends after its duration; --end applies to recurring series.")
        try:
            series_end = date.fromisoformat(end)
            if series_end.isoformat() != end:
                raise ValueError
        except (ValueError, TypeError):
            raise ReviewError("End date must use YYYY-MM-DD.") from None
        if series_end <= start_date:
            raise ReviewError("End date must be after the start date.")
    try:
        end = (start_date + timedelta(days=duration)).isoformat()
    except OverflowError:
        raise ReviewError("Start date is too far in the future.") from None
    pattern = None
    if frequency == "weekly":
        pattern = {"type": "weekly", "interval": 1}
    elif frequency != "once":
        pattern = {
            "type": "absoluteMonthly",
            "interval": {"monthly": 1, "quarterly": 3, "halfyearly": 6}[frequency],
            "dayOfMonth": start_date.day,
        }
    payload = {
        "displayName": title,
        "descriptionForAdmins": f"Review {assignment} user assignments to {name}.",
        "descriptionForReviewers": f"Validate continued need for {name} access.",
        "scope": {
            "@odata.type": "#microsoft.graph.accessReviewQueryScope",
            "query": query,
            "queryType": "MicrosoftGraph",
        },
        "reviewers": reviewers_list,
        "settings": {
            "mailNotificationsEnabled": bool(notify),
            "reminderNotificationsEnabled": bool(notify),
            "justificationRequiredOnApproval": True,
            "defaultDecisionEnabled": False,
            "instanceDurationInDays": duration,
            "autoApplyDecisionsEnabled": False,
            "recommendationsEnabled": True,
            "recurrence": {
                **({"pattern": pattern} if pattern else {}),
                "range": {
                    "type": "endDate" if frequency == "once" or series_end else "noEnd",
                    "startDate": start,
                    **({"endDate": end} if frequency == "once" else {}),
                    **({"endDate": series_end.isoformat()} if series_end else {}),
                },
            },
        },
    }
    if fallback_list is not None:
        payload["fallbackReviewers"] = fallback_list
    return payload


def schedule_label(review):
    """Describe a definition's recurrence. Remote data: tolerate missing or odd shapes."""
    settings = review.get("settings")
    recurrence = settings.get("recurrence") if isinstance(settings, dict) else None
    if not isinstance(recurrence, dict):
        return "-"
    pattern = recurrence.get("pattern")
    if not isinstance(pattern, dict):
        return "One-time"
    kind, interval = pattern.get("type"), pattern.get("interval")
    if interval is not None and (isinstance(interval, bool) or not isinstance(interval, int)):
        return "Recurring"
    if kind == "weekly":
        return "Weekly" if interval in (None, 1) else f"Every {interval} weeks"
    if kind in ("absoluteMonthly", "relativeMonthly"):
        named = {1: "Monthly", 3: "Quarterly", 6: "Every six months", 12: "Yearly"}
        return named.get(interval, f"Every {interval} months")
    return str(kind or "Recurring")


def role_kind(role):
    """'Built-in', 'Custom' or None; isBuiltIn is remote data and may be anything."""
    flag = role.get("isBuiltIn")
    return "Built-in" if flag is True else "Custom" if flag is False else None


def reviews_for_role(reviews, role_id):
    """Definitions whose scope query names this role. Group or app reviews never match."""
    role_id = guid(role_id)
    return [review for review in reviews if role_id in scope_text(review)]


def scope_text(review):
    """The whole scope as lower-case text. Role reviews usually carry a query scope, but a
    principalResourceMemberships scope keeps the role in nested resourceScopes instead."""
    scope = review.get("scope")
    if not isinstance(scope, dict):
        return ""
    try:
        return json.dumps(scope, sort_keys=True).lower()
    except (TypeError, ValueError, RecursionError):
        return ""


def coverage(roles, reviews):
    """Pair every role with the review definitions that target it."""
    rows = []
    for role in roles:
        try:
            matches = reviews_for_role(reviews, role.get("id"))
        except ReviewError:
            matches = []
        rows.append({"role": role, "reviews": matches, "covered": bool(matches)})
    return rows


def create_plan(client, tenant, role_id, reviewers, frequency, start, assignment, **options):
    role_id = guid(role_id)
    role = client.request("GET", f"{ROLES}/{role_id}")
    if guid(role.get("id")) != role_id:
        raise ReviewError("Graph returned a different role.")
    payload = build_payload(role, reviewers, frequency, start, assignment, **options)
    return {"tenant": tenant, "method": "POST", "path": DEFINITIONS, "payload": payload}


WRITABLE_REVIEW_FIELDS = (
    "id",
    "displayName",
    "descriptionForAdmins",
    "descriptionForReviewers",
    "scope",
    "instanceEnumerationScope",
    "reviewers",
    "fallbackReviewers",
    "stageSettings",
    "settings",
)


def _max_duration_for_review(review):
    """Return the maximum safe instanceDurationInDays for an existing review's recurrence."""
    settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
    recurrence = settings.get("recurrence") if isinstance(settings.get("recurrence"), dict) else {}
    pattern = recurrence.get("pattern") if isinstance(recurrence.get("pattern"), dict) else None
    if not pattern:
        return LONGEST_REVIEW["once"]
    kind, interval = pattern.get("type"), pattern.get("interval")
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
        return LONGEST_REVIEW["once"]
    if kind == "weekly":
        return min(180, interval * 7 - 1)
    if kind in ("absoluteMonthly", "relativeMonthly"):
        if interval == 1:
            return LONGEST_REVIEW["monthly"]
        if interval == 3:
            return LONGEST_REVIEW["quarterly"]
        return min(180, interval * 28 - 1)
    return LONGEST_REVIEW["once"]


def update_plan(
    client,
    tenant,
    review_id,
    *,
    reviewers=None,
    reviewer_groups=None,
    fallback_reviewers=None,
    title=None,
    duration=None,
    notify=None,
):
    """Build a full-object PUT preview per Microsoft Graph v1.0 Update accessReviewScheduleDefinition."""
    review_id = guid(review_id)
    review = client.request("GET", f"{DEFINITIONS}/{review_id}")
    if guid(review.get("id")) != review_id:
        raise ReviewError("Graph returned a different review.")
    changed = []
    payload = {key: copy.deepcopy(review[key]) for key in WRITABLE_REVIEW_FIELDS if key in review}
    payload["id"] = review_id
    if reviewers or reviewer_groups:
        payload["reviewers"] = _build_reviewers(reviewers, reviewer_groups)
        changed.append("reviewers")
    if fallback_reviewers:
        payload["fallbackReviewers"] = _build_fallback_reviewers(fallback_reviewers)
        changed.append("fallbackReviewers")
    if title is not None:
        payload["displayName"] = _validate_title(title)
        changed.append("displayName")
    if duration is not None or notify is not None:
        base_settings = payload.get("settings")
        settings = copy.deepcopy(base_settings) if isinstance(base_settings, dict) else {}
        if duration is not None:
            limit = _max_duration_for_review(review)
            if isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= limit:
                raise ReviewError(
                    f"Review duration must be a whole number of days between 1 and {limit} for this schedule."
                )
            settings["instanceDurationInDays"] = duration
            changed.append("settings.instanceDurationInDays")
        if notify is not None:
            settings["mailNotificationsEnabled"] = bool(notify)
            settings["reminderNotificationsEnabled"] = bool(notify)
            changed.append("settings.mailNotificationsEnabled")
        payload["settings"] = settings
    if not changed:
        raise ReviewError(
            "Specify at least one change: --reviewer, --reviewer-group, --fallback-reviewer, "
            "--name, --duration, --notify, or --no-notify."
        )
    return {
        "tenant": tenant,
        "method": "PUT",
        "path": f"{DEFINITIONS}/{review_id}",
        "changes": changed,
        "payload": payload,
        "target": review,
    }


def _open_instance(client, review_id, instance_id=None):
    review_id = guid(review_id)
    review = client.details(review_id)
    if guid(review.get("id")) != review_id:
        raise ReviewError("Graph returned a different review.")
    instances = [i for i in (review.get("instances") or []) if isinstance(i, dict)]
    if instance_id is not None:
        wanted = guid(instance_id)
        instance = next((i for i in instances if str(i.get("id", "")).lower() == wanted), None)
    else:
        # Prefer currently open InProgress instances over future pre-created NotStarted instances.
        active = [i for i in instances if str(i.get("status")) == "InProgress"]
        pool = active or instances
        dated = [i for i in pool if isinstance(i.get("startDateTime"), str)]
        instance = max(dated, key=lambda i: i["startDateTime"]) if dated else (pool[-1] if pool else None)
    if instance is None:
        raise ReviewError("This review has no matching instance.")
    if str(instance.get("status")) != "InProgress":
        status = sanitize_text(instance.get("status", "-"))
        raise ReviewError(f"Instance status is '{status}', not InProgress.")
    return review, instance, guid(instance.get("id"))


def remind_plan(client, tenant, review_id, instance_id=None):
    """Build a preview for sending a reminder email to reviewers of an InProgress instance."""
    review, instance, inst_id = _open_instance(client, review_id, instance_id)
    reviewers = review.get("reviewers")
    return {
        "tenant": tenant,
        "method": "POST",
        "action": "sendReminder",
        "path": f"{DEFINITIONS}/{guid(review_id)}/instances/{inst_id}/sendReminder",
        "target": {
            "reviewId": guid(review_id),
            "displayName": review.get("displayName"),
            "instanceId": inst_id,
            "status": instance.get("status"),
            "endDateTime": instance.get("endDateTime"),
            "reviewers": len(reviewers) if isinstance(reviewers, list) else 0,
        },
    }


def stop_plan(client, tenant, review_id, instance_id=None):
    """Build a preview for stopping an InProgress review instance early."""
    review, instance, inst_id = _open_instance(client, review_id, instance_id)
    settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
    return {
        "tenant": tenant,
        "method": "POST",
        "action": "stop",
        "path": f"{DEFINITIONS}/{guid(review_id)}/instances/{inst_id}/stop",
        "target": {
            "reviewId": guid(review_id),
            "displayName": review.get("displayName"),
            "instanceId": inst_id,
            "status": instance.get("status"),
            "endDateTime": instance.get("endDateTime"),
            "autoApply": bool(settings.get("autoApplyDecisionsEnabled")),
        },
    }


def delete_plan(client, tenant, review_id):
    review_id = guid(review_id)
    review = client.request("GET", f"{DEFINITIONS}/{review_id}")
    if guid(review.get("id")) != review_id:
        raise ReviewError("Graph returned a different review.")
    return {"tenant": tenant, "method": "DELETE", "path": f"{DEFINITIONS}/{review_id}", "target": review}


def confirmation(plan):
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:12]
    return f"{plan['method']} {digest}"


def apply_plan(client, plan, phrase):
    """Apply the in-memory preview only, never an imported arbitrary JSON plan."""
    if phrase != confirmation(plan):
        raise ReviewError("Confirmation did not match. No change sent.")
    if plan["method"] in ("DELETE", "PUT", "PATCH"):
        current = client.request("GET", plan["path"])
        if current != plan["target"]:
            raise ReviewError("Review changed since preview. Generate a new plan.")
    elif plan.get("action") in ("sendReminder", "stop"):
        target = plan["target"]
        instances = client.instances(target["reviewId"])
        current = next(
            (
                i
                for i in instances
                if isinstance(i, dict) and str(i.get("id", "")).lower() == target["instanceId"]
            ),
            None,
        )
        if not current or str(current.get("status")) != "InProgress":
            raise ReviewError("Instance changed since preview. Generate a new plan.")
    return client.request(plan["method"], plan["path"], plan.get("payload"))


def safe_json(value):
    # ensure_ascii escapes remote terminal controls, including ANSI and bidi marks.
    return json.dumps(value, indent=2, ensure_ascii=True)


class DemoClient(GraphClient):
    """Deterministic in-memory fixture. No HTTP session or credentials."""

    def __init__(self):
        candidates = [
            Path(__file__).with_name("examples") / "demo.json",
            Path(sysconfig.get_path("data")) / "share" / "entra-access-review" / "demo.json",
            Path(site.USER_BASE) / "share" / "entra-access-review" / "demo.json",
            Path(sys.prefix) / "share" / "entra-access-review" / "demo.json",
        ]
        fixture = next((path for path in candidates if path.is_file()), None)
        if fixture is None:  # pragma: no cover - broken installation
            raise ReviewError("Could not locate offline demo fixture (demo.json).")
        try:
            self.data = json.loads(fixture.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # pragma: no cover - corrupt installation
            raise ReviewError("Could not read offline demo fixture (demo.json).") from None
        self.created = 0

    def request(self, method, path, payload=None, *, idempotent=False):
        if path == DIRECTORY_GET_BY_IDS and method == "POST":
            wanted = {str(i).lower() for i in (payload or {}).get("ids", [])}
            found = [p for p in self.data.get("principals", []) if str(p.get("id", "")).lower() in wanted]
            return {"value": copy.deepcopy(found)}
        if path.startswith(ASSIGNMENTS) and method == "GET":
            items = self.data.get("assignments", [])
            if "roleDefinitionId eq '" in path:
                role_id = path.split("roleDefinitionId eq '")[1].split("'")[0]
                items = [r for r in items if r.get("roleDefinitionId") == role_id]
            return {"value": copy.deepcopy(items)}
        if path.startswith(ELIGIBLE) and method == "GET":
            items = self.data.get("eligibleAssignments", [])
            if "roleDefinitionId eq '" in path:
                role_id = path.split("roleDefinitionId eq '")[1].split("'")[0]
                items = [r for r in items if r.get("roleDefinitionId") == role_id]
            return {"value": copy.deepcopy(items)}
        if path == ROLES and method == "GET":
            return {"value": copy.deepcopy(self.data["roles"])}
        if path.startswith(ROLES + "/") and method == "GET":
            rows = self.data["roles"]
        elif path == DEFINITIONS:
            if method == "POST":
                self.created += 1
                row = {
                    **copy.deepcopy(payload),
                    "id": f"dddddddd-dddd-4ddd-8ddd-{self.created:012d}",
                    "status": "NotStarted",
                }
                self.data["reviews"].append(row)
                return copy.deepcopy(row)
            return {"value": copy.deepcopy(self.data["reviews"])}
        elif path.endswith(("/sendReminder", "/stop")) and method == "POST":
            parts = path.split("/")
            review_id, instance_id, action = parts[-4], parts[-2], parts[-1]
            instances = self.data.get("instances", {}).get(review_id, [])
            inst = next((i for i in instances if i.get("id") == instance_id), None)
            if inst is None:
                raise ReviewError("Graph HTTP 404. Resource not found.")
            if action == "stop":
                inst["status"] = "Completed"
            return None
        elif path.endswith("/decisions") and method == "GET":
            instance_id = path.rsplit("/", 2)[-2]
            return {"value": copy.deepcopy(self.data.get("decisions", {}).get(instance_id, []))}
        elif path.endswith("/instances"):
            review_id = path.rsplit("/", 2)[-2]
            return {"value": copy.deepcopy(self.data.get("instances", {}).get(review_id, []))}
        else:
            rows = self.data["reviews"]
        row = next((r for r in rows if r["id"] == path.rsplit("/", 1)[-1]), None)
        if row is None:
            raise ReviewError("Graph HTTP 404. Resource not found.")
        if method == "PUT":
            updated = copy.deepcopy(payload or {})
            updated["id"] = row["id"]
            if "status" in row and "status" not in updated:
                updated["status"] = row["status"]
            row.clear()
            row.update(updated)
            return None
        if method == "DELETE":
            rows.remove(row)
            return None
        return copy.deepcopy(row)
