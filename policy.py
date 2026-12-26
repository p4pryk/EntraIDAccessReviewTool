"""Optional local policy file: critical (Tier-0) roles and time-bounded risk exceptions."""

import json
import tomllib
from datetime import date, datetime

from audit import CHECKS, SEVERITIES, finding
from entra_access_review import ReviewError, read_limited_text, sanitize_text

MAX_POLICY_BYTES = 1_000_000
ALLOWED_KEYS = frozenset({"critical_roles", "exceptions"})
EXCEPTION_KEYS = frozenset({"code", "subject", "reason", "expires"})


def load_policy(path):
    """Load and validate a TOML or JSON policy file as untrusted local input."""
    raw = read_limited_text(path, MAX_POLICY_BYTES, "policy file")
    is_json = str(path).lower().endswith(".json")
    try:
        loaded = json.loads(raw) if is_json else tomllib.loads(raw)
    except (ValueError, RecursionError, tomllib.TOMLDecodeError):
        raise ReviewError("Policy file is not valid TOML or JSON.") from None
    if not isinstance(loaded, dict):
        raise ReviewError("Policy file must be a table/object at the top level.")
    unknown = sorted(set(loaded) - ALLOWED_KEYS)
    if unknown:
        names = ", ".join(sanitize_text(k) for k in unknown)
        raise ReviewError(f"Unknown policy key(s): {names}.")
    critical = loaded.get("critical_roles", [])
    if not isinstance(critical, list) or any(not isinstance(r, str) or not r.strip() for r in critical):
        raise ReviewError("Policy 'critical_roles' must be a list of non-empty role UUIDs or names.")
    raw_exceptions = loaded.get("exceptions", [])
    if not isinstance(raw_exceptions, list):
        raise ReviewError("Policy 'exceptions' must be a list of tables/objects.")
    exceptions = []
    for index, entry in enumerate(raw_exceptions, 1):
        if not isinstance(entry, dict):
            raise ReviewError(f"Policy exception #{index} must be a table/object.")
        extra = sorted(set(entry) - EXCEPTION_KEYS)
        if extra:
            names = ", ".join(sanitize_text(k) for k in extra)
            raise ReviewError(f"Policy exception #{index} has unknown key(s): {names}.")
        code = entry.get("code")
        subject = entry.get("subject")
        reason = entry.get("reason")
        expires = entry.get("expires")
        if not isinstance(code, str) or code not in CHECKS or code == "expired-exception":
            raise ReviewError(f"Policy exception #{index} has an unknown check code '{sanitize_text(code)}'.")
        if not isinstance(subject, str) or not subject.strip():
            raise ReviewError(f"Policy exception #{index} needs a non-empty 'subject' (UUID or '*').")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300:
            raise ReviewError(f"Policy exception #{index} needs a 'reason' of 1–300 characters.")
        if isinstance(expires, date) and not isinstance(expires, datetime):
            expires = expires.isoformat()
        try:
            if not isinstance(expires, str) or date.fromisoformat(expires).isoformat() != expires:
                raise ValueError
        except ValueError:
            raise ReviewError(f"Policy exception #{index} needs 'expires' in YYYY-MM-DD format.") from None
        exceptions.append(
            {
                "code": code,
                "subject": subject.strip(),
                "reason": reason.strip(),
                "expires": expires,
            }
        )
    return {
        "critical_roles": [r.strip().casefold() for r in critical],
        "exceptions": exceptions,
    }


def apply_policy(findings, data, policy, today):
    """Apply critical-role elevation and time-bounded exceptions.

    Returns (active_findings, suppressed_findings).
    """
    if not policy:
        return list(findings), []
    critical_set = set(policy.get("critical_roles") or [])
    critical_subjects = set()
    coverage_rows = data.get("coverage") if isinstance(data, dict) else None
    for row in coverage_rows if isinstance(coverage_rows, list) else []:
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        if not isinstance(role, dict):
            continue
        raw_id = role.get("id")
        role_id = str(raw_id).strip().casefold() if isinstance(raw_id, str) and raw_id.strip() else ""
        raw_name = role.get("displayName")
        role_name = raw_name.strip().casefold() if isinstance(raw_name, str) and raw_name.strip() else ""
        if (role_id and role_id in critical_set) or (role_name and role_name in critical_set):
            if role_id:
                critical_subjects.add(role_id)
            reviews = row.get("reviews")
            for review in reviews if isinstance(reviews, list) else []:
                if not isinstance(review, dict):
                    continue
                rev_id = review.get("id")
                if isinstance(rev_id, str) and rev_id.strip():
                    critical_subjects.add(rev_id.strip().casefold())

    active_exc = []
    expired_exc = []
    for exc in policy.get("exceptions") or []:
        if exc["expires"] >= today:
            active_exc.append(exc)
        else:
            expired_exc.append(exc)

    def matching_exception(item):
        subject = str(item.get("subjectId", "")).casefold()
        for exc in active_exc:
            if exc["code"] == item.get("code") and (
                exc["subject"] == "*" or exc["subject"].casefold() == subject
            ):
                return exc
        return None

    def mark_critical(entry):
        subj = str(entry.get("subjectId", "")).strip().casefold()
        if subj and subj in critical_subjects:
            entry["critical"] = True
            if entry.get("severity") != "high":
                entry["severity"] = "high"
            if not str(entry.get("detail", "")).startswith("[Critical role] "):
                entry["detail"] = "[Critical role] " + str(entry.get("detail", ""))
        return entry

    active = []
    suppressed = []
    for item in findings:
        entry = mark_critical(dict(item))
        exc = matching_exception(entry)
        if exc is not None:
            entry["exceptionReason"] = exc["reason"]
            entry["exceptionExpires"] = exc["expires"]
            suppressed.append(entry)
        else:
            active.append(entry)

    for exc in expired_exc:
        expired_item = mark_critical(
            finding(
                "medium",
                "expired-exception",
                "Policy exception expired",
                exc["code"],
                exc["subject"],
                f"Exception expired on {exc['expires']} (reason: {exc['reason']}).",
                "Renew the exception with a new expiry date or resolve the underlying finding.",
            )
        )
        active.append(expired_item)

    active.sort(
        key=lambda item: SEVERITIES.index(item["severity"]) if item.get("severity") in SEVERITIES else 9
    )
    return active, suppressed
