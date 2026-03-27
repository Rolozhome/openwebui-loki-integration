#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOOL_PATH = ROOT / "open-webui-tool" / "loki_guarded_logs.py"
EXPECTED_VALVES = [
    "api_base_url",
    "timeout_seconds",
    "auth_type",
    "bearer_token",
    "api_key",
    "api_key_header_name",
    "default_since",
    "default_limit",
]


def request_json(opener, method: str, url: str, payload: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        parsed = json.loads(body) if body else {}
        return exc.code, parsed


def ensure_session(opener, base_url: str, email: str, password: str, name: str) -> dict:
    signin_payload = {"email": email, "password": password}
    status, body = request_json(opener, "POST", f"{base_url}/api/v1/auths/signin", signin_payload)
    if status == 200:
        return body

    signup_payload = {
        "email": email,
        "password": password,
        "name": name,
        "profile_image_url": "/user.png",
    }
    signup_status, signup_body = request_json(opener, "POST", f"{base_url}/api/v1/auths/signup", signup_payload)
    if signup_status == 200:
        return signup_body

    raise SystemExit(
        "Could not sign in or sign up in Open WebUI. "
        f"signin_status={status} signup_status={signup_status} signup_body={signup_body!r}. "
        "If the existing Open WebUI instance already persists another admin user, export OPEN_WEBUI_ADMIN_EMAIL and "
        "OPEN_WEBUI_ADMIN_PASSWORD with the real credentials before retrying."
    )


def main() -> int:
    open_webui_url = os.getenv("OPEN_WEBUI_URL", "http://localhost:3000").rstrip("/")
    admin_email = os.getenv("OPEN_WEBUI_ADMIN_EMAIL", "admin@openwebui.local")
    admin_password = os.getenv("OPEN_WEBUI_ADMIN_PASSWORD", "change-me")
    admin_name = os.getenv("OPEN_WEBUI_ADMIN_NAME", "Loki Integration Admin")
    tool_id = os.getenv("OPEN_WEBUI_TOOL_ID", "loki_guarded_logs")
    tool_name = os.getenv("OPEN_WEBUI_TOOL_NAME", "Loki Guarded Logs")
    tool_path = Path(os.getenv("OPEN_WEBUI_TOOL_PATH", str(DEFAULT_TOOL_PATH)))

    if not tool_path.exists():
        raise SystemExit(f"Tool file not found: {tool_path}")

    cookie_jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))

    session = ensure_session(opener, open_webui_url, admin_email, admin_password, admin_name)
    token = session.get("token")
    if not token:
        raise SystemExit(f"Open WebUI session did not return a token: {session}")

    tool_content = tool_path.read_text(encoding="utf-8")
    form = {
        "id": tool_id,
        "name": tool_name,
        "content": tool_content,
        "meta": {
            "description": "Safe Loki queries through a guarded intermediary API.",
        },
    }

    get_status, _ = request_json(opener, "GET", f"{open_webui_url}/api/v1/tools/id/{tool_id}", token=token)
    if get_status == 200:
        action = "updated"
        status, body = request_json(opener, "POST", f"{open_webui_url}/api/v1/tools/id/{tool_id}/update", form, token=token)
    else:
        action = "created"
        status, body = request_json(opener, "POST", f"{open_webui_url}/api/v1/tools/create", form, token=token)

    if status != 200:
        raise SystemExit(f"Failed to install tool: status={status} body={body}")

    verify_status, verify_body = request_json(opener, "GET", f"{open_webui_url}/api/v1/tools/id/{tool_id}", token=token)
    if verify_status != 200:
        raise SystemExit(f"Tool install succeeded but verification failed: status={verify_status} body={verify_body}")

    installed_content = verify_body.get("content", "")
    detected_valves = [name for name in EXPECTED_VALVES if name in installed_content]

    print(
        json.dumps(
            {
                "status": "ok",
                "session_user": {
                    "id": session.get("id"),
                    "email": session.get("email"),
                    "role": session.get("role"),
                },
                "tool": {
                    "action": action,
                    "id": verify_body.get("id"),
                    "name": verify_body.get("name"),
                    "description": (verify_body.get("meta") or {}).get("description"),
                    "spec_count": len(verify_body.get("specs") or []),
                    "detected_valves": detected_valves,
                },
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
