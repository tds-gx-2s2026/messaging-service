# messaging-service

Mensajes directos de UdeSA-X: conversaciones, historial, estado de lectura y entrega en tiempo real por WebSocket.

- Decisiones: [ADR 0008](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/adr/0008-mensajes-directos-en-servicio-propio-con-websockets.md)
- Contrato y lo que falta: [spec #135](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/135-mensajes-directos.md)
- Para la app: [guía del WebSocket](docs/websocket-mobile.md)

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

## Tests

Los unitarios no necesitan nada externo. Los de integración usan `TEST_DATABASE_URL` y **borran esa base** al empezar.

```bash
.venv/bin/ruff check app tests alembic
.venv/bin/ruff format --check app tests alembic
.venv/bin/pytest tests/unit
.venv/bin/pytest tests --cov=app --cov-fail-under=85
```

## Estado

Las rutas internas de social, identity y notification que usa este servicio todavía no existen ([spec #135](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/135-mensajes-directos.md#contratos-internos-que-faltan)), así que por ahora los envíos reales responden `503`. Tampoco hay CI, Dockerfile ni manifiestos de deploy.
