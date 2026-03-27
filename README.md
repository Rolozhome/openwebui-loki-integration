# Open WebUI Loki Integration

Repo minimo y portable para integrar un Open WebUI existente con un Loki existente mediante una API intermedia read-only y una tool instalable.

Incluye solamente:

- `api/`: API FastAPI que expone endpoints guardados sobre Loki.
- `open-webui-tool/`: tool de Open WebUI para consumir esa API.
- `scripts/`: instalacion de la tool y validaciones basicas.
- `compose.yaml` + `.env.example`: forma simple de correr la API en Docker.

No incluye laboratorio local, generadores de logs, Promtail, Grafana, Prometheus, Ollama ni evaluadores del repo original.

## Estructura

```text
.
|-- api/
|   |-- app.py
|   |-- Dockerfile
|   `-- requirements.txt
|-- open-webui-tool/
|   `-- loki_guarded_logs.py
|-- scripts/
|   |-- install_openwebui_tool.py
|   |-- smoke_test_openwebui_tool.py
|   `-- validate_api.py
|-- .env.example
|-- .gitignore
|-- compose.yaml
`-- README.md
```

## Como funciona

1. Open WebUI llama a la tool `Loki Guarded Logs`.
2. La tool habla con la API intermedia, no con Loki directo.
3. La API aplica guardrails simples: rango maximo, limites de resultados y allowlists opcionales.
4. La API consulta Loki real y devuelve datos estructurados para que el modelo responda con grounding.

## 1) Deploy de la API

### Opcion recomendada: Docker Compose

```bash
cp .env.example .env
docker compose up -d
```

La API queda expuesta en `http://localhost:8081`.

### Opcion alternativa: correr en Python local

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r api/requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8081 --app-dir api
```

## 2) Configuracion contra Loki real

Edita `.env` y ajusta lo minimo necesario:

```dotenv
LOKI_BASE_URL=https://tu-loki-real.example.com
LOKI_JOB=
ALLOWED_SERVICES=
ALLOWED_HOSTS=
ALLOWED_LEVELS=info,warn,error
LOKI_AUTH_TYPE=none
LOKI_TENANT_ID=
```

Notas importantes:

- `LOKI_BASE_URL`: URL base del Loki existente.
- `LOKI_JOB`: si lo completas, la API fuerza ese label `job=` en todas las queries; si lo dejas vacio, no lo agrega.
- `ALLOWED_SERVICES`, `ALLOWED_HOSTS`: si quedan vacios, no se restringen esos filtros.
- `ALLOWED_LEVELS`: por defecto permite `info,warn,error`; si tus logs usan otros valores, cambialo o dejalo vacio para no restringir.
- `MAX_RANGE_HOURS`, `MAX_LIMIT`, `MAX_TOP_LIMIT`: controlan el blast radius de las consultas.

### Si Loki requiere autenticacion

- `LOKI_AUTH_TYPE=bearer` + `LOKI_BEARER_TOKEN=...`
- `LOKI_AUTH_TYPE=api_key` + `LOKI_API_KEY=...`
- `LOKI_AUTH_TYPE=basic` + `LOKI_BASIC_USERNAME=...` + `LOKI_BASIC_PASSWORD=...`
- `LOKI_TENANT_ID`: util para entornos multi-tenant tipo Grafana Cloud (`X-Scope-OrgID` por defecto)

## 3) Validar la API

Con la API levantada:

```bash
python3 scripts/validate_api.py
```

Si queres filtrar la validacion:

```bash
VALIDATE_SERVICE=payments \
VALIDATE_LEVEL=error \
python3 scripts/validate_api.py
```

Chequeos esperados:

- `status: ok`
- `health_status: ok`
- `upstream_status: 200`
- `result_count` mayor o igual a `0`

## 4) Instalar la tool en un Open WebUI existente

Primero asegurate de que Open WebUI pueda alcanzar la API.

Importante: la tool toma estos valores desde sus `valves` en Open WebUI. Las variables `LOKI_GUARDED_TOOL_*` sirven como fallback si tu despliegue de Open WebUI tambien inyecta esas env vars en runtime.

### Si Open WebUI corre en Docker en la misma maquina

Usa por defecto:

```dotenv
LOKI_GUARDED_TOOL_API_BASE_URL=http://host.docker.internal:8081
```

En Linux, si tu runtime no resuelve `host.docker.internal`, usa el hostname/IP accesible desde el contenedor de Open WebUI.

### Si Open WebUI corre fuera de Docker

Usa algo como:

```dotenv
LOKI_GUARDED_TOOL_API_BASE_URL=http://localhost:8081
```

### Instalacion

```bash
OPEN_WEBUI_URL=http://localhost:3000 \
OPEN_WEBUI_ADMIN_EMAIL=admin@example.com \
OPEN_WEBUI_ADMIN_PASSWORD=change-me \
python3 scripts/install_openwebui_tool.py
```

El script crea o actualiza la tool `loki_guarded_logs` y verifica que el contenido instalado tenga los valves esperados.

## 5) Validar la tool en Open WebUI

Con una tool ya instalada y un modelo disponible:

```bash
OPEN_WEBUI_URL=http://localhost:3000 \
OPEN_WEBUI_ADMIN_EMAIL=admin@example.com \
OPEN_WEBUI_ADMIN_PASSWORD=change-me \
OPEN_WEBUI_MODEL_ID=tu-modelo \
python3 scripts/smoke_test_openwebui_tool.py
```

Se considera bien si devuelve:

- `status: ok`
- `tool_used: true`
- `response_preview` no vacio

## Endpoints expuestos por la API

- `GET /health`
- `GET /api/v1/errors`
- `GET /api/v1/error-services`
- `GET /api/v1/logs/search`

La API NO expone LogQL arbitrario ni escritura sobre Loki.

## Archivos clave

- `api/app.py`: guardrails, auth hacia Loki, endpoints y transformacion de respuestas.
- `open-webui-tool/loki_guarded_logs.py`: tool instalable en Open WebUI.
- `scripts/install_openwebui_tool.py`: alta/actualizacion automatizada de la tool.
- `scripts/validate_api.py`: chequeo simple de conectividad y consulta.
- `scripts/smoke_test_openwebui_tool.py`: validacion end-to-end con Open WebUI.

## Antes de publicarlo

- define valores reales y conservadores para `ALLOWED_*`
- valida si tu Loki usa `service`, `host` y `level` como labels; si no, adapta el matcher o la documentacion
- cambia defaults inseguros de ejemplo (`change-me`) aunque no se versionan secretos reales
- considera agregar auth delante de esta API si la vas a exponer fuera de una red privada
