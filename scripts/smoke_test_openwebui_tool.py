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
DEFAULT_SYSTEM_PROMPT_PATH = ROOT / "prompts" / "openwebui-loki-real-system-prompt.md"


def request_json(opener, method: str, url: str, payload: dict | None = None, token: str | None = None, timeout: int = 90) -> tuple[int, dict]:
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        parsed = json.loads(body) if body else {}
        return exc.code, parsed
    except TimeoutError as exc:
        raise SystemExit(f"Smoke test request timed out: {exc}") from exc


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
        f"signin_status={status} signup_status={signup_status} signup_body={signup_body}. "
        "If Open WebUI is using a persisted admin from an existing instance, export OPEN_WEBUI_ADMIN_EMAIL and "
        "OPEN_WEBUI_ADMIN_PASSWORD with the real credentials before retrying."
    )


def main() -> int:
    open_webui_url = os.getenv("OPEN_WEBUI_URL", "http://localhost:3000").rstrip("/")
    admin_email = os.getenv("OPEN_WEBUI_ADMIN_EMAIL", "admin@openwebui.local")
    admin_password = os.getenv("OPEN_WEBUI_ADMIN_PASSWORD", "change-me")
    admin_name = os.getenv("OPEN_WEBUI_ADMIN_NAME", "Loki Integration Admin")
    tool_id = os.getenv("OPEN_WEBUI_TOOL_ID", "loki_guarded_logs")
    model_id = os.getenv("OPEN_WEBUI_MODEL_ID", "")
    request_timeout = int(os.getenv("OPEN_WEBUI_REQUEST_TIMEOUT", "180"))
    prompt = os.getenv(
        "OPEN_WEBUI_SMOKE_PROMPT",
        "Usa la tool instalada para consultar Loki. Dame el top 2 de servicios con mas errores en los ultimos 15m y despues resumime un error reciente con servicio, host y mensaje.",
    )
    system_prompt = os.getenv(
        "OPEN_WEBUI_SYSTEM_PROMPT",
        DEFAULT_SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip() if DEFAULT_SYSTEM_PROMPT_PATH.exists() else "Sos un asistente conectado a Loki a traves de una tool. Usa la tool para responder con datos reales, no inventes logs ni escribas LogQL libre.",
    )

    if not model_id:
        raise SystemExit("OPEN_WEBUI_MODEL_ID is required for the smoke test.")

    cookie_jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    session = ensure_session(opener, open_webui_url, admin_email, admin_password, admin_name)
    token = session.get("token")
    if not token:
        raise SystemExit(f"Open WebUI session did not return a token: {session}")

    payload = {
        "model": model_id,
        "stream": False,
        "tool_ids": [tool_id],
        "params": {"function_calling": "default"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }

    status, body = request_json(
        opener,
        "POST",
        f"{open_webui_url}/api/chat/completions",
        payload,
        token=token,
        timeout=request_timeout,
    )
    if status != 200:
        raise SystemExit(f"Smoke test failed: status={status} body={body}")

    try:
        content = body["choices"][0]["message"]["content"]
    except Exception:
        content = json.dumps(body, ensure_ascii=True)

    sources = body.get("sources", [])
    tool_used = any(source.get("tool_result") for source in sources)

    print(
        json.dumps(
            {
                "status": "ok",
                "model": model_id,
                "request_timeout": request_timeout,
                "tool_ids": [tool_id],
                "tool_used": tool_used,
                "source_count": len(sources),
                "response_preview": content[:2000],
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
