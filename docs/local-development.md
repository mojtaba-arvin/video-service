# Local development with Docker Compose

This is the supported self-contained local environment for video-service. It runs the application and its development dependencies in one Docker Compose project. It does not require external infrastructure repositories, Docker networks, cloud accounts, or production secrets; S3Mock is provisioned in the same Compose project.

## Requirements

- Docker Engine or Docker Desktop with Docker Compose v2.
- Git.
- OpenSSL on the host (used only to create a local HTTPS certificate authority and local Keycloak/gRPC server certificates).

## Prepare and start

From the repository root:

```sh
sh scripts/local-dev/prepare.sh
LOCAL_GID="$(id -g)" docker compose up --build -d
docker compose ps
docker compose logs -f video-streaming
```

The preparation script is idempotent:

- copies `video-streaming/video_streaming/.env.example` to `.env` only when the local file does not exist;
- creates a local-only CA plus Keycloak HTTPS and gRPC server certificates when the chain is incomplete; if any certificate or key is missing, the script regenerates the entire chain, including the CA, so clients must trust the new `ca.crt` and affected services must be restarted;
- creates host directories for downloaded and transcoded media.

The preparation script does not overwrite existing `.env` values. It preserves the certificate chain only when every expected certificate and key exists; otherwise it replaces the complete chain, including `ca.crt`. After such a repair, re-trust the new CA in clients and restart the affected services. The Keycloak leaf key is group-readable only by the local Compose group (`LOCAL_GID`); the CA private key remains owner-only. The one-shot `keycloak-init` service updates only `TENANT_STORAGE_NAMESPACE_MAP` after it provisions the local Organization. Generated files and local credentials are ignored by Git.

The application listens for gRPC over TLS on `localhost:8081`. The local CA in `scripts/local-dev/certs/ca.crt` signs both the Keycloak HTTPS certificate and the gRPC server certificate; configure your gRPC client to trust that CA.

## Services and ports

| Service | Host port | Purpose |
|---|---:|---|
| Video service gRPC | 8081 | Authenticated gRPC API |
| PostgreSQL | 5432 | Durable workflow state |
| Redis | 6379 | Celery result backend and cache |
| RabbitMQ | 5672 | Celery broker |
| RabbitMQ management | 15672 | Local broker administration UI |
| S3Mock API | 9090 | Local S3-compatible input/output storage |
| S3Mock HTTPS | 9191 | Optional local HTTPS endpoint |
| Keycloak HTTPS | 8443 | Development OIDC issuer and token endpoint |

Development-only service credentials:

| Service | Username | Password |
|---|---|---|
| PostgreSQL | `video` | `video-local` |
| RabbitMQ / management UI | `video` | `video-local` |
| Keycloak administrator | `admin` | `local-admin-password` |
| Keycloak development user | `local-dev` | `local-dev-password` |

The application supplies S3Mock with the local test access key and secret configured in Compose; S3Mock is not an authentication boundary. The Keycloak values are public local fixtures, not secrets. Never use them in a shared, hosted, or production environment.

PostgreSQL, Redis, RabbitMQ, and S3Mock use named volumes so data survives a normal `docker compose down`. Downloaded and transcoded working files are stored under the repository's ignored `tmp/` directory.

The published development ports bind to `127.0.0.1`; they are not exposed on the host's network interfaces. Keep `LOCAL_GID="$(id -g)"` in the Compose command so the Keycloak container can read its certificate key through the supplementary group without making the key world-readable.

## Development-only identity and storage

The local Keycloak realm is imported from `scripts/local-dev/keycloak/video-local-realm.json`. A one-shot `keycloak-init` service then creates/ensures the `local-tenant` Organization, adds the sample user as its member, ensures the built-in `organization` client scope is linked to the local OIDC client, configures its Organization Membership mapper to include the immutable organization ID, and writes the matching tenant storage policy into the ignored local `.env` file. The gRPC verifier uses the native Keycloak `organization` claim, not a caller-supplied tenant attribute.

Its sample user and credentials are intentionally public development fixtures:

- Keycloak administrator: `admin` / `local-admin-password`
- gRPC development user: `local-dev` / `local-dev-password`
- Organization alias requested in the token: `local-tenant`
- Tenant claim: immutable Organization ID inside `organization`
- Client/audience: `video-service-local`

The local development CA is self-signed and signs the Keycloak HTTPS and gRPC server certificates. It is trusted by the application container for JWKS retrieval and by clients that explicitly pass `scripts/local-dev/certs/ca.crt`. A browser may show a certificate warning until the local CA is trusted on that machine.

To obtain a development access token:

```sh
curl --silent --show-error \
  --cacert scripts/local-dev/certs/ca.crt \
  --request POST \
  --data-urlencode 'client_id=video-service-local' \
  --data-urlencode 'grant_type=password' \
  --data-urlencode 'username=local-dev' \
  --data-urlencode 'password=local-dev-password' \
  --data-urlencode 'scope=openid organization:local-tenant' \
  https://localhost:8443/realms/video-local/protocol/openid-connect/token
```

Use the returned `access_token` as the gRPC bearer token. Do not reuse these credentials, certificates, or tokens outside this local stack.

S3Mock creates `video-input` and `video-output` on startup and persists objects in the `s3mock-data` named volume. The local Keycloak Organization's immutable ID is used as the authorization tenant key; the generated local policy restricts it to the `local-tenant/` prefix in those buckets. S3Mock implements a subset of S3 for local development and does not replace acceptance against the production object-store provider.

## Identity and data reset

Do not remove only the `keycloak-data` volume while retaining `workflow-db-data`. Recreating the local Keycloak Organization generates a new immutable tenant ID, while existing workflow rows keep the previous owner ID; the recreated tenant then cannot access those workflows. Preserve `keycloak-data` when retaining workflow data. If a complete disposable reset is intended, run `docker compose down --volumes` to remove Keycloak and workflow data together, then prepare and start the stack again. Selective tenant-ID migration is not implemented or supported by this local setup.

## Common operations

```sh
# Follow application logs
docker compose logs -f video-streaming

# Follow all service logs
docker compose logs -f

# Check service status and health
docker compose ps

# Open a shell in the application container
docker compose exec video-streaming sh

# Rebuild the application image after Dockerfile or dependency changes
docker compose build video-streaming
docker compose up -d video-streaming

# Stop containers but preserve named volumes
docker compose down

# Remove containers and all local database/broker/object-storage data
docker compose down --volumes
```

The gRPC Python modules are generated automatically by the application container's startup script. After editing the proto file, restart the application container; startup regenerates the modules before launching Circus.

## Local safety boundaries

The local profile deliberately:

- keeps `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`;
- keeps `ATTEMPT_CGROUP_V2_ENABLED=false`;
- does not enable hard scratch-disk quotas;
- uses a local Keycloak realm rather than a production identity provider;
- leaves KMS-backed callback secret envelopes unconfigured;
- uses development-only passwords and local object storage.

The local Compose profile does not prove production identity, KMS/STS/IAM, broker redelivery, alert delivery, cgroup delegation, filesystem quota enforcement, backups, high availability, or production readiness. Follow the relevant operational acceptance runbooks for those gates.

## Troubleshooting

- If Compose reports that the application `.env` file is missing, rerun `sh scripts/local-dev/prepare.sh`.
- If Keycloak reports a missing certificate, rerun the preparation script and inspect `scripts/local-dev/certs/`.
- If the application fails to connect to a dependency, inspect `docker compose ps` and `docker compose logs <service>`.
- If you change local Keycloak realm configuration after the realm has already been imported, remove only the Keycloak data volume before restarting; importing a realm is not automatically repeated into an existing Keycloak database.
- To reset all local state, run `docker compose down --volumes` and then start the stack again.
