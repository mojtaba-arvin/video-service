#!/usr/bin/env python3
"""Idempotently provision the local Keycloak organization and tenant storage map."""

import http.client
import json
import os
import pathlib
import ssl
import time
import urllib.parse

BASE_URL = os.environ.get("KEYCLOAK_URL", "https://keycloak:8443").rstrip("/")
BASE_URL_PARTS = urllib.parse.urlsplit(BASE_URL)
if (
    BASE_URL_PARTS.scheme != "https"
    or BASE_URL_PARTS.hostname != "keycloak"
    or BASE_URL_PARTS.port != 8443
    or BASE_URL_PARTS.path not in ("", "/")
    or BASE_URL_PARTS.username is not None
    or BASE_URL_PARTS.password is not None
):
    raise ValueError("KEYCLOAK_URL must be the fixed HTTPS keycloak:8443 service endpoint")
REALM = os.environ.get("KEYCLOAK_REALM", "video-local")
ADMIN_USERNAME = os.environ["KEYCLOAK_ADMIN_USERNAME"]
ADMIN_PASSWORD = os.environ["KEYCLOAK_ADMIN_PASSWORD"]
CA_FILE = "/run/local-oidc/ca.crt"
ENV_FILE = pathlib.Path("/run/local/.env")
ORG_ALIAS = "local-tenant"
ORG_NAME = "Local Tenant"
USER_NAME = "local-dev"
TLS = ssl.create_default_context(cafile=CA_FILE)


def request(method, path, *, token=None, body=None, form=None):
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    connection = http.client.HTTPSConnection(
        BASE_URL_PARTS.hostname,
        BASE_URL_PARTS.port,
        context=TLS,
        timeout=10,
    )
    try:
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        return response.status, response.headers, payload
    except (OSError, http.client.HTTPException) as error:
        return 0, {}, str(error).encode("utf-8")
    finally:
        connection.close()


def get_json(path, token):
    status, _, payload = request("GET", path, token=token)
    if status != 200:
        raise RuntimeError(f"Keycloak GET {path} failed with HTTP {status}: {payload[:500]!r}")
    return json.loads(payload or b"null")


def admin_token():
    status, _, payload = request(
        "POST",
        "/realms/master/protocol/openid-connect/token",
        form={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": ADMIN_USERNAME,
            "password": ADMIN_PASSWORD,
        },
    )
    if status != 200:
        raise RuntimeError(f"Could not obtain local Keycloak admin token: HTTP {status}")
    return json.loads(payload)["access_token"]


def wait_for_keycloak():
    for _ in range(90):
        status, _, _ = request(
            "GET", f"/realms/{REALM}/.well-known/openid-configuration"
        )
        if status == 200:
            return
        time.sleep(4)
    raise RuntimeError("Local Keycloak did not become ready within six minutes")


def provision():
    wait_for_keycloak()
    token = admin_token()
    organizations_path = f"/admin/realms/{REALM}/organizations"
    organizations = get_json(organizations_path, token)
    organization = next((item for item in organizations if item.get("alias") == ORG_ALIAS), None)
    if organization is None:
        status, _, payload = request(
            "POST",
            organizations_path,
            token=token,
            body={"name": ORG_NAME, "alias": ORG_ALIAS, "enabled": True},
        )
        if status not in (201, 204, 409):
            raise RuntimeError(f"Could not create local organization: HTTP {status}: {payload[:500]!r}")
        organizations = get_json(organizations_path, token)
        organization = next((item for item in organizations if item.get("alias") == ORG_ALIAS), None)
    if not organization or not organization.get("id"):
        raise RuntimeError("Local Keycloak organization has no immutable ID")
    organization_id = organization["id"]

    users = get_json(
        f"/admin/realms/{REALM}/users?username={urllib.parse.quote(USER_NAME)}&exact=true",
        token,
    )
    user = next((item for item in users if item.get("username") == USER_NAME), None)
    if not user or not user.get("id"):
        raise RuntimeError("Local Keycloak user was not imported")
    user_id = user["id"]
    user_path = f"/admin/realms/{REALM}/users/{user_id}"
    user_profile = get_json(user_path, token)
    required_actions = user_profile.get("requiredActions") or []
    profile_changed = (
        bool(required_actions)
        or not user_profile.get("firstName")
        or not user_profile.get("lastName")
        or not user_profile.get("emailVerified")
    )
    if profile_changed:
        user_profile["firstName"] = user_profile.get("firstName") or "Local"
        user_profile["lastName"] = user_profile.get("lastName") or "Developer"
        user_profile["emailVerified"] = True
        user_profile["requiredActions"] = []
        status, _, payload = request(
            "PUT",
            user_path,
            token=token,
            body=user_profile,
        )
        if status not in (200, 204):
            raise RuntimeError(
                f"Could not complete the local Keycloak test account: "
                f"HTTP {status}: {payload[:500]!r}"
            )

    members = get_json(
        f"/admin/realms/{REALM}/organizations/{organization_id}/members?max=100",
        token,
    )
    if not any(member.get("id") == user_id for member in members):
        status, _, payload = request(
            "POST",
            f"/admin/realms/{REALM}/organizations/{organization_id}/members",
            token=token,
            body=user_id,
        )
        if status not in (201, 204, 409):
            raise RuntimeError(f"Could not add local user to organization: HTTP {status}: {payload[:500]!r}")

    scopes = get_json(f"/admin/realms/{REALM}/client-scopes", token)
    organization_scope = next((item for item in scopes if item.get("name") == "organization"), None)
    if not organization_scope or not organization_scope.get("id"):
        raise RuntimeError("Keycloak built-in organization client scope is missing")
    scope_id = organization_scope["id"]

    # Imported clients are not guaranteed to have the built-in optional
    # Organization scope linked. Ensure the local client can request
    # organization:<alias> before the smoke test asks Keycloak for a token.
    clients = get_json(
        f"/admin/realms/{REALM}/clients?clientId=video-service-local",
        token,
    )
    client = next(
        (item for item in clients if item.get("clientId") == "video-service-local"),
        None,
    )
    if not client or not client.get("id"):
        raise RuntimeError("Local Keycloak OIDC client was not imported")
    client_id = client["id"]
    optional_scopes_path = (
        f"/admin/realms/{REALM}/clients/{client_id}/optional-client-scopes"
    )
    optional_scopes = get_json(optional_scopes_path, token)
    if not any(item.get("id") == scope_id for item in optional_scopes):
        status, _, payload = request(
            "PUT",
            f"{optional_scopes_path}/{scope_id}",
            token=token,
        )
        if status not in (204, 409):
            raise RuntimeError(
                f"Could not attach the local Organization scope to the client: "
                f"HTTP {status}: {payload[:500]!r}"
            )

    mappers_path = f"/admin/realms/{REALM}/client-scopes/{scope_id}/protocol-mappers/models"
    mappers = get_json(mappers_path, token)
    mapper = next(
        (item for item in mappers if item.get("protocolMapper") == "oidc-organization-membership-mapper"),
        None,
    )
    if not mapper or not mapper.get("id"):
        raise RuntimeError("Keycloak organization membership mapper is missing")
    config = mapper.setdefault("config", {})
    if config.get("addOrganizationId") != "true":
        config["addOrganizationId"] = "true"
        status, _, payload = request(
            "PUT",
            f"{mappers_path}/{mapper['id']}",
            token=token,
            body=mapper,
        )
        if status not in (200, 204):
            raise RuntimeError(f"Could not enable immutable organization IDs in tokens: HTTP {status}: {payload[:500]!r}")

    policy = {
        organization_id: {
            "input": [{"bucket": "video-input", "prefix": "local-tenant/"}],
            "output": [{"bucket": "video-output", "prefix": "local-tenant/"}],
        }
    }
    replacement = "TENANT_STORAGE_NAMESPACE_MAP=" + json.dumps(
        policy, separators=(",", ":"), sort_keys=True
    )
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    updated = []
    replaced = False
    for line in lines:
        if line.startswith("TENANT_STORAGE_NAMESPACE_MAP="):
            if not replaced:
                updated.append(replacement)
                replaced = True
        else:
            updated.append(line)
    if not replaced:
        updated.append(replacement)
    with ENV_FILE.open("w", encoding="utf-8") as output:
        output.write("\n".join(updated) + "\n")
        output.flush()
        os.fsync(output.fileno())

    print(f"Local Keycloak organization ready: alias={ORG_ALIAS}, immutable_id={organization_id}")


if __name__ == "__main__":
    provision()
