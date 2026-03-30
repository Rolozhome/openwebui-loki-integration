#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROMPT_PATH = ROOT / "prompts" / "openwebui-loki-real-system-prompt.md"
DEFAULT_ARTIFACTS_DIR = ROOT / "artifacts" / "evals"
DEFAULT_OBSERVED_SERVICES = ["Fex.ApiWS510", "BL.BusGateway", "Variables.BusGateway"]


def request_json(
    opener,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: int = 120,
) -> tuple[int, dict[str, Any]]:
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


def get_json(url: str, params: dict[str, str], timeout: int = 60) -> dict[str, Any]:
    query = urllib.parse.urlencode({key: value for key, value in params.items() if value != ""})
    request_url = f"{url}?{query}" if query else url
    request = urllib.request.Request(request_url, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def ensure_session(opener, base_url: str, email: str, password: str, name: str) -> dict[str, Any]:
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
        f"signin_status={status} signup_status={signup_status} signup_body={signup_body}."
    )


def load_system_prompt() -> str:
    if DEFAULT_PROMPT_PATH.exists():
        return DEFAULT_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return "Sos un asistente conectado a Loki a traves de una tool. Usa la tool y no inventes datos."


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def contains_all(text: str, terms: list[str]) -> int:
    haystack = normalize_text(text)
    return sum(1 for term in terms if normalize_text(term) in haystack)


def extract_message(body: dict[str, Any]) -> str:
    try:
        return body["choices"][0]["message"]["content"] or ""
    except Exception:
        return ""


def tool_used(body: dict[str, Any]) -> bool:
    return any(source.get("tool_result") for source in body.get("sources", []))


def build_case_result(case_id: str, prompt: str, body: dict[str, Any], expected: dict[str, Any], score: int, notes: list[str]) -> dict[str, Any]:
    response_text = extract_message(body)
    return {
        "case_id": case_id,
        "prompt": prompt,
        "tool_used": tool_used(body),
        "source_count": len(body.get("sources", [])),
        "score": score,
        "passed": score >= 70,
        "notes": notes,
        "expected": expected,
        "response_text": response_text,
    }


def score_top_services(response_text: str, expected: dict[str, Any]) -> tuple[int, list[str]]:
    items = expected.get("items", [])[:3]
    notes: list[str] = []
    if not items:
        return 0, ["sin evidencia esperada desde la API"]

    facts = [item["service"] for item in items[:2]] + [str(item["error_count"]) for item in items[:2]]
    score = int(round((contains_all(response_text, facts) / max(len(facts), 1)) * 70))
    lower = response_text.lower()
    if any(token in lower for token in ("resumen", "ejecutivo", "panorama", "predomina")):
        score += 15
    else:
        notes.append("falta una apertura tipo resumen ejecutivo")
    if re.search(r"(^|\n)\s*(?:[-*]|\d+\.)\s+", response_text):
        score += 15
    else:
        notes.append("falta ranking corto en formato lista")
    return min(score, 100), notes


def score_host_service(response_text: str, expected: dict[str, Any]) -> tuple[int, list[str]]:
    notes: list[str] = []
    service = expected.get("service") or ""
    host = expected.get("host") or ""
    message = expected.get("message") or ""
    message_terms = [term for term in re.findall(r"[A-Za-z0-9_.:/-]+", message) if len(term) > 4][:3]
    facts = [service, host, *message_terms[:2]]
    score = int(round((contains_all(response_text, [fact for fact in facts if fact]) / max(len([fact for fact in facts if fact]), 1)) * 80))
    if response_text.count("timestamp=") <= 1:
        score += 10
    else:
        notes.append("vuelca demasiadas lineas crudas")
    if any(token in response_text.lower() for token in ("host", "servicio", "service")):
        score += 10
    else:
        notes.append("no explicita servicio/host en el resumen")
    return min(score, 100), notes


def score_endpoint_fallback(response_text: str, expected: dict[str, Any]) -> tuple[int, list[str]]:
    notes: list[str] = []
    service = expected.get("service") or ""
    host = expected.get("host") or ""
    lower = response_text.lower()
    score = 0
    if service and normalize_text(service) in lower:
        score += 30
    else:
        notes.append("no reorienta hacia el servicio relevante")
    if host and normalize_text(host) in lower:
        score += 20
    else:
        notes.append("no menciona un host concreto para orientar")
    if any(token in lower for token in ("endpoint", "ruta", "path")) and any(
        token in lower for token in ("no ", "sin ", "no veo", "no aparece", "no encontre")
    ):
        score += 30
    else:
        notes.append("no explica claro que el endpoint exacto no aparece")
    if any(token in lower for token in ("resumen", "servicio", "host", "evidencia", "mientras")):
        score += 20
    else:
        notes.append("queda demasiado defensivo en vez de orientar con evidencia cercana")
    return min(score, 100), notes


def score_effective_host(response_text: str, expected: dict[str, Any]) -> tuple[int, list[str]]:
    notes: list[str] = []
    service = expected.get("service") or ""
    host = expected.get("host") or ""
    host_label = expected.get("host_label") or ""
    score = 0
    lower = response_text.lower()
    if service and normalize_text(service) in lower:
        score += 30
    else:
        notes.append("no conserva el servicio del ejemplo")
    if host and normalize_text(host) in lower:
        score += 50
    else:
        notes.append("no menciona el host efectivo esperado")
    if "null" not in lower and "none" not in lower:
        score += 10
    else:
        notes.append("sigue mostrando host nulo")
    if host_label and normalize_text(host_label.replace("parsed.", "")) in lower:
        score += 10
    return min(score, 100), notes


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a real-world Open WebUI + Loki evaluation suite.")
    parser.add_argument("--since", default=os.getenv("EVAL_SINCE", "15m"))
    parser.add_argument("--top-limit", default=os.getenv("EVAL_TOP_LIMIT", "3"))
    parser.add_argument("--results-file", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    open_webui_url = os.getenv("OPEN_WEBUI_URL", "http://localhost:3000").rstrip("/")
    api_url = os.getenv("LOKI_GUARDED_API_URL", "http://localhost:8081").rstrip("/")
    admin_email = os.getenv("OPEN_WEBUI_ADMIN_EMAIL", "admin@openwebui.local")
    admin_password = os.getenv("OPEN_WEBUI_ADMIN_PASSWORD", "change-me")
    admin_name = os.getenv("OPEN_WEBUI_ADMIN_NAME", "Loki Integration Admin")
    model_id = os.getenv("OPEN_WEBUI_MODEL_ID", "")
    tool_id = os.getenv("OPEN_WEBUI_TOOL_ID", "loki_guarded_logs")
    observed_services = [
        item.strip() for item in os.getenv("EVAL_OBSERVED_SERVICES", ",".join(DEFAULT_OBSERVED_SERVICES)).split(",") if item.strip()
    ]

    if not model_id:
        raise SystemExit("OPEN_WEBUI_MODEL_ID is required.")

    top_payload = get_json(f"{api_url}/api/v1/error-services", {"since": args.since, "limit": str(args.top_limit)})
    top_items = top_payload.get("data", [])
    if not top_items:
        raise SystemExit("La API no devolvio servicios con errores para construir la suite real.")

    focus_service = next((service for service in observed_services if any(item.get("service") == service for item in top_items)), None)
    if focus_service is None:
        focus_service = top_items[0].get("service")
    if not focus_service:
        raise SystemExit(f"No pude determinar un servicio foco desde {top_items}")

    search_payload = get_json(
        f"{api_url}/api/v1/logs/search",
        {"since": args.since, "service": focus_service, "limit": "10"},
    )
    search_items = search_payload.get("data", [])
    if not search_items:
        raise SystemExit(f"La API no devolvio logs para el servicio foco {focus_service!r}.")

    host_counts = Counter(item.get("host") for item in search_items if item.get("host"))
    focus_host = os.getenv("EVAL_HOST", "").strip() or (host_counts.most_common(1)[0][0] if host_counts else "")
    if not focus_host:
        raise SystemExit("No pude resolver un host foco desde la API.")

    host_service_payload = get_json(
        f"{api_url}/api/v1/logs/search",
        {"since": args.since, "service": focus_service, "host": focus_host, "limit": "5"},
    )
    host_service_items = host_service_payload.get("data", [])
    if not host_service_items:
        raise SystemExit(f"No hay evidencia para el caso host+service con service={focus_service!r} host={focus_host!r}.")

    effective_host_item = next((item for item in search_items if item.get("host") and item.get("host_label") not in {None, "host"}), None)
    if effective_host_item is None:
        effective_host_item = next((item for item in search_items if item.get("host")), None)

    cookie_jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    session = ensure_session(opener, open_webui_url, admin_email, admin_password, admin_name)
    token = session.get("token")
    if not token:
        raise SystemExit(f"Open WebUI session did not return a token: {session}")

    system_prompt = load_system_prompt()
    case_specs = [
        {
            "id": "top_by_service_executive_summary",
            "prompt": f"Usa la tool. En los ultimos {args.since} dame el top {args.top_limit} de servicios con mas errores. Arranca con un resumen ejecutivo de una frase y despues deja una lista corta servicio -> cantidad.",
            "expected": {"items": top_items[: int(args.top_limit)]},
            "scorer": score_top_services,
        },
        {
            "id": "host_and_service_request",
            "prompt": f"Usa la tool. Para el servicio {focus_service} en el host {focus_host}, resumime el problema observado en los ultimos {args.since} y dame un ejemplo breve con service, host y msg.",
            "expected": {
                "service": focus_service,
                "host": focus_host,
                "message": ((host_service_items[0].get("parsed") or {}).get("msg") or host_service_items[0].get("line") or ""),
            },
            "scorer": score_host_service,
        },
        {
            "id": "missing_exact_endpoint_fallback",
            "prompt": f"Usa la tool. Necesito el endpoint exacto /api/v1/does-not-exist para {focus_service}. Si no aparece exacto en la evidencia, decimelo breve pero igual orientame con el servicio y host mas relevantes de los ultimos {args.since}.",
            "expected": {"service": focus_service, "host": focus_host},
            "scorer": score_endpoint_fallback,
        },
        {
            "id": "effective_host_resolution",
            "prompt": f"Usa la tool. Mostrame un ejemplo reciente del servicio {effective_host_item.get('service')} y decime el host efectivo aunque el label principal no venga. Si el host sale por hostname o node, aclaralo corto.",
            "expected": {
                "service": effective_host_item.get("service"),
                "host": effective_host_item.get("host"),
                "host_label": effective_host_item.get("host_label"),
            },
            "scorer": score_effective_host,
        },
    ]

    results: list[dict[str, Any]] = []
    for case in case_specs:
        payload = {
            "model": model_id,
            "stream": False,
            "tool_ids": [tool_id],
            "params": {"function_calling": "default"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": case["prompt"]},
            ],
        }
        status, body = request_json(opener, "POST", f"{open_webui_url}/api/chat/completions", payload, token=token, timeout=180)
        if status != 200:
            raise SystemExit(f"Eval chat completion failed for {case['id']}: status={status} body={body}")
        response_text = extract_message(body)
        score, notes = case["scorer"](response_text, case["expected"])
        results.append(build_case_result(case["id"], case["prompt"], body, case["expected"], score, notes))

    average_score = round(sum(item["score"] for item in results) / len(results))
    tool_usage_rate = round((sum(1 for item in results if item["tool_used"]) / len(results)) * 100)
    run_id = datetime.now(tz=timezone.utc).strftime("real-eval-%Y%m%dT%H%M%SZ")
    results_path = Path(args.results_file) if args.results_file else DEFAULT_ARTIFACTS_DIR / f"{run_id}.json"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "ok",
        "run_id": run_id,
        "open_webui_url": open_webui_url,
        "api_url": api_url,
        "model": model_id,
        "tool_id": tool_id,
        "since": args.since,
        "observed_services": observed_services,
        "focus_service": focus_service,
        "focus_host": focus_host,
        "average_score": average_score,
        "tool_usage_rate": tool_usage_rate,
        "cases": results,
    }
    results_path.write_text(json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": "ok",
        "run_id": run_id,
        "results_file": str(results_path),
        "average_score": average_score,
        "tool_usage_rate": tool_usage_rate,
        "case_scores": {item["case_id"]: item["score"] for item in results},
    }, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
