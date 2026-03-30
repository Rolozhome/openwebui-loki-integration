from __future__ import annotations

import os
import re
import shlex
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, cast

import httpx
from fastapi import FastAPI, HTTPException, Query


app = FastAPI(title="Loki Guarded API", version="0.3.0")

LOKI_BASE_URL = os.getenv("LOKI_BASE_URL", "http://localhost:3100").rstrip("/")
LOKI_JOB_LABEL = os.getenv("LOKI_JOB_LABEL", "job").strip() or "job"
LOKI_JOB = os.getenv("LOKI_JOB", "").strip()
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "10"))
MAX_RANGE_HOURS = int(os.getenv("MAX_RANGE_HOURS", "24"))
DEFAULT_RANGE = os.getenv("DEFAULT_RANGE", "15m")
MAX_LIMIT = int(os.getenv("MAX_LIMIT", "100"))
DEFAULT_LIMIT = int(os.getenv("DEFAULT_LIMIT", "20"))
MAX_TOP_LIMIT = int(os.getenv("MAX_TOP_LIMIT", "10"))
LOKI_SERVICE_LABEL = os.getenv("LOKI_SERVICE_LABEL", "app").strip() or "app"
LOKI_HOST_LABEL = os.getenv("LOKI_HOST_LABEL", "host").strip() or "host"
LOKI_LEVEL_LABEL = os.getenv("LOKI_LEVEL_LABEL", "level").strip() or "level"
LOKI_HOST_FALLBACK_LABELS = tuple(
    item.strip()
    for item in os.getenv("LOKI_HOST_FALLBACK_LABELS", f"{LOKI_HOST_LABEL},hostname,node").split(",")
    if item.strip()
)

LOKI_AUTH_TYPE = cast(
    Literal["none", "bearer", "api_key", "basic"],
    os.getenv("LOKI_AUTH_TYPE", "none").strip().lower() or "none",
)
LOKI_BEARER_TOKEN = os.getenv("LOKI_BEARER_TOKEN", "")
LOKI_API_KEY = os.getenv("LOKI_API_KEY", "")
LOKI_API_KEY_HEADER_NAME = os.getenv("LOKI_API_KEY_HEADER_NAME", "X-API-Key")
LOKI_BASIC_USERNAME = os.getenv("LOKI_BASIC_USERNAME", "")
LOKI_BASIC_PASSWORD = os.getenv("LOKI_BASIC_PASSWORD", "")
LOKI_TENANT_ID = os.getenv("LOKI_TENANT_ID", "")
LOKI_TENANT_HEADER = os.getenv("LOKI_TENANT_HEADER", "X-Scope-OrgID")

ALLOWED_SERVICES = tuple(item.strip() for item in os.getenv("ALLOWED_SERVICES", "").split(",") if item.strip())
ALLOWED_HOSTS = tuple(item.strip() for item in os.getenv("ALLOWED_HOSTS", "").split(",") if item.strip())
ALLOWED_LEVELS = tuple(
    item.strip() for item in os.getenv("ALLOWED_LEVELS", "DEBUG,ERROR,FATAL,INFO,WARN,info").split(",") if item.strip()
)
ERROR_LEVELS = tuple(item.strip() for item in os.getenv("ERROR_LEVELS", "ERROR,FATAL,error,fatal").split(",") if item.strip())

LEVEL_ALIASES = {
    "debug": "DEBUG",
    "dbg": "DEBUG",
    "info": "INFO",
    "information": "INFO",
    "warn": "WARN",
    "warning": "WARN",
    "err": "ERROR",
    "error": "ERROR",
    "fatal": "FATAL",
    "critical": "FATAL",
}

_DURATION_RE = re.compile(r"^(\d+)([smhd])$")
_LOGFMT_RE = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>.*)$")


def parse_duration(raw: str) -> timedelta:
    match = _DURATION_RE.match(raw)
    if not match:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "invalid_duration",
                "message": "range/since debe usar formato <numero><s|m|h|d>",
                "value": raw,
            },
        )

    amount = int(match.group(1))
    unit = match.group(2)
    seconds_per_unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    duration = timedelta(seconds=amount * seconds_per_unit)
    max_duration = timedelta(hours=MAX_RANGE_HOURS)

    if duration <= timedelta(0) or duration > max_duration:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "range_too_large",
                "message": f"range/since debe ser mayor a 0 y menor o igual a {MAX_RANGE_HOURS}h",
                "value": raw,
            },
        )

    return duration


def normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def resolve_allowed(
    name: str,
    value: str | None,
    allowed: tuple[str, ...],
    *,
    aliases: dict[str, str] | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    normalized_value = normalize_optional_text(value)
    if normalized_value is None:
        return None, None
    if not allowed:
        return normalized_value, None

    candidate = aliases.get(normalized_value.casefold(), normalized_value) if aliases else normalized_value

    if candidate in allowed:
        if candidate != normalized_value:
            return candidate, {
                "field": name,
                "requested": normalized_value,
                "applied": candidate,
                "reason": "alias_match",
            }
        return candidate, None

    casefold_matches = [item for item in allowed if item.casefold() == candidate.casefold()]
    if len(casefold_matches) == 1:
        resolved = casefold_matches[0]
        return resolved, {
            "field": name,
            "requested": normalized_value,
            "applied": resolved,
            "reason": "case_insensitive_match",
        }

    detail: dict[str, Any] = {
        "field": name,
        "value": normalized_value,
        "allowed": list(allowed),
    }
    if len(casefold_matches) > 1:
        detail.update(
            {
                "error": "ambiguous_filter",
                "message": f"{name} coincide con multiples valores permitidos; usa un valor exacto",
                "candidates": casefold_matches,
            }
        )
    else:
        detail.update(
            {
                "error": "invalid_filter",
                "message": f"{name} debe ser uno de los valores permitidos",
            }
        )
    raise HTTPException(status_code=422, detail=detail)


def clamp_limit(limit: int, *, max_limit: int = MAX_LIMIT) -> tuple[int, dict[str, Any] | None]:
    clamped = min(max(limit, 1), max_limit)
    if clamped == limit:
        return clamped, None
    reason = "clamped_to_min" if limit < 1 else "clamped_to_max"
    return clamped, {
        "field": "limit",
        "requested": limit,
        "applied": clamped,
        "reason": reason,
    }


def quote_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def quote_label_regex(values: tuple[str, ...]) -> str:
    return "|".join(re.escape(value) for value in values)


def build_meta_notices(*entries: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry is not None]


def build_empty_hints(*, service: str | None, host: str | None, level: str | None) -> list[str]:
    hints = ["Amplia el rango `since` si esperabas actividad reciente."]
    if service:
        hints.append("Proba sin `service` si no estas seguro del nombre exacto del servicio.")
    if host:
        hints.append("Proba sin `host` para confirmar si el filtro esta dejando afuera resultados.")
    if level:
        hints.append("Proba sin `level` o con otro alias comun como ERROR/WARN/INFO para ampliar la busqueda.")
    return hints


def build_matchers(
    service: str | None,
    host: str | None,
    level: str | None,
    *,
    level_values: tuple[str, ...] | None = None,
) -> str:
    matchers: list[str] = []
    if LOKI_JOB:
        matchers.append(f'{LOKI_JOB_LABEL}="{quote_label_value(LOKI_JOB)}"')
    if service:
        matchers.append(f'{LOKI_SERVICE_LABEL}="{quote_label_value(service)}"')
    if host:
        matchers.append(f'{LOKI_HOST_LABEL}="{quote_label_value(host)}"')
    if level_values:
        matchers.append(f'{LOKI_LEVEL_LABEL}=~"{quote_label_regex(level_values)}"')
    elif level:
        matchers.append(f'{LOKI_LEVEL_LABEL}="{quote_label_value(level)}"')
    return "{" + ", ".join(matchers) + "}"


def format_ns(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1_000_000_000))


def parse_logfmt_line(line: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for token in shlex.split(line):
        match = _LOGFMT_RE.match(token)
        if not match:
            continue
        parsed[match.group("key")] = match.group("value")
    return parsed


def resolve_effective_host(labels: dict[str, Any], parsed: dict[str, str]) -> tuple[str | None, str | None]:
    for key in LOKI_HOST_FALLBACK_LABELS:
        value = normalize_optional_text(labels.get(key))
        if value:
            return value, key

    for key in ("host", "hostname", "node"):
        value = normalize_optional_text(parsed.get(key))
        if value:
            return value, f"parsed.{key}"

    return None, None


def build_loki_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    if LOKI_AUTH_TYPE == "bearer" and LOKI_BEARER_TOKEN.strip():
        headers["Authorization"] = f"Bearer {LOKI_BEARER_TOKEN.strip()}"
    elif LOKI_AUTH_TYPE == "api_key" and LOKI_API_KEY.strip():
        headers[LOKI_API_KEY_HEADER_NAME.strip() or "X-API-Key"] = LOKI_API_KEY.strip()
    if LOKI_TENANT_ID.strip():
        headers[LOKI_TENANT_HEADER.strip() or "X-Scope-OrgID"] = LOKI_TENANT_ID.strip()
    return headers


def build_loki_auth() -> tuple[str, str] | None:
    if LOKI_AUTH_TYPE != "basic":
        return None
    username = LOKI_BASIC_USERNAME.strip()
    password = LOKI_BASIC_PASSWORD
    if not username:
        return None
    return (username, password)


async def loki_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(
                f"{LOKI_BASE_URL}{path}",
                params=params,
                headers=build_loki_headers(),
                auth=build_loki_auth(),
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "loki_http_error",
                "message": "Loki devolvio un error upstream",
                "status_code": exc.response.status_code,
                "body": exc.response.text,
            },
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "loki_unreachable",
                "message": "No se pudo conectar con Loki",
                "detail": str(exc),
            },
        ) from exc

    if payload.get("status") != "success":
        raise HTTPException(
            status_code=502,
            detail={
                "error": "loki_invalid_response",
                "message": "Loki no devolvio una respuesta exitosa",
                "payload": payload,
            },
        )

    return payload


def map_stream_result(payload: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for stream in payload.get("data", {}).get("result", []):
        labels = stream.get("stream", {})
        for ts_ns, line in stream.get("values", []):
            timestamp = datetime.fromtimestamp(int(ts_ns) / 1_000_000_000, tz=timezone.utc)
            parsed = parse_logfmt_line(line)
            effective_host, effective_host_label = resolve_effective_host(labels, parsed)
            entries.append(
                {
                    "timestamp": timestamp.isoformat().replace("+00:00", "Z"),
                    "service": labels.get(LOKI_SERVICE_LABEL) or parsed.get("service") or parsed.get("app"),
                    "host": effective_host,
                    "host_label": effective_host_label,
                    "level": labels.get(LOKI_LEVEL_LABEL) or parsed.get("level"),
                    "labels": labels,
                    "line": line,
                    "parsed": parsed,
                }
            )

    entries.sort(key=lambda item: item["timestamp"], reverse=True)
    return entries[:limit]


@app.get("/health")
async def health() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(
                f"{LOKI_BASE_URL}/ready",
                headers=build_loki_headers(),
                auth=build_loki_auth(),
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "loki_unreachable",
                "message": "No se pudo verificar el estado de Loki",
                "detail": str(exc),
            },
        ) from exc

    return {
        "status": "ok",
        "proxy": "loki-guarded-api",
        "loki_base_url": LOKI_BASE_URL,
        "job": {
            "label": LOKI_JOB_LABEL,
            "value": LOKI_JOB or None,
            "enabled": bool(LOKI_JOB),
        },
        "labels": {
            "service": LOKI_SERVICE_LABEL,
            "host": LOKI_HOST_LABEL,
            "host_candidates": list(LOKI_HOST_FALLBACK_LABELS),
            "level": LOKI_LEVEL_LABEL,
        },
        "restrictions": {
            "allowed_services": list(ALLOWED_SERVICES),
            "allowed_hosts": list(ALLOWED_HOSTS),
            "allowed_levels": list(ALLOWED_LEVELS),
            "error_levels": list(ERROR_LEVELS),
            "max_range_hours": MAX_RANGE_HOURS,
            "max_limit": MAX_LIMIT,
            "max_top_limit": MAX_TOP_LIMIT,
        },
        "upstream": {
            "status_code": response.status_code,
            "body": response.text.strip(),
        },
    }


@app.get("/api/v1/errors")
async def recent_errors(
    since: str = Query(DEFAULT_RANGE),
    limit: int = Query(DEFAULT_LIMIT),
    service: str | None = Query(None),
    host: str | None = Query(None),
) -> dict[str, Any]:
    window = parse_duration(since)
    effective_limit, limit_notice = clamp_limit(limit)
    service, service_notice = resolve_allowed("service", service, ALLOWED_SERVICES)
    host, host_notice = resolve_allowed("host", host, ALLOWED_HOSTS)

    end = datetime.now(tz=timezone.utc)
    start = end - window
    query = build_matchers(service, host, None, level_values=ERROR_LEVELS)
    payload = await loki_get(
        "/loki/api/v1/query_range",
        {
            "query": query,
            "start": format_ns(start),
            "end": format_ns(end),
            "limit": effective_limit,
            "direction": "backward",
        },
    )
    items = map_stream_result(payload, effective_limit)

    return {
        "data": items,
        "meta": {
            "count": len(items),
            "filters": {
                "service": service,
                "host": host,
                "level": list(ERROR_LEVELS),
            },
            "range": {
                "since": since,
                "start": start.isoformat().replace("+00:00", "Z"),
                "end": end.isoformat().replace("+00:00", "Z"),
            },
            "limit": effective_limit,
            "notices": build_meta_notices(limit_notice, service_notice, host_notice),
            "hints": build_empty_hints(service=service, host=host, level=None) if not items else [],
            "query": query,
        },
    }


@app.get("/api/v1/error-services")
async def top_error_services(
    since: str = Query(DEFAULT_RANGE),
    limit: int = Query(5),
) -> dict[str, Any]:
    window = parse_duration(since)
    effective_limit, limit_notice = clamp_limit(limit, max_limit=MAX_TOP_LIMIT)
    query = (
        f"topk({effective_limit}, sum by ({LOKI_SERVICE_LABEL}) "
        f"(count_over_time({build_matchers(None, None, None, level_values=ERROR_LEVELS)}[{since}])))"
    )
    payload = await loki_get("/loki/api/v1/query", {"query": query})

    items = []
    for item in payload.get("data", {}).get("result", []):
        service = item.get("metric", {}).get(LOKI_SERVICE_LABEL, "unknown")
        value = item.get("value", [None, "0"])[1]
        items.append({"service": service, "error_count": int(float(value))})

    items.sort(key=lambda item: item["error_count"], reverse=True)
    now = datetime.now(tz=timezone.utc)

    return {
        "data": items,
        "meta": {
            "count": len(items),
            "range": {
                "since": since,
                "start": (now - window).isoformat().replace("+00:00", "Z"),
                "end": now.isoformat().replace("+00:00", "Z"),
            },
            "limit": effective_limit,
            "notices": build_meta_notices(limit_notice),
            "hints": ["Amplia el rango `since` si queres capturar mas actividad historica."] if not items else [],
            "query": query,
        },
    }


@app.get("/api/v1/logs/search")
async def search_logs(
    since: str = Query(DEFAULT_RANGE),
    limit: int = Query(DEFAULT_LIMIT),
    service: str | None = Query(None),
    host: str | None = Query(None),
    level: str | None = Query(None),
) -> dict[str, Any]:
    window = parse_duration(since)
    effective_limit, limit_notice = clamp_limit(limit)
    service, service_notice = resolve_allowed("service", service, ALLOWED_SERVICES)
    host, host_notice = resolve_allowed("host", host, ALLOWED_HOSTS)
    level, level_notice = resolve_allowed("level", level, ALLOWED_LEVELS, aliases=LEVEL_ALIASES)

    end = datetime.now(tz=timezone.utc)
    start = end - window
    query = build_matchers(service, host, level)
    payload = await loki_get(
        "/loki/api/v1/query_range",
        {
            "query": query,
            "start": format_ns(start),
            "end": format_ns(end),
            "limit": effective_limit,
            "direction": "backward",
        },
    )
    items = map_stream_result(payload, effective_limit)

    return {
        "data": items,
        "meta": {
            "count": len(items),
            "filters": {
                "service": service,
                "host": host,
                "level": level,
            },
            "range": {
                "since": since,
                "start": start.isoformat().replace("+00:00", "Z"),
                "end": end.isoformat().replace("+00:00", "Z"),
            },
            "limit": effective_limit,
            "notices": build_meta_notices(limit_notice, service_notice, host_notice, level_notice),
            "hints": build_empty_hints(service=service, host=host, level=level) if not items else [],
            "query": query,
        },
    }
