# messaging-service

[![Cobertura de tests](https://github.com/tds-gx-2s2026/messaging-service/raw/badges/coverage.svg)](https://github.com/tds-gx-2s2026/messaging-service/actions/workflows/ci.yml)

Mensajes directos de UdeSA-X: conversaciones, historial, estado de lectura y entrega en tiempo real por WebSocket.

- Decisiones: [ADR 0008](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/adr/0008-mensajes-directos-en-servicio-propio-con-websockets.md)
- Contrato: [spec #135](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/135-mensajes-directos.md)
- Para la app: [guía del WebSocket](docs/websocket-mobile.md)

Las reglas para trabajar en el repo están en [AGENTS.md](AGENTS.md).

## Levantarlo

Requiere Python 3.11 y Docker.

```bash
cp .env.example .env
docker compose up -d --wait
python3.11 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --port 8010 --ws-ping-interval 20 --ws-ping-timeout 20
```

Corré una sola instancia con un solo worker: las conexiones viven en memoria. Los pings de uvicorn detectan conexiones muertas y mantienen viva la conexión en el ALB, cuyo timeout de inactividad es de 60 segundos, así que el intervalo tiene que quedar por debajo de eso.

## Variables de entorno

| Variable | Default | Uso |
|---|---|---|
| `DATABASE_URL` | requerida | PostgreSQL del servicio |
| `IDENTITY_SERVICE_URL` | `http://localhost:8080` | Valida sesiones, preferencias y usernames |
| `SOCIAL_SERVICE_URL` | `http://localhost:8000` | Follow mutuo y bloqueos |
| `NOTIFICATION_SERVICE_URL` | vacío | Destino del outbox. Vacío: los pushes esperan sin enviarse |
| `INTERNAL_API_KEY` | vacío | Rutas `/internal`, propias y de otros servicios |
| `WS_REVALIDATE_SECONDS` | `60` | Cada cuánto se revalida la sesión de una conexión abierta |
| `WS_MAX_CONNECTIONS_PER_USER` | `5` | Pasado el tope, se cierra la conexión más vieja |

## Observabilidad

Con `OTEL_ENABLED=true`, el servicio continúa el trace del Gateway en HTTP y en el handshake
WebSocket. Instrumenta PostgreSQL vía SQLAlchemy y las llamadas httpx a Identity, Social y
Notification con W3C TraceContext (sin baggage). Cada evento del outbox tiene un span propio.
`/health` queda excluido. El cierre de los SDKs tiene un tope total de 5 s.

Los logs JSON de stdout y OTLP incluyen `trace_id` y `span_id` cuando hay un span activo,
la plantilla sin interpolar y, cuando corresponde, `error_type` y `error_code`. Se excluyen
headers, bodies, SQL, argumentos, textos de excepciones y contenido de mensajes.

| Métrica | Etiquetas y alcance |
|---|---|
| `http.server.requests` | `http.request.method`, `http.route` (ruta plantilla), `http.response.status_code`. Incluye el handshake WebSocket y su status HTTP (`101` si se abre). |
| `http.server.request.duration` | Las mismas etiquetas. Histograma en segundos de requests HTTP, sin WebSocket. |
| `messaging.websocket.connections` | Sin etiquetas. Conexiones abiertas en el proceso. |
| `messaging.push_outbox.dispatches` | Etiqueta `outcome` con `sent` si Notification aceptó el envío, `retry` si se programa un reintento o `failed` si se descarta el evento o falla el despacho con un error inesperado. |

| Variable | Default / uso |
|---|---|
| `OTEL_ENABLED` | `false` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Base HTTPS de Grafana, sin credenciales, query ni fragmento. Se agrega `/v1/{traces,metrics,logs}`. |
| `OTEL_EXPORTER_OTLP_AUTHORIZATION` | `Basic <base64>` |
| `OTEL_TRACES_SAMPLER_ARG` | `1`. Ratio raíz entre 0 y 1. Respeta el muestreo del padre. |
| `OTEL_DEPLOYMENT_ENVIRONMENT` | `production` |
| `APP_VERSION` | `unknown`. En EKS toma el SHA de la label del pod. |

El deploy toma la variable de GitHub `OTEL_ENABLED` y los Secrets `GRAFANA_OTLP_ENDPOINT`
y `GRAFANA_OTLP_AUTHORIZATION`. Si se habilita con configuración inválida, el servicio falla
al arrancar con un error sin valores. [ADR 0009](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/adr/0009-observabilidad-en-grafana-cloud.md).

## Tests

Los unitarios no necesitan nada externo. Los de integración usan `TEST_DATABASE_URL` y **borran esa base** al empezar.

```bash
.venv/bin/ruff check app tests alembic
.venv/bin/ruff format --check app tests alembic
.venv/bin/pytest tests/unit
.venv/bin/pytest tests --cov=app --cov-fail-under=85
```

## CI

`.github/workflows/ci.yml` corre en cada PR y en cada push a `main`:

- **lint**: `ruff check` y `ruff format --check`.
- **tests**: toda la suite contra un PostgreSQL de servicio del job, con gate de 85% de
  cobertura. El gate se mide sobre unitarios **e** integración porque la mayor parte de la
  lógica (seq, outbox, WebSocket) se prueba contra la base real; identity, social y
  notification se reemplazan por fakes, así que no hace falta levantar otros servicios.
- **docker**: construye la imagen productiva y verifica que arranque y responda `/health`.

## Despliegue en Kubernetes

`.github/workflows/deploy.yml` despliega en EKS (namespace `tds-group-2`) el mismo commit
cuando CI termina bien en un push a `main`, igual que social-service y notification-service:

- **Imagen**: `Dockerfile` multi-stage, usuario no root `10001`, un solo worker de uvicorn y
  pings de WebSocket cada 20 s. Se publica en ECR como
  `<cuenta>.dkr.ecr.us-east-2.amazonaws.com/tds-group-2/messaging-service:<sha>`.
- **Manifiestos** (`k8s/`): ConfigMap, Secret (renderizado con `envsubst` desde GitHub
  Secrets, nunca commiteado), Deployment y Service `messaging-service:8000`.
- **Una réplica con `strategy: Recreate`**: las conexiones viven en memoria (ADR 0008). Un
  deploy corta los WebSockets abiertos y la app reconecta sola.
- **Migraciones**: el initContainer `migrate` corre `alembic upgrade head` con la misma imagen
  antes de levantar la app. Si falla, se ve con
  `kubectl logs <pod> -c migrate -n tds-group-2`.
- **Rollback**: Actions → Deploy → Run workflow con el SHA completo de un commit anterior.
  Redespliega esa imagen sin correr migraciones.

### Infraestructura

Todo esto ya está creado; queda como referencia para rotar credenciales o recrear el entorno.

1. **Base en RDS**: `messaging_db` en `tds-group-2-db`, con el rol `messaging_owner` como dueño
   (mismo esquema que `social_owner`: sin superusuario, sin crear bases ni roles, límite de 30
   conexiones y `CONNECT` revocado a `PUBLIC`). La crea el workflow "RDS - preparar bases"
   de udesa-x con el secret `MESSAGING_DB_PASSWORD`
   ([spec #254](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/254-migracion-rds.md)).
   Si el rol todavía no existe, la migración falla con `password authentication failed for user
   "messaging_owner"`, igual que con una contraseña equivocada.
2. **Repositorio ECR** `tds-group-2/messaging-service`. El rol de OIDC de GitHub Actions ya
   permite todos los repos de la organización desde `main`.
3. **GitHub Secrets** del repo, iguales a los de social-service salvo la base:
   `AWS_ROLE_ARN`, `AWS_REGION`, `AWS_ACCOUNT_ID`, `EKS_CLUSTER_NAME`, `INTERNAL_API_KEY`
   (el mismo de los otros servicios) y `DATABASE_URL`, con la misma contraseña que
   `MESSAGING_DB_PASSWORD` de udesa-x. El Secret de Kubernetes se genera en cada deploy, así que
   después de cambiar uno de estos secrets hay que correr Deploy a mano:

   ```text
   postgresql://messaging_owner:<contraseña>@tds-group-2-db.cze2woweg3po.us-east-2.rds.amazonaws.com:5432/messaging_db?sslmode=verify-full&sslrootcert=/app/certs/rds-us-east-2-bundle.pem
   ```

   La imagen trae las CA de RDS de us-east-2 en `/app/certs/rds-us-east-2-bundle.pem`
   (`config/rds/` en el repo); `tests/unit/test_rds_ca_bundle.py` falla si deja de incluir la
   CA vigente de la instancia.
4. Que el Gateway y identity apunten a `http://messaging-service:8000` (`MESSAGING_SERVICE_URL`):
   el Gateway para las rutas de la app e identity para el aviso de baja.

## Estado

Desplegado en EKS desde el 16/11/2026, con la migración `0001_initial` aplicada en RDS. Lo que
necesita de los otros repos (rutas en el Gateway, relación en social, preferencias y aviso de baja
en identity, push en notification y las pantallas de la app) está en `main`, y la app ya chatea
contra producción ([spec #135](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/135-mensajes-directos.md#estado-de-las-dependencias)).

Falta probar el WebSocket detrás del ALB y el push en un build de Android contra EKS. Hasta
[#81](https://github.com/tds-gx-2s2026/udesa-x/issues/81), identity responde siempre `allowDmsFromAnyone: false`, así que solo
se puede escribir con follow mutuo.
