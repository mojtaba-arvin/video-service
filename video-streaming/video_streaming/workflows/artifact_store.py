"""S3-backed immutable artifact storage for cross-worker workflow handoff.

Artifacts are addressed by opaque s3:// URIs and Attempt- or
ingestion-session-scoped object keys. A worker-local path is only a temporary
upload/download source and is never persisted as an inter-node reference. The
SQL repository remains responsible for publishing artifact records after a
successful lease-fenced node commit.
"""
import hashlib
import os
import re
from urllib.parse import quote, unquote, urlparse
import tempfile
from types import SimpleNamespace

from video_streaming.execution.attempt_scratch import attempt_temporary_directory
from video_streaming.scratch_paths import ensure_private_scratch_directory
from video_streaming.workflows.artifacts import (
    attempt_scoped_object_key,
    ingestion_scoped_object_key,
)
from video_streaming.workflows.tracing import process_correlation_metadata


_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


class ArtifactStoreError(Exception):
    """Base class for durable artifact storage failures."""


class ArtifactNotFound(ArtifactStoreError):
    """The referenced immutable artifact does not exist."""


def artifact_uri(bucket, key):
    if not isinstance(bucket, str) or not _BUCKET.fullmatch(bucket):
        raise ValueError("invalid artifact bucket")
    if not isinstance(key, str) or not key or key.startswith("/") or "\\" in key:
        raise ValueError("invalid artifact object key")
    if any(part in ("", ".", "..") for part in key.split("/")):
        raise ValueError("artifact object key contains unsafe segments")
    return "s3://{}/{}".format(bucket, quote(key, safe="/-._~"))


def parse_artifact_uri(uri):
    if not isinstance(uri, str):
        raise ValueError("artifact URI must be text")
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("artifact URI must be an unqualified s3:// URI")
    key = unquote(parsed.path.lstrip("/"))
    canonical = artifact_uri(parsed.netloc, key)
    if canonical != uri:
        raise ValueError("artifact URI is not canonical")
    return parsed.netloc, key


class _ProgressReader:
    """File-like wrapper that reports bytes read to the owning lease callback."""

    def __init__(self, source, callback):
        self._source = source
        self._callback = callback

    def read(self, size=-1):
        chunk = self._source.read(size)
        if chunk and self._callback is not None:
            self._callback(len(chunk))
        return chunk

    def __getattr__(self, name):
        return getattr(self._source, name)


class S3ArtifactStore:
    """Immutable S3 artifact adapter; never returns local paths as references."""

    def __init__(self, s3_client, default_bucket):
        if s3_client is None:
            raise ValueError("s3_client is required")
        # Validate bucket independently from boto3 so invalid config fails fast.
        artifact_uri(default_bucket, "configuration-check")
        self._client = s3_client
        self._default_bucket = default_bucket

    @property
    def client(self):
        """Expose the configured S3 client to sibling storage adapters."""
        return self._client

    def uri_for_ingestion(self, logical_key, ingestion_id):
        """Return the canonical URI for a deterministic ingestion-scoped object."""
        key = ingestion_scoped_object_key(logical_key, ingestion_id)
        return artifact_uri(self._default_bucket, key)

    def put_file(
            self, local_path, logical_key, attempt_id, media_type=None,
            on_chunk=None):
        if not isinstance(local_path, str) or not os.path.isfile(local_path):
            raise ValueError("local_path must identify an existing regular file")
        key = attempt_scoped_object_key(logical_key, attempt_id)
        scratch_context = SimpleNamespace(attempt_id=attempt_id)
        with attempt_temporary_directory(
                scratch_context, "artifact-snapshot") as scratch_directory:
            descriptor, snapshot_path = tempfile.mkstemp(
                prefix="workflow-artifact-", dir=scratch_directory
            )
            try:
                digest = hashlib.sha256()
                size = 0
                with os.fdopen(descriptor, "wb") as snapshot:
                    with open(local_path, "rb") as source:
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            snapshot.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                            if on_chunk is not None:
                                on_chunk(len(chunk))
                checksum = digest.hexdigest()
                metadata = {"sha256": checksum, "attempt_id": attempt_id}
                correlation_metadata = process_correlation_metadata()
                correlation_metadata.pop("attempt_id", None)
                metadata.update(correlation_metadata)
                extra = {"Metadata": metadata, "IfNoneMatch": "*"}
                if media_type:
                    extra["ContentType"] = media_type
                readback = None
                try:
                    with open(snapshot_path, "rb") as source:
                        self._client.put_object(
                            Bucket=self._default_bucket,
                            Key=key,
                            Body=_ProgressReader(source, on_chunk),
                            **extra
                        )
                except Exception as exc:
                    response = getattr(exc, "response", {}) or {}
                    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                    code = response.get("Error", {}).get("Code")
                    if status != 412 and code != "PreconditionFailed":
                        raise
                    readback = self._client.head_object(
                        Bucket=self._default_bucket, Key=key
                    )
                if readback is None:
                    readback = self._client.head_object(
                        Bucket=self._default_bucket, Key=key
                    )
                readback_metadata = readback.get("Metadata", {})
                if (
                    readback.get("ContentLength") != size
                    or readback_metadata.get("sha256") != checksum
                    or readback_metadata.get("attempt_id") != attempt_id
                ):
                    raise ArtifactStoreError(
                        "artifact readback did not match the immutable upload"
                    )
                return {
                    "uri": artifact_uri(self._default_bucket, key),
                    "size_bytes": size,
                    "checksum_sha256": checksum,
                    "media_type": media_type,
                    "readback_verified": True,
                    "measurement_source": "object_store_head_object",
                }
            finally:
                try:
                    os.unlink(snapshot_path)
                except OSError:
                    pass

    def put_bytes(
            self, payload, logical_key, attempt_id, media_type=None,
            on_chunk=None):
        """Persist a bounded in-memory payload as an immutable S3 Artifact."""
        if not isinstance(payload, bytes):
            raise TypeError("payload must be bytes")
        scratch_context = SimpleNamespace(attempt_id=attempt_id)
        with attempt_temporary_directory(
                scratch_context, "artifact-payload") as scratch_directory:
            descriptor, temporary_path = tempfile.mkstemp(
                prefix="workflow-artifact-", dir=scratch_directory
            )
            try:
                with os.fdopen(descriptor, "wb") as target:
                    target.write(payload)
                return self.put_file(
                    temporary_path,
                    logical_key,
                    attempt_id,
                    media_type=media_type,
                    on_chunk=on_chunk,
                )
            finally:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass

    def put_file_for_ingestion(
            self, local_path, logical_key, ingestion_id, scratch_directory,
            scratch_root, media_type=None, on_chunk=None, chunk_id=None):
        """Publish a file under one ingestion session's immutable object namespace.

        The upload snapshot must be created inside the caller's validated
        private ingestion scratch child; ingestion identifiers are never
        interpreted as Workflow Attempt identifiers.
        """
        if (
                not isinstance(local_path, str)
                or not os.path.isfile(local_path)
                or os.path.islink(local_path)):
            raise ValueError("local_path must identify an existing regular file")
        scratch_directory = ensure_private_scratch_directory(
            scratch_directory, scratch_root
        )
        key = ingestion_scoped_object_key(logical_key, ingestion_id)
        if chunk_id is not None and (
                not isinstance(chunk_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", chunk_id)):
            raise ValueError("chunk_id must be a bounded opaque identifier")

        descriptor, snapshot_path = tempfile.mkstemp(
            prefix="workflow-ingestion-artifact-", dir=scratch_directory
        )
        try:
            digest = hashlib.sha256()
            size = 0
            with os.fdopen(descriptor, "wb") as snapshot:
                with open(local_path, "rb") as source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        snapshot.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                        if on_chunk is not None:
                            on_chunk(len(chunk))
            checksum = digest.hexdigest()
            metadata = {"sha256": checksum, "ingestion_id": ingestion_id}
            if chunk_id is not None:
                metadata["chunk_id"] = chunk_id
            extra = {"Metadata": metadata, "IfNoneMatch": "*"}
            if media_type:
                extra["ContentType"] = media_type
            try:
                with open(snapshot_path, "rb") as source:
                    self._client.put_object(
                        Bucket=self._default_bucket,
                        Key=key,
                        Body=_ProgressReader(source, on_chunk),
                        **extra
                    )
            except Exception as exc:
                response = getattr(exc, "response", {}) or {}
                status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                code = response.get("Error", {}).get("Code")
                if status != 412 and code != "PreconditionFailed":
                    raise
                existing = self._client.head_object(
                    Bucket=self._default_bucket, Key=key
                )
                existing_metadata = existing.get("Metadata", {})
                if (
                    existing.get("ContentLength") != size
                    or existing_metadata.get("sha256") != checksum
                    or existing_metadata.get("ingestion_id") != ingestion_id
                    or existing_metadata.get("chunk_id") != chunk_id
                ):
                    raise ArtifactStoreError(
                        "immutable ingestion artifact key already contains different content"
                    ) from exc
            return {
                "uri": artifact_uri(self._default_bucket, key),
                "size_bytes": size,
                "checksum_sha256": checksum,
                "media_type": media_type,
            }
        finally:
            try:
                os.unlink(snapshot_path)
            except OSError:
                pass

    def put_bytes_for_ingestion(
            self, payload, logical_key, ingestion_id, scratch_directory,
            scratch_root, media_type=None, on_chunk=None, chunk_id=None):
        """Persist bytes in a validated ingestion-session scratch child."""
        if not isinstance(payload, bytes):
            raise TypeError("payload must be bytes")
        scratch_directory = ensure_private_scratch_directory(
            scratch_directory, scratch_root
        )
        descriptor, temporary_path = tempfile.mkstemp(
            prefix="workflow-ingestion-payload-", dir=scratch_directory
        )
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(payload)
            return self.put_file_for_ingestion(
                temporary_path,
                logical_key,
                ingestion_id,
                scratch_directory,
                scratch_root,
                media_type=media_type,
                on_chunk=on_chunk,
                chunk_id=chunk_id,
            )
        finally:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass

    def delete_file_for_ingestion(self, logical_key, ingestion_id):
        """Delete only the immutable source object owned by one ingestion."""
        key = ingestion_scoped_object_key(logical_key, ingestion_id)
        try:
            existing = self._client.head_object(
                Bucket=self._default_bucket,
                Key=key,
            )
        except Exception as exc:
            response = getattr(exc, "response", {}) or {}
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = response.get("Error", {}).get("Code")
            if status == 404 or code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        metadata = existing.get("Metadata", {})
        if (
            metadata.get("ingestion_id") != ingestion_id
            or metadata.get("chunk_id") is not None
        ):
            raise ArtifactStoreError(
                "ingestion source object ownership metadata does not match"
            )
        self._client.delete_object(
            Bucket=self._default_bucket,
            Key=key,
        )
        return True

    def download_file(self, uri, destination_path, expected_sha256=None, on_chunk=None):
        bucket, key = parse_artifact_uri(uri)
        if not isinstance(destination_path, str) or not destination_path:
            raise ValueError("destination_path is required")
        response = self._client.get_object(Bucket=bucket, Key=key)
        body = response["Body"]
        digest = hashlib.sha256()
        descriptor = None
        temporary = None
        try:
            destination_dir = os.path.dirname(os.path.abspath(destination_path))
            os.makedirs(destination_dir, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=".artifact-download-", dir=destination_dir
            )
            with os.fdopen(descriptor, "wb") as target:
                descriptor = None
                while True:
                    chunk = body.read(1024 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
                    digest.update(chunk)
                    if on_chunk is not None:
                        on_chunk(len(chunk))
            actual = digest.hexdigest()
            expected = (
                expected_sha256
                if expected_sha256 is not None
                else response.get("Metadata", {}).get("sha256")
            )
            if not isinstance(expected, str) or not re.fullmatch(
                r"[0-9a-f]{64}", expected
            ):
                raise ArtifactStoreError(
                    "artifact checksum is missing or invalid"
                )
            if actual != expected:
                raise ArtifactStoreError("artifact checksum mismatch")
            os.replace(temporary, destination_path)
            temporary = None
            return {
                "path": destination_path,
                "size_bytes": os.path.getsize(destination_path),
                "checksum_sha256": actual,
            }
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            close = getattr(body, "close", None)
            if close:
                close()

    def head(self, uri):
        bucket, key = parse_artifact_uri(uri)
        try:
            response = self._client.head_object(Bucket=bucket, Key=key)
        except Exception as exc:
            response_code = getattr(exc, "response", {}).get(
                "ResponseMetadata", {}
            ).get("HTTPStatusCode")
            if response_code == 404:
                raise ArtifactNotFound("artifact not found") from exc
            raise
        metadata = response.get("Metadata", {})
        return {
            "uri": uri,
            "size_bytes": response.get("ContentLength"),
            "checksum_sha256": metadata.get("sha256"),
            "media_type": response.get("ContentType"),
        }
