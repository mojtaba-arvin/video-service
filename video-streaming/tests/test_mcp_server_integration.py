"""In-memory MCP protocol tests; the HTTP deployment remains bearer-only."""

import asyncio
from contextlib import ExitStack
import json
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from video_streaming import settings
from video_streaming.security import AuthorizationError, RequestPrincipal, require_scope
from video_streaming.mcp import server as mcp_server


MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None


class MCPFakeRepository:
    def __init__(self):
        self.commands = []
        self.cancellations = []
        self.snapshots = {}

    def find_idempotent_job(self, key, request_hash, owner_principal=None):
        return None

    def create_job(self, **kwargs):
        self.commands.append(kwargs)
        job_id = kwargs["job_id"]
        self.snapshots[job_id] = {
            "id": job_id,
            "status": "QUEUED",
            "workflow": {"name": "video.vod", "status": "QUEUED"},
            "stages": [{
                "key": node["stage_key"],
                "operation": node["operation"],
                "status": "PENDING",
                "attempts": [],
            } for node in kwargs["execution_plan"]["nodes"]],
            "events": [],
        }
        return job_id, True

    def authorize_job_access(self, job_id, principal, scope):
        require_scope(principal, scope)
        snapshot = self.snapshots.get(job_id)
        if snapshot is None or principal.tenant_id != "mcp-integration-tenant":
            raise AuthorizationError("Resource not found or access denied")

    def get_job_snapshot(self, job_id):
        return self.snapshots.get(job_id)

    def request_job_cancellation(self, job_id, principal, reason):
        self.cancellations.append((job_id, principal.subject, reason))
        snapshot = self.snapshots.get(job_id)
        if snapshot is None:
            return {"job_id": job_id, "status": "NOT_FOUND", "requested": False}
        active_attempts = any(
            attempt.get("status") == "RUNNING"
            for stage in snapshot["stages"]
            for attempt in stage["attempts"]
        )
        status = "CANCEL_REQUESTED" if active_attempts else "CANCELLED"
        snapshot["status"] = status
        snapshot["workflow"]["status"] = status
        if not active_attempts:
            for stage in snapshot["stages"]:
                if stage["status"] not in ("FINISHED", "FAILED", "CANCELLED"):
                    stage["status"] = "CANCELLED"
        return {
            "job_id": job_id,
            "status": status,
            "requested": True,
        }


@unittest.skipUnless(MCP_AVAILABLE, "optional MCP SDK is installed in Python 3.12 CI")
class MCPServerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.repository = MCPFakeRepository()
        self.owner = RequestPrincipal(
            issuer="https://issuer.example.test/",
            subject="mcp-integration-user",
            tenant_id="mcp-integration-tenant",
            scopes=frozenset([
                "video.jobs:create", "video.jobs:read", "video.jobs:cancel",
            ]),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        self.token = SimpleNamespace(
            token="opaque-test-token",
            client_id=self.owner.subject,
            scopes=sorted(self.owner.scopes),
            expires_at=int(self.owner.expires_at.timestamp()),
            resource="http://127.0.0.1:3000/mcp",
            subject=self.owner.subject,
            claims={
                "video_service_principal": {
                    "issuer": self.owner.issuer,
                    "subject": self.owner.subject,
                    "tenant_id": self.owner.tenant_id,
                    "roles": [],
                },
            },
        )

    def configure(self):
        values = {
            "MCP_RESOURCE_URL": "http://127.0.0.1:3000/mcp",
            "MCP_OIDC_AUDIENCE": "http://127.0.0.1:3000/mcp",
            "OIDC_ISSUER": "https://issuer.example.test/",
            "OIDC_JWKS_URI": "https://issuer.example.test/jwks",
            "OIDC_ALLOWED_ALGORITHMS": ("RS256",),
            "OIDC_TENANT_CLAIM": "tenant_id",
            "OIDC_SUBJECT_CLAIM": "sub",
            "OIDC_SCOPES_CLAIM": "scope",
            "OIDC_ROLES_CLAIM": "roles",
            "OIDC_CLOCK_LEEWAY_SECONDS": 0,
            "OIDC_JWKS_TIMEOUT_SECONDS": 5,
            "WORKFLOW_DURABLE_DISPATCH_ENABLED": True,
            "TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED": True,
            "TENANT_STORAGE_NAMESPACE_MAP": {
                "mcp-integration-tenant": {
                    "input": [{
                        "bucket": "input-bucket",
                        "prefix": "media/",
                    }],
                    "output": [],
                },
            },
        }
        for name, value in values.items():
            patcher = (
                patch("video_streaming.settings." + name, value, create=True)
                if name == "TENANT_STORAGE_NAMESPACE_MAP"
                else patch.object(settings, name, value, create=True)
            )
            patcher.start()
            self.addCleanup(patcher.stop)
    def test_tools_are_typed_and_delegate_to_shared_application_services(self):
        from mcp import Client
        from mcp.server.auth.middleware import auth_context

        self.configure()

        owner = self.owner

        class FakeAuthenticator:
            def __init__(self, **_kwargs):
                pass

            def authenticate(self, _token):
                return owner

        # The in-memory SDK client intentionally bypasses HTTP auth middleware.
        # Inject the verified AccessToken at the same context boundary used by
        # the HTTP resource-server middleware.
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(mcp_server, "OIDCAuthenticator", FakeAuthenticator)
            )
            stack.enter_context(patch.object(
                mcp_server, "get_workflow_repository",
                return_value=self.repository,
            ))
            stack.enter_context(patch.object(
                auth_context, "get_access_token",
                return_value=self.token,
            ))
            server = mcp_server.build_server()

            async def exercise():
                async with Client(server) as client:
                    tools = await client.list_tools()
                    names = {tool.name for tool in tools.tools}
                    self.assertEqual(names, {
                        "video_probe",
                        "video_thumbnail",
                        "video_transcode",
                        "video_job_get",
                        "video_job_cancel",
                    })
                    for tool in tools.tools:
                        schema = tool.input_schema
                        properties = schema.get("properties", {})
                        self.assertNotIn("command", properties)
                        self.assertNotIn("ffmpeg_args", properties)
                        self.assertNotIn("provider_credentials", properties)

                    submitted = await client.call_tool(
                        "video_probe",
                        {
                            "bucket": "input-bucket",
                            "key": "media/source.mp4",
                            "idempotency_key": "mcp-integration-" + str(uuid4()),
                        },
                    )
                    self.assertFalse(submitted.is_error)
                    submitted_payload = json.loads(submitted.content[0].text)
                    self.assertEqual(submitted_payload["submission_status"], "accepted")
                    job_id = submitted_payload["job_id"]
                    self.assertEqual(
                        self.repository.commands[-1]["execution_backend"],
                        "durable_vod_v1",
                    )
                    status = await client.call_tool(
                        "video_job_get", {"job_id": job_id}
                    )
                    self.assertFalse(status.is_error)
                    status_payload = json.loads(status.content[0].text)
                    self.assertEqual(status_payload["status"], "QUEUED")

                    cancelled = await client.call_tool(
                        "video_job_cancel",
                        {"job_id": job_id, "reason": "integration cancellation"},
                    )
                    self.assertFalse(cancelled.is_error)
                    cancelled_payload = json.loads(cancelled.content[0].text)
                    self.assertEqual(cancelled_payload["status"], "CANCELLED")
                    self.assertEqual(
                        self.repository.cancellations[-1][0], job_id
                    )
                    cancelled_status = await client.call_tool(
                        "video_job_get", {"job_id": job_id}
                    )
                    self.assertFalse(cancelled_status.is_error)
                    cancelled_status_payload = json.loads(cancelled_status.content[0].text)
                    self.assertEqual(cancelled_status_payload["status"], "CANCELLED")

            asyncio.run(exercise())

    def test_cancel_with_running_attempt_remains_requested(self):
        from mcp import Client
        from mcp.server.auth.middleware import auth_context

        self.configure()
        job_id = str(uuid4())
        self.repository.snapshots[job_id] = {
            "id": job_id,
            "status": "RUNNING",
            "workflow": {"name": "video.vod", "status": "RUNNING"},
            "stages": [{
                "key": "transcode",
                "operation": "video.transcode",
                "status": "PROCESSING",
                "attempts": [{"number": 1, "status": "RUNNING", "error_code": None}],
            }],
            "events": [],
        }

        owner = self.owner

        class FakeAuthenticator:
            def __init__(self, **_kwargs):
                pass

            def authenticate(self, _token):
                return owner

        with ExitStack() as stack:
            stack.enter_context(
                patch.object(mcp_server, "OIDCAuthenticator", FakeAuthenticator)
            )
            stack.enter_context(patch.object(
                mcp_server, "get_workflow_repository",
                return_value=self.repository,
            ))
            stack.enter_context(patch.object(
                auth_context, "get_access_token",
                return_value=self.token,
            ))
            server = mcp_server.build_server()

            async def exercise():
                async with Client(server) as client:
                    result = await client.call_tool(
                        "video_job_cancel",
                        {"job_id": job_id, "reason": "active worker cancellation"},
                    )
                    self.assertFalse(result.is_error)
                    payload = json.loads(result.content[0].text)
                    self.assertEqual(payload["status"], "CANCEL_REQUESTED")
                    status = await client.call_tool(
                        "video_job_get", {"job_id": job_id}
                    )
                    self.assertFalse(status.is_error)
                    status_payload = json.loads(status.content[0].text)
                    self.assertEqual(status_payload["status"], "CANCEL_REQUESTED")

            asyncio.run(exercise())

    def test_streamable_http_requires_a_valid_signed_bearer_token(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from mcp.server.transport_security import TransportSecuritySettings
        from starlette.testclient import TestClient

        self.configure()
        signing_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        wrong_signing_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        now = datetime.now(timezone.utc)
        claims = {
            "iss": "https://issuer.example.test/",
            "aud": "http://127.0.0.1:3000/mcp",
            "sub": "http-integration-user",
            "tenant_id": "http-integration-tenant",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "scope": "video.jobs:create video.jobs:read video.jobs:cancel",
            "roles": [],
        }
        valid_token = jwt.encode(claims, signing_key, algorithm="RS256")
        invalid_token = jwt.encode(
            claims, wrong_signing_key, algorithm="RS256"
        )
        jwks_client = Mock()
        jwks_client.get_signing_key_from_jwt.return_value.key = (
            signing_key.public_key()
        )

        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "http-auth-test", "version": "1.0"},
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        transport_security = TransportSecuritySettings(
            allowed_hosts=["127.0.0.1:3000"],
            allowed_origins=[],
        )

        with patch(
            "video_streaming.security.oidc.jwt.PyJWKClient",
            return_value=jwks_client,
        ):
            server = mcp_server.build_server()
            app = server.streamable_http_app(
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                transport_security=transport_security,
            )
            with TestClient(
                    app, base_url="http://127.0.0.1:3000") as client:
                missing = client.post("/mcp", headers=headers, json=request)
                self.assertEqual(missing.status_code, 401)

                invalid = client.post(
                    "/mcp",
                    headers=dict(headers, Authorization="Bearer " + invalid_token),
                    json=request,
                )
                self.assertEqual(invalid.status_code, 401)

                accepted = client.post(
                    "/mcp",
                    headers=dict(headers, Authorization="Bearer " + valid_token),
                    json=request,
                )
                self.assertEqual(accepted.status_code, 200, accepted.text)
                self.assertEqual(
                    jwks_client.get_signing_key_from_jwt.call_count, 2
                )

    def test_tool_scope_is_enforced_by_shared_service(self):
        from mcp import Client
        from mcp.server.auth.middleware import auth_context

        self.configure()
        token_without_create = SimpleNamespace(
            claims=self.token.claims,
            scopes=["video.jobs:read"],
            expires_at=self.token.expires_at,
        )

        owner = self.owner

        class FakeAuthenticator:
            def __init__(self, **_kwargs):
                pass

            def authenticate(self, _token):
                return owner

        with patch.object(mcp_server, "OIDCAuthenticator", FakeAuthenticator), \
                patch.object(
                    mcp_server, "get_workflow_repository",
                    return_value=self.repository,
                ), patch.object(
                    auth_context, "get_access_token",
                    return_value=token_without_create,
                ):
            server = mcp_server.build_server()

            async def exercise():
                async with Client(server) as client:
                    result = await client.call_tool(
                        "video_probe",
                        {
                            "bucket": "input-bucket",
                            "key": "media/source.mp4",
                            "idempotency_key": "scope-denied-" + str(uuid4()),
                        },
                    )
                    self.assertTrue(result.is_error)
                    self.assertFalse(self.repository.commands)

            asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
