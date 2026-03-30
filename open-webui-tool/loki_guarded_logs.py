"""
title: Loki Guarded Logs
author: OpenCode
description: Safe Loki queries through a guarded intermediary API
required_open_webui_version: 0.8.0
version: 0.4.0
licence: MIT
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any, Literal, cast

import httpx
from pydantic import BaseModel, Field


class Tools:
    def __init__(self) -> None:
        self.valves = self.Valves()

    class Valves(BaseModel):
        api_base_url: str = Field(
            default_factory=lambda: _env_str("LOKI_GUARDED_TOOL_API_BASE_URL", "http://host.docker.internal:8081"),
            description="Base URL for the guarded Loki API.",
        )
        timeout_seconds: float = Field(
            default_factory=lambda: _env_float("LOKI_GUARDED_TOOL_TIMEOUT_SECONDS", 10.0),
            description="HTTP timeout in seconds for API requests.",
        )
        auth_type: Literal["none", "bearer", "api_key"] = Field(
            default_factory=lambda: _env_auth_type("LOKI_GUARDED_TOOL_AUTH_TYPE", "none"),
            description="Authentication mode used when calling the guarded API.",
        )
        bearer_token: str = Field(
            default_factory=lambda: _env_str("LOKI_GUARDED_TOOL_BEARER_TOKEN", ""),
            description="Bearer token sent when auth_type is 'bearer'.",
        )
        api_key: str = Field(
            default_factory=lambda: _env_str("LOKI_GUARDED_TOOL_API_KEY", ""),
            description="API key sent when auth_type is 'api_key'.",
        )
        api_key_header_name: str = Field(
            default_factory=lambda: _env_str("LOKI_GUARDED_TOOL_API_KEY_HEADER_NAME", "X-API-Key"),
            description="Header name used when auth_type is 'api_key'.",
        )
        default_since: str = Field(
            default_factory=lambda: _env_str("LOKI_GUARDED_TOOL_DEFAULT_SINCE", "15m"),
            description="Default relative time range when a tool call does not send 'since'.",
        )
        default_limit: int = Field(
            default_factory=lambda: _env_int("LOKI_GUARDED_TOOL_DEFAULT_LIMIT", 20),
            description="Default result limit when a tool call does not send 'limit'.",
        )

    async def _emit_status(self, __event_emitter__, description: str, done: bool) -> None:
        if __event_emitter__ is None:
            return
        await __event_emitter__(
            {
                "type": "status",
                "data": {
                    "description": description,
                    "done": done,
                    "hidden": False,
                },
            }
        )

    async def _request(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        base_url = self.valves.api_base_url.rstrip("/")
        clean_params = {key: value for key, value in params.items() if value is not None}
        async with httpx.AsyncClient(timeout=self.valves.timeout_seconds) as client:
            try:
                response = await client.get(
                    f"{base_url}{path}",
                    params=clean_params,
                    headers=self._build_headers(),
                )
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                detail = self._extract_error_detail(exc.response)
                return {
                    "ok": False,
                    "error_type": detail.get("error", "http_error"),
                    "status_code": exc.response.status_code,
                    "message": detail.get("message", exc.response.text),
                    "detail": detail,
                }
            except httpx.HTTPError as exc:
                return {
                    "ok": False,
                    "error_type": "network_error",
                    "status_code": None,
                    "message": str(exc),
                    "detail": {"error": "network_error", "message": str(exc)},
                }

    def _extract_error_detail(self, response: Any) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            return {
                "error": "http_error",
                "message": response.text,
            }

        detail = payload.get("detail")
        if isinstance(detail, dict):
            return detail
        if isinstance(detail, str):
            return {
                "error": "http_error",
                "message": detail,
            }
        return payload if isinstance(payload, dict) else {
            "error": "http_error",
            "message": response.text,
        }

    def _build_result(self, operation: str, summary: str, meta: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "ok": True,
            "operation": operation,
            "summary": summary,
            "meta": meta,
            "data": items,
        }

    def _build_error_result(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        detail = payload.get("detail", {})
        hint = self._build_error_hint(payload)
        return {
            "ok": False,
            "operation": operation,
            "error_type": payload.get("error_type", "tool_error"),
            "status_code": payload.get("status_code"),
            "message": payload.get("message", "Tool request failed."),
            "field": detail.get("field"),
            "value": detail.get("value"),
            "allowed": detail.get("allowed"),
            "candidates": detail.get("candidates"),
            "hint": hint,
            "detail": detail,
        }

    def _build_empty_summary(self, operation: str, meta: dict[str, Any], fallback: str) -> str:
        hints = meta.get("hints") or []
        if hints:
            return f"{fallback} { ' '.join(hints) }"
        return fallback

    def _truncate(self, value: str | None, *, max_length: int = 140) -> str | None:
        if value is None:
            return None
        clean = " ".join(value.split())
        if len(clean) <= max_length:
            return clean
        return clean[: max_length - 3].rstrip() + "..."

    def _entry_message(self, item: dict[str, Any]) -> str | None:
        parsed = item.get("parsed") or {}
        message = parsed.get("msg") or parsed.get("message") or item.get("line")
        return self._truncate(message)

    def _entry_host(self, item: dict[str, Any]) -> str:
        return item.get("host") or "host-desconocido"

    def _entry_service(self, item: dict[str, Any]) -> str:
        return item.get("service") or "servicio-desconocido"

    def _build_top_services_summary(self, items: list[dict[str, Any]], since_value: str) -> str:
        highlights = "; ".join(
            f"{item.get('service', 'servicio-desconocido')} ({item.get('error_count', 0)} errores)" for item in items[:3]
        )
        return f"Resumen ejecutivo {since_value}: {highlights}."

    def _build_logs_summary(self, items: list[dict[str, Any]], meta: dict[str, Any], since_value: str, *, noun: str) -> str:
        filters = meta.get("filters") or {}
        service_counts = Counter(self._entry_service(item) for item in items)
        host_counts = Counter(self._entry_host(item) for item in items)
        top_service, top_service_count = service_counts.most_common(1)[0]
        top_host, top_host_count = host_counts.most_common(1)[0]

        summary = (
            f"Se encontraron {len(items)} {noun} en {meta.get('range', {}).get('since', since_value)}. "
            f"Predomina {top_service} con {top_service_count} entradas y el host mas activo es {top_host} con {top_host_count}."
        )

        scoped_bits = []
        if filters.get("service"):
            scoped_bits.append(f"service={filters['service']}")
        if filters.get("host"):
            scoped_bits.append(f"host={filters['host']}")
        if filters.get("level"):
            scoped_bits.append(f"level={filters['level']}")
        if scoped_bits:
            summary += f" Filtros efectivos: {', '.join(scoped_bits)}."

        sample = self._entry_message(items[0])
        if sample:
            summary += f" Ejemplo reciente: {sample}."
        return summary

    def _build_error_hint(self, payload: dict[str, Any]) -> str | None:
        detail = payload.get("detail", {})
        error_type = payload.get("error_type")
        if error_type in {"invalid_filter", "ambiguous_filter"}:
            allowed = detail.get("allowed") or []
            candidates = detail.get("candidates") or []
            if candidates:
                return f"Usa uno de estos valores exactos: {', '.join(candidates)}."
            if allowed:
                preview = ", ".join(str(item) for item in allowed[:10])
                return f"Proba con uno de los valores permitidos: {preview}."
        if error_type == "invalid_duration":
            return "Usa un rango relativo como 15m, 1h o 24h."
        if error_type == "network_error":
            return "Verifica conectividad entre Open WebUI y la API intermedia."
        return None

    def _build_headers(self) -> dict[str, str]:
        auth_type = self.valves.auth_type
        if auth_type == "bearer":
            token = self.valves.bearer_token.strip()
            return {"Authorization": f"Bearer {token}"} if token else {}
        if auth_type == "api_key":
            api_key = self.valves.api_key.strip()
            header_name = self.valves.api_key_header_name.strip() or "X-API-Key"
            return {header_name: api_key} if api_key else {}
        return {}

    def _resolve_since(self, since: str | None) -> str:
        return (since or "").strip() or self.valves.default_since

    def _resolve_limit(self, limit: int | None, fallback: int | None = None) -> int:
        if limit is not None:
            return limit
        if fallback is not None:
            return fallback
        return self.valves.default_limit

    async def recent_errors(
        self,
        since: str | None = None,
        limit: int | None = None,
        service: str | None = None,
        host: str | None = None,
        __event_emitter__=None,
    ) -> dict[str, Any]:
        """
        Get recent error logs from Loki through the guarded API.

        Use this when the user asks for recent failures, errors in a service,
        or recent incidents on a specific host. The API keeps `service` as a
        portable alias even if Loki stores that label as `app`.
        Prioriza resumir por servicio y host antes de volcar lineas crudas.
        """
        since_value = self._resolve_since(since)
        limit_value = self._resolve_limit(limit)
        await self._emit_status(__event_emitter__, "Consultando errores recientes en Loki...", False)
        payload = await self._request(
            "/api/v1/errors",
            {
                "since": since_value,
                "limit": limit_value,
                "service": service,
                "host": host,
            },
        )
        await self._emit_status(__event_emitter__, "Errores recientes obtenidos.", True)
        if not payload.get("ok", True):
            return self._build_error_result("recent_errors", payload)

        items = payload.get("data", [])
        meta = payload.get("meta", {})
        if not items:
            return self._build_result(
                "recent_errors",
                self._build_empty_summary(
                    "recent_errors",
                    meta,
                    "No aparecieron errores recientes con esos filtros.",
                ),
                meta,
                items,
            )
        return self._build_result(
            "recent_errors",
            self._build_logs_summary(items, meta, since_value, noun="errores recientes"),
            meta,
            items,
        )

    async def top_error_services(
        self,
        since: str | None = None,
        limit: int | None = None,
        __event_emitter__=None,
    ) -> dict[str, Any]:
        """
        Get the services with the most errors in Loki.

        Use this for ranking requests like "top services with more errors".
        The API normalizes the underlying Loki label to `service`.
        Responde mejor cuando devolves un resumen ejecutivo primero y despues el ranking corto.
        """
        since_value = self._resolve_since(since)
        limit_value = self._resolve_limit(limit, fallback=5)
        await self._emit_status(__event_emitter__, "Calculando ranking de servicios con errores...", False)
        payload = await self._request(
            "/api/v1/error-services",
            {
                "since": since_value,
                "limit": limit_value,
            },
        )
        await self._emit_status(__event_emitter__, "Ranking de servicios obtenido.", True)
        if not payload.get("ok", True):
            return self._build_error_result("top_error_services", payload)

        items = payload.get("data", [])
        meta = payload.get("meta", {})
        if not items:
            return self._build_result(
                "top_error_services",
                self._build_empty_summary(
                    "top_error_services",
                    meta,
                    "No hubo servicios con errores para ese rango.",
                ),
                meta,
                items,
            )
        return self._build_result(
            "top_error_services",
            self._build_top_services_summary(items, meta.get("range", {}).get("since", since_value)),
            meta,
            items,
        )

    async def search_logs(
        self,
        since: str | None = None,
        limit: int | None = None,
        service: str | None = None,
        host: str | None = None,
        level: str | None = None,
        __event_emitter__=None,
    ) -> dict[str, Any]:
        """
        Search logs in Loki by allowed labels only.

        Use this for filtered requests by service, host, level and time range.
        `service` is the logical service name exposed by the API.
        Never try arbitrary LogQL from the model side.
        Si el usuario pide un endpoint exacto y no aparece, explicalo breve pero igual orienta con la evidencia disponible por servicio y host.
        """
        since_value = self._resolve_since(since)
        limit_value = self._resolve_limit(limit)
        await self._emit_status(__event_emitter__, "Buscando logs filtrados en Loki...", False)
        payload = await self._request(
            "/api/v1/logs/search",
            {
                "since": since_value,
                "limit": limit_value,
                "service": service,
                "host": host,
                "level": level,
            },
        )
        await self._emit_status(__event_emitter__, "Busqueda de logs completada.", True)
        if not payload.get("ok", True):
            return self._build_error_result("search_logs", payload)

        items = payload.get("data", [])
        meta = payload.get("meta", {})
        if not items:
            return self._build_result(
                "search_logs",
                self._build_empty_summary(
                    "search_logs",
                    meta,
                    "No aparecieron logs con esos filtros.",
                ),
                meta,
                items,
            )
        return self._build_result(
            "search_logs",
            self._build_logs_summary(items, meta, since_value, noun="logs"),
            meta,
            items,
        )


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value is not None else default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _env_auth_type(name: str, default: str) -> Literal["none", "bearer", "api_key"]:
    value = _env_str(name, default).strip().lower()
    if value in {"none", "bearer", "api_key"}:
        return cast(Literal["none", "bearer", "api_key"], value)
    return "none"
