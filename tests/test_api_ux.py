from __future__ import annotations

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
API_DIR = ROOT / "api"
TOOL_DIR = ROOT / "open-webui-tool"

if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))


def load_api_module(**env: str):
    with patch.dict(os.environ, env, clear=False):
        sys.modules.pop("app", None)
        module = importlib.import_module("app")
        return importlib.reload(module)


def load_tool_module():
    sys.modules.pop("loki_guarded_logs", None)
    module = importlib.import_module("loki_guarded_logs")
    return importlib.reload(module)


class ApiUxTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_logs_normalizes_level_and_service_and_clamps_limit(self) -> None:
        module = load_api_module(
            ALLOWED_SERVICES="Payments,Orders",
            ALLOWED_LEVELS="DEBUG,ERROR,INFO,WARN",
            MAX_LIMIT="100",
        )

        fake_payload = {"data": {"result": []}}
        with patch.object(module, "loki_get", new=AsyncMock(return_value=fake_payload)):
            result = await module.search_logs(since="15m", limit=999, service=" payments ", host=None, level="error")

        self.assertEqual(result["meta"]["limit"], 100)
        self.assertEqual(result["meta"]["filters"]["service"], "Payments")
        self.assertEqual(result["meta"]["filters"]["level"], "ERROR")
        self.assertIn('app="Payments"', result["meta"]["query"])
        self.assertIn('level="ERROR"', result["meta"]["query"])

        notices = result["meta"]["notices"]
        self.assertEqual(len(notices), 3)
        self.assertEqual(notices[0]["reason"], "clamped_to_max")
        self.assertEqual(notices[1]["reason"], "case_insensitive_match")
        self.assertEqual(notices[2]["reason"], "alias_match")
        self.assertTrue(result["meta"]["hints"])

    async def test_top_error_services_clamps_top_limit(self) -> None:
        module = load_api_module(MAX_TOP_LIMIT="3")

        fake_payload = {
            "data": {
                "result": [
                    {"metric": {module.LOKI_SERVICE_LABEL: "payments"}, "value": [0, "7"]},
                    {"metric": {module.LOKI_SERVICE_LABEL: "orders"}, "value": [0, "4"]},
                ]
            }
        }
        with patch.object(module, "loki_get", new=AsyncMock(return_value=fake_payload)):
            result = await module.top_error_services(since="15m", limit=50)

        self.assertEqual(result["meta"]["limit"], 3)
        self.assertEqual(result["data"][0]["service"], "payments")
        self.assertIn("topk(3", result["meta"]["query"])
        self.assertEqual(result["meta"]["notices"][0]["reason"], "clamped_to_max")

    async def test_map_stream_result_uses_effective_host_fallback(self) -> None:
        module = load_api_module(LOKI_HOST_LABEL="host", LOKI_HOST_FALLBACK_LABELS="host,hostname,node")

        payload = {
            "data": {
                "result": [
                    {
                        "stream": {
                            module.LOKI_SERVICE_LABEL: "BL.BusGateway",
                            "node": "sac-rabbit901",
                            module.LOKI_LEVEL_LABEL: "ERROR",
                        },
                        "values": [["1710000000000000000", 'level=ERROR msg="gateway failed"']],
                    }
                ]
            }
        }

        result = module.map_stream_result(payload, 10)

        self.assertEqual(result[0]["host"], "sac-rabbit901")
        self.assertEqual(result[0]["host_label"], "node")
        self.assertEqual(result[0]["service"], "BL.BusGateway")


class ToolUxTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_logs_empty_result_includes_actionable_summary(self) -> None:
        module = load_tool_module()
        tools = module.Tools()

        payload = {
            "data": [],
            "meta": {
                "range": {"since": "15m"},
                "hints": [
                    "Amplia el rango `since` si esperabas actividad reciente.",
                    "Proba sin `service` si no estas seguro del nombre exacto del servicio.",
                ],
            },
        }
        with patch.object(tools, "_request", new=AsyncMock(return_value=payload)):
            result = await tools.search_logs(service="payments")

        self.assertTrue(result["ok"])
        self.assertIn("No aparecieron logs con esos filtros.", result["summary"])
        self.assertIn("Amplia el rango", result["summary"])
        self.assertEqual(result["data"], [])

    async def test_error_result_exposes_retry_hint(self) -> None:
        module = load_tool_module()
        tools = module.Tools()

        payload = {
            "ok": False,
            "error_type": "invalid_filter",
            "message": "service debe ser uno de los valores permitidos",
            "detail": {
                "field": "service",
                "value": "PAYMENTS",
                "allowed": ["payments", "orders"],
            },
        }

        result = tools._build_error_result("search_logs", payload)

        self.assertEqual(result["operation"], "search_logs")
        self.assertIn("payments", result["hint"])

    async def test_top_error_services_summary_is_executive(self) -> None:
        module = load_tool_module()
        tools = module.Tools()

        payload = {
            "data": [
                {"service": "Fex.ApiWS510", "error_count": 12},
                {"service": "BL.BusGateway", "error_count": 8},
                {"service": "Variables.BusGateway", "error_count": 4},
            ],
            "meta": {"range": {"since": "15m"}},
        }
        with patch.object(tools, "_request", new=AsyncMock(return_value=payload)):
            result = await tools.top_error_services(since="15m", limit=3)

        self.assertTrue(result["ok"])
        self.assertIn("Resumen ejecutivo 15m", result["summary"])
        self.assertIn("Fex.ApiWS510 (12 errores)", result["summary"])
        self.assertNotIn("timestamp=", result["summary"])

    async def test_search_logs_summary_groups_by_service_and_effective_host(self) -> None:
        module = load_tool_module()
        tools = module.Tools()

        payload = {
            "data": [
                {
                    "service": "BL.BusGateway",
                    "host": "sac-rabbit901",
                    "host_label": "node",
                    "line": 'level=ERROR msg="raw line should not dominate"',
                    "parsed": {"msg": "gateway timeout on queue sync"},
                },
                {
                    "service": "BL.BusGateway",
                    "host": "sac-rabbit901",
                    "host_label": "node",
                    "line": 'level=ERROR msg="another raw line"',
                    "parsed": {"msg": "gateway timeout retry"},
                },
            ],
            "meta": {
                "filters": {"service": "BL.BusGateway", "host": "sac-rabbit901", "level": None},
                "range": {"since": "15m"},
            },
        }
        with patch.object(tools, "_request", new=AsyncMock(return_value=payload)):
            result = await tools.search_logs(service="BL.BusGateway", host="sac-rabbit901")

        self.assertTrue(result["ok"])
        self.assertIn("Predomina BL.BusGateway", result["summary"])
        self.assertIn("host mas activo es sac-rabbit901", result["summary"])
        self.assertIn("gateway timeout on queue sync", result["summary"])


if __name__ == "__main__":
    unittest.main()
