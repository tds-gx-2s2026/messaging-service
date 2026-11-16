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
4. Que el Gateway y identity apunten a `http://messaging-service:8000`: el Gateway con
   udesa-x#274 y identity con su PR de la #135 (aviso de baja).

## Estado

Desplegado en EKS desde el 16/11/2026, con la migración `0001_initial` aplicada en RDS. Para
usarlo de punta a punta faltan PRs de la #135 en otros repos
([spec #135](https://github.com/tds-gx-2s2026/udesa-x/blob/main/docs/specs/135-mensajes-directos.md#estado-de-las-dependencias)):

| Pieza | Dónde | Mientras no se despliega |
|---|---|---|
| Rutas REST y WebSocket en el Gateway | udesa-x#274 | La app recibe `404` |
| `GET /internal/users/:a/relationship/:b` | social-service, `feat/135-relacion-dm` | Abrir una conversación o enviar responde `503` |
| `GET /internal/users/:id/dm-preferences` y aviso de baja | identity-service, `feat/135-dm-identity` | Abrir o enviar responde `503`, y una baja no borra los mensajes |
| `POST /internal/push-events` | notification-service, `feat/135-push-mensajes` | Los pushes quedan en el outbox y se reintentan cada 10 minutos; salen cuando se despliega |
| Pantallas de mensajes | udesa-x-mobile, `feat/135-mensajes-directos` | No hay forma de usarlo desde la app |

Falta además la prueba detrás del ALB real y el push en un build de Android. Hasta
[#81](https://github.com/tds-gx-2s2026/udesa-x/issues/81), identity responde siempre
`allowDmsFromAnyone: false`, así que solo se puede escribir con follow mutuo.
