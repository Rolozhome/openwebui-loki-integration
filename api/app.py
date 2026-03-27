from __future__ import annotations

import os
import re
import shlex
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, cast

import httpx
from fastapi import FastAPI, HTTPException, Query


app = FastAPI(title="Loki Guarded API", version="0.2.0")

LOKI_BASE_URL = os.getenv("LOKI_BASE_URL", "http://localhost:3100").rstrip("/")
LOKI_JOB = os.getenv("LOKI_JOB", "").strip()
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "10"))
MAX_RANGE_HOURS = int(os.getenv("MAX_RANGE_HOURS", "24"))
DEFAULT_RANGE = os.getenv("DEFAULT_RANGE", "15m")
MAX_LIMIT = int(os.getenv("MAX_LIMIT", "100"))
DEFAULT_LIMIT = int(os.getenv("DEFAULT_LIMIT", "20"))
MAX_TOP_LIMIT = int(os.getenv("MAX_TOP_LIMIT", "10"))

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
ALLOWED_LEVELS = tuple(item.strip() for item in os.getenv("ALLOWED_LEVELS", "info,warn,error").split(",") if item.strip())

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


def validate_allowed(name: str, value: str | None, allowed: tuple[str, ...]) -> str | None:
    if value is None or not allowed:
        return value
    if value not in allowed:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "invalid_filter",
                "message": f"{name} debe ser uno de los valores permitidos",
                "field": name,
                "value": value,
                "allowed": list(allowed),
            },
        )
    return value


def clamp_limit(limit: int, *, max_limit: int = MAX_LIMIT) -> int:
    if limit < 1 or limit > max_limit:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "invalid_limit",
                "message": f"limit debe estar entre 1 y {max_limit}",
                "value": limit,
            },
        )
    return limit


def quote_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_matchers(service: str | None, host: str | None, level: str | None) -> str:
    matchers: list[str] = []
    if LOKI_JOB:
        matchers.append(f'job="{quote_label_value(LOKI_JOB)}"')
    if service:
        matchers.append(f'service="{quote_label_value(service)}"')
    if host:
        matchers.append(f'host="{quote_label_value(host)}"')
    if level:
        matchers.append(f'level="{quote_label_value(level)}"')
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
            entries.append(
                {
                    "timestamp": timestamp.isoformat().replace("+00:00", "Z"),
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
        "job": LOKI_JOB or None,
        "restrictions": {
            "allowed_services": list(ALLOWED_SERVICES),
            "allowed_hosts": list(ALLOWED_HOSTS),
            "allowed_levels": list(ALLOWED_LEVELS),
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
    effective_limit = clamp_limit(limit)
    service = validate_allowed("service", service, ALLOWED_SERVICES)
    host = validate_allowed("host", host, ALLOWED_HOSTS)
    level = "error"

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
            "query": query,
        },
    }


@app.get("/api/v1/error-services")
async def top_error_services(
    since: str = Query(DEFAULT_RANGE),
    limit: int = Query(5),
) -> dict[str, Any]:
    window = parse_duration(since)
    effective_limit = clamp_limit(limit, max_limit=MAX_TOP_LIMIT)
    query = (
        f"topk({effective_limit}, sum by (service) "
        f"(count_over_time({build_matchers(None, None, 'error')}[{since}])))"
    )
    payload = await loki_get("/loki/api/v1/query", {"query": query})

    items = []
    for item in payload.get("data", {}).get("result", []):
        service = item.get("metric", {}).get("service", "unknown")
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
    effective_limit = clamp_limit(limit)
    service = validate_allowed("service", service, ALLOWED_SERVICES)
    host = validate_allowed("host", host, ALLOWED_HOSTS)
    level = validate_allowed("level", level, ALLOWED_LEVELS)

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
            "query": query,
        },
    }
