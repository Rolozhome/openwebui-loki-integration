# Open WebUI Loki Integration

Repo minimo y portable para integrar un Open WebUI existente con un Loki existente mediante una API intermedia read-only y una tool instalable.

Incluye solamente:

- `api/`: API FastAPI que expone endpoints guardados sobre Loki.
- `open-webui-tool/`: tool de Open WebUI para consumir esa API.
- `scripts/`: instalacion de la tool y validaciones basicas.
- `prompts/`: prompt sugerido para Open WebUI y para la suite de evaluacion real.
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
|-- prompts/
|   `-- openwebui-loki-real-system-prompt.md
|-- scripts/
|   |-- evaluate_openwebui_tool.py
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
3. La API aplica guardrails simples: rango maximo, limites de resultados con clamp, mapeo portable de labels y allowlists opcionales.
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
LOKI_BASE_URL=http://172.16.7.73:3101
LOKI_SERVICE_LABEL=app
LOKI_HOST_LABEL=host
LOKI_LEVEL_LABEL=level
LOKI_JOB_LABEL=job
LOKI_JOB=
ALLOWED_SERVICES=
ALLOWED_HOSTS=
ALLOWED_LEVELS=DEBUG,ERROR,FATAL,INFO,WARN,info
ERROR_LEVELS=ERROR,FATAL,error,fatal
LOKI_AUTH_TYPE=none
LOKI_TENANT_ID=
```

Notas importantes:

- `LOKI_BASE_URL`: URL base del Loki existente. Para el entorno real validado en este repo: `http://172.16.7.73:3101`.
- `LOKI_SERVICE_LABEL`: label real que representa el servicio. En este Loki es `app`, pero la API sigue exponiendo el filtro portable `service`.
- `LOKI_HOST_LABEL`, `LOKI_LEVEL_LABEL`: labels reales usados por Loki para `host` y `level`.
- `LOKI_JOB`: es realmente opcional. Si queda vacio, la API no agrega matcher de job. Si algun otro entorno lo necesita, se usa junto con `LOKI_JOB_LABEL`.
- `ALLOWED_SERVICES`, `ALLOWED_HOSTS`: si quedan vacios, no se restringen esos filtros. Si tienen valores, la API intenta resolver `service`/`host` en forma case-insensitive y conserva el valor canonico configurado.
- `ALLOWED_LEVELS`: usa valores del label `level`. La API normaliza aliases comunes (`error`, `err`, `warning`, `critical`) al valor permitido mas razonable y tambien intenta matching case-insensitive cuando no hay ambiguedad.
- `ERROR_LEVELS`: niveles que la API considera errores para `/api/v1/errors` y `/api/v1/error-services`. En este Loki conviene incluir `ERROR,FATAL,error,fatal`.
- `MAX_RANGE_HOURS`, `MAX_LIMIT`, `MAX_TOP_LIMIT`: controlan el blast radius de las consultas. Si `limit` o `top limit` superan el maximo, la API hace clamp en vez de rechazar la consulta y expone el ajuste en `meta.notices`.

### Labels observados en el Loki real del usuario

Con la evidencia disponible, este Loki expone labels como:

- `app`, `cluster`, `compose_project`, `compose_service`, `env`, `filename`
- `host`, `hostname`, `level`, `node`, `source`
- `swarm_service`, `swarm_stack`

Y ademas:

- `job` no existe
- `service` no existe
- `host` existe con valores como `it-devops901.nosis.interno`, `sac-rabbit801.nosis.interno`, `sac-rabbit901`
- `level` existe con valores como `DEBUG`, `ERROR`, `FATAL`, `INFO`, `WARN`, `info`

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
VALIDATE_LEVEL=ERROR \
python3 scripts/validate_api.py
```

Chequeos esperados:

- `status: ok`
- `health_status: ok`
- `upstream_status: 200`
- `labels.service: app`
- `job.enabled: false` si no usas ese label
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

### Prompt recomendado para mejor UX

El repo incluye `prompts/openwebui-loki-real-system-prompt.md` para orientar mejor al modelo en el entorno real observado:

- prioriza resumen ejecutivo antes del ranking o detalle
- cae en fallback por servicio/host si no aparece un endpoint exacto
- evita volcar lineas crudas salvo pedido explicito
- usa el `host` efectivo resuelto por la API aunque venga por `hostname` o `node`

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

El smoke test usa por defecto el prompt de `prompts/openwebui-loki-real-system-prompt.md` si existe.

## 6) Correr la suite de evaluacion real

Para una iteracion enfocada en el comportamiento observado en dev:

```bash
OPEN_WEBUI_URL=http://localhost:3000 \
OPEN_WEBUI_ADMIN_EMAIL=admin@example.com \
OPEN_WEBUI_ADMIN_PASSWORD=change-me \
OPEN_WEBUI_MODEL_ID=tu-modelo \
LOKI_GUARDED_API_URL=http://localhost:8081 \
python3 scripts/evaluate_openwebui_tool.py
```

La suite consulta primero la API real para construir expectativas del momento y despues evalua Open WebUI con 4 casos:

- top por servicio con resumen ejecutivo
- consulta por servicio + host
- fallback cuando no aparece un endpoint exacto
- manejo de host efectivo (`host` / `hostname` / `node`)

El resultado se guarda en `artifacts/evals/*.json`.

## Endpoints expuestos por la API

- `GET /health`
- `GET /api/v1/errors`
- `GET /api/v1/error-services`
- `GET /api/v1/logs/search`

La API NO expone LogQL arbitrario ni escritura sobre Loki. El contrato externo sigue usando `service`, `host` y `level`, pero internamente puede mapear `service` al label real configurado (por ejemplo `app`). Ademas, las respuestas ahora pueden incluir `meta.notices` cuando la API normaliza filtros o hace clamp de limites, `meta.hints` cuando no hay datos para ayudar al modelo a reintentar mejor, y `host` resuelto de forma efectiva aunque el label principal falte y aparezca en `hostname` o `node`.

## Archivos clave

- `api/app.py`: guardrails, auth hacia Loki, mapeo portable de labels y transformacion de respuestas.
- `open-webui-tool/loki_guarded_logs.py`: tool instalable en Open WebUI.
- `prompts/openwebui-loki-real-system-prompt.md`: prompt afinado para UX real en Open WebUI.
- `scripts/install_openwebui_tool.py`: alta/actualizacion automatizada de la tool.
- `scripts/validate_api.py`: chequeo simple de conectividad y consulta.
- `scripts/smoke_test_openwebui_tool.py`: validacion end-to-end con Open WebUI.
- `scripts/evaluate_openwebui_tool.py`: suite de evaluacion real basada en evidencia actual de la API.

## Antes de publicarlo

- define valores reales y conservadores para `ALLOWED_*`
- valida si otro Loki usa labels distintos y ajusta `LOKI_SERVICE_LABEL`, `LOKI_HOST_LABEL`, `LOKI_LEVEL_LABEL` o `LOKI_JOB_LABEL`
- cambia defaults inseguros de ejemplo (`change-me`) aunque no se versionan secretos reales
- considera agregar auth delante de esta API si la vas a exponer fuera de una red privada
