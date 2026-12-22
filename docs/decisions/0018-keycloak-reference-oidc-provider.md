# ADR 0018: Select Keycloak as the reference OIDC provider

- **Status:** Accepted for the reference deployment profile; production deployment not yet authorized
- **Date:** 2026-11-25
- **Related:** [ADR 0009 — provider-neutral gRPC identity and resource authorization](0009-provider-neutral-grpc-identity-and-resource-authorization.md), [Issue #73](https://github.com/mojtaba-arvin/video-service/issues/73), [security and webhook release runbook](../operations/security-and-webhook-receiver-release-runbook.md)

## Context

The service already has a provider-neutral OIDC/JWKS verifier. Its configured trust contract requires an exact HTTPS issuer, a dedicated API audience, a trusted HTTPS JWKS URI, asymmetric JWT signing (currently RS256), a stable subject claim (`sub`), one non-empty tenant identifier extracted from the configured tenant claim, and normalized scope and roles claims. The generic verifier defaults to `tenant_id`; the Keycloak Organizations profile uses the `organization` claim and extracts the selected Organization's immutable `id`.

The repository's documented deployment foundation is portable Docker Compose with self-managed Redis, RabbitMQ, and S3-compatible storage. No production hosting platform, domain, identity tenant, or deployment workflow has been selected. The identity provider should therefore avoid binding the domain model to a cloud vendor while allowing a self-managed reference deployment and explicit B2B organization membership.

## Local reference implementation (2026-12-15)

The supported Docker Compose profile pins Keycloak `26.8.2`, enables Organizations in the local realm, and provisions the `local-tenant` Organization and sample-user membership through an idempotent bootstrap service. The built-in Organization Membership mapper is configured to include the immutable organization ID. The local verifier sets `OIDC_TENANT_CLAIM=organization`; token requests explicitly request `organization:local-tenant`. The generated local tenant-storage policy is keyed by the Organization ID, not by a caller-controlled alias or custom `tenant_id` attribute.

This validates the local reference profile only. Production issuer, audience, JWKS, Organization provisioning, tenant quota policy, and secret/workload identity remain unverified as external deployment acceptance. Former [Issue #73](https://github.com/mojtaba-arvin/video-service/issues/73) was closed during backlog reconciliation; closure is not acceptance evidence.

## Decision

Select **Keycloak with its Organizations feature (26.6 or later)** as the reference OIDC provider for development, staging, and the first production integration.

Use a dedicated realm for the service deployment and a dedicated OIDC client according to the actual caller type. Register a distinct resource audience for the gRPC API (for example, the logical identifier **video-service**); never accept a generic account-console audience.

Use Keycloak Organizations for customer/tenant membership. Request the built-in **organization** scope in a single-organization context. For users who belong to multiple organizations, select one explicit organization using **organization:<alias>**; never use **organization:*** for this service's tenant-scoped API tokens.

Configure the Organization Membership mapper to add the immutable organization ID to access tokens. Keycloak emits an **organization** object keyed by organization alias, with the immutable ID under each selected organization. The verifier now supports this native shape directly: set **OIDC_TENANT_CLAIM=organization** and it extracts the `id` only when exactly one organization is present. This avoids a custom Keycloak mapper/SPI and avoids treating the mutable alias as tenant identity. Tokens with zero, multiple, malformed, or ID-less organization entries fail closed. Do not request `organization:*` for this tenant-scoped API.

Map the API permissions to the service's existing claims:
- **sub**: stable Keycloak subject;
- **tenant source**: the native `organization` claim; the verifier derives its top-level principal `tenant_id` from the selected organization's immutable `id`;
- **scope**: space-delimited OAuth scopes; the quota-admin RPC checks the exact **video.tenant.quota.admin** scope, so grant it through a dedicated Keycloak client scope only to named operator identities;
- **roles**: optional informational application roles; the current quota-admin authorization path does not consult this claim.

Use RS256 initially, publish keys through Keycloak's OIDC discovery/JWKS endpoints, and retain the verifier's bounded JWKS cache and fail-closed behavior. Key rotation must be tested against real access tokens before release. gRPC TLS remains independently mandatory.

## Why Keycloak

1. **Matches the deployment shape.** The repository is built around portable, self-managed infrastructure rather than an already-selected cloud platform. Keycloak can be operated alongside that stack without making the service depend on one cloud IAM.
2. **Supports the required token contract.** Protocol mappers can place user attributes, roles, audience and organization membership into access tokens. The Organizations feature supports selecting one organization in the OIDC request and includes its immutable ID when configured.
3. **Supports B2B tenant modeling.** Organizations represent customer tenants; membership and organization-scoped groups avoid inventing tenant identity from email domains or caller-supplied metadata.
4. **Keeps the service provider-neutral.** No Keycloak SDK or admin API dependency is added to the request path. The service continues to validate standard OIDC JWTs against configured issuer, audience and JWKS values.

Auth0 and ZITADEL remain valid alternatives if a managed identity service becomes a firm deployment requirement. They are not selected now because no managed-identity hosting requirement or cloud platform exists in the repository's verified deployment context. This is a reversible operational choice, not a change to ADR 0009's provider-neutral application contract.

## Operational constraints

- Run Keycloak as a separately managed identity service with a supported persistent database, durable backups, TLS, stable hostname/issuer, monitoring, upgrade/patch policy and tested restore. Do not use the development in-memory/dev database profile in production.
- Do not deploy Keycloak in the video worker container or couple its lifecycle to FFmpeg workers.
- Do not add Keycloak secrets, signing keys, client secrets or exported production realm credentials to Git.
- Do not create a GitHub Environment or GitHub Actions deployment workflow until the actual deployment target and runtime configuration mechanism are selected.
- Do not invent issuer, audience, JWKS URI, realm, hostname, credentials or tenant IDs. Obtain exact values from the provisioned Keycloak instance and its discovery document.
- Do not enable tenant quota enforcement or any security feature flag merely because an IdP is selected. The operator, tenant inventory, receiver replay protection and release-evidence gates remain mandatory external prerequisites. Former Issue #73 was closed as non-repository acceptance.

## Acceptance gates before production

1. Provision a persistent, TLS-protected Keycloak instance and record its exact issuer/discovery URL.
2. Create the dedicated realm, API client, resource audience, organization scope and least-privilege client roles.
3. Set `OIDC_TENANT_CLAIM=organization`; verify the Organization Membership mapper includes the immutable organization ID and a multi-organization user receives exactly one selected organization per access token.
4. Verify access tokens contain iss, aud, exp, sub, tenant_id, scope, and roles in the exact shapes accepted by the service.
5. Verify wrong issuer/audience, missing or ambiguous tenant, missing subject, expired token, unsupported algorithm, unknown key and JWKS outage fail closed.
6. Verify role/scope grants and revocations for normal clients, tenant users, and named quota operators.
7. Verify signing-key rotation and TLS certificate rotation.
8. Store only the sanitized issuer, audience, JWKS URI, realm/client identifiers and test evidence in the release record; never store tokens or secrets.
9. Enable production OIDC only through a separately reviewed deployment change after all external identity, tenant-policy, receiver and release-evidence gates are satisfied.

## Consequences

- Keycloak is the documented reference IdP, but application code remains generic OIDC.
- Production deployment is still blocked until an actual instance and hosting/runtime configuration exist.
- The verifier supports Keycloak's native organization claim when explicitly configured; ambiguous or malformed organization contexts fail closed.
- Operating an IdP becomes an availability and security responsibility; persistent storage, backups, patching, TLS and restore testing are non-optional.
