#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request


def get_json(url: str, params: dict[str, str]) -> dict:
    query = urllib.parse.urlencode({key: value for key, value in params.items() if value != ""})
    request_url = f"{url}?{query}" if query else url
    request = urllib.request.Request(request_url, method="GET")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    api_url = os.getenv("LOKI_GUARDED_API_URL", "http://localhost:8081").rstrip("/")
    since = os.getenv("VALIDATE_SINCE", "15m")
    limit = os.getenv("VALIDATE_LIMIT", "5")
    service = os.getenv("VALIDATE_SERVICE", "")
    host = os.getenv("VALIDATE_HOST", "")
    level = os.getenv("VALIDATE_LEVEL", "")

    health = get_json(f"{api_url}/health", {})
    search = get_json(
        f"{api_url}/api/v1/logs/search",
        {
            "since": since,
            "limit": limit,
            "service": service,
            "host": host,
            "level": level,
        },
    )

    print(
        json.dumps(
            {
                "status": "ok",
                "health_status": health.get("status"),
                "upstream_status": (health.get("upstream") or {}).get("status_code"),
                "labels": health.get("labels"),
                "job": health.get("job"),
                "restrictions": health.get("restrictions"),
                "query": (search.get("meta") or {}).get("query"),
                "result_count": (search.get("meta") or {}).get("count"),
                "first_result": (search.get("data") or [None])[0],
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        raise SystemExit(f"API validation failed: {exc}") from exc
