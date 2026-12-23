import hashlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.scratch_paths import ScratchPathIdentityError

from video_streaming.workflows.artifact_store import (
    ArtifactStoreError,
    S3ArtifactStore,
    artifact_uri,
    parse_artifact_uri,
)


class _Body(io.BytesIO):
    pass


class _S3:
    def __init__(self):
        self.objects = {}
        self.upload_paths = []

    def put_object(self, Bucket, Key, Body, **kwargs):
        if kwargs.get("IfNoneMatch") == "*" and (Bucket, Key) in self.objects:
            error = RuntimeError("precondition failed")
            error.response = {
                "ResponseMetadata": {"HTTPStatusCode": 412},
                "Error": {"Code": "PreconditionFailed"},
            }
            raise error
        self.upload_paths.append(getattr(Body, "name", None))
        data = Body.read()
        self.objects[(Bucket, Key)] = {
            "body": data,
            "Metadata": kwargs.get("Metadata", {}),
            "ContentType": kwargs.get("ContentType"),
        }

    def get_object(self, Bucket, Key):
        item = self.objects[(Bucket, Key)]
        return {"Body": _Body(item["body"]), "Metadata": item["Metadata"]}

    def head_object(self, Bucket, Key):
        item = self.objects[(Bucket, Key)]
        return {
            "ContentLength": len(item["body"]),
            "Metadata": item["Metadata"],
            "ContentType": item["ContentType"],
        }


class ArtifactStoreTests(unittest.TestCase):
    def test_uri_is_canonical_and_rejects_traversal(self):
        uri = artifact_uri("media-output", "job/file.mp4")
        self.assertEqual(parse_artifact_uri(uri), ("media-output", "job/file.mp4"))
        encoded = artifact_uri("media-output", "renders/frame#1.jpg")
        self.assertIn("%23", encoded)
        self.assertEqual(
            parse_artifact_uri(encoded), ("media-output", "renders/frame#1.jpg")
        )
        for value in (
            "https://media-output/job/file.mp4",
            "s3://media-output/../file",
            "s3://media-output//file",
            "s3://media-output/file?version=1",
        ):
            with self.subTest(uri=value), self.assertRaises(ValueError):
                parse_artifact_uri(value)

    def test_upload_snapshots_use_attempt_scratch_and_are_removed(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "scratch")
            source = os.path.join(parent, "source.bin")
            with open(source, "wb") as stream:
                stream.write(b"attempt-owned-payload")
            with patch.object(
                settings, "WORKFLOW_ATTEMPT_SCRATCH_ROOT", scratch_root
            ), patch(
                "video_streaming.workflows.artifact_store.process_correlation_metadata",
                return_value={
                    "job_id": "11111111-1111-4111-8111-111111111111",
                    "attempt_id": "33333333-3333-4333-8333-333333333333",
                    "trace_id": "0123456789abcdef0123456789abcdef",
                },
            ):
                store.put_file(source, "jobs/j1/output.bin", "attempt-file")
                stored = s3.objects[(
                    "media-output",
                    "jobs/j1/.attempts/attempt-file/output.bin",
                )]["Metadata"]
                self.assertEqual(
                    stored["job_id"], "11111111-1111-4111-8111-111111111111"
                )
                self.assertEqual(stored["attempt_id"], "attempt-file")
                self.assertEqual(
                    stored["trace_id"], "0123456789abcdef0123456789abcdef"
                )
                store.put_bytes(
                    b"attempt-owned-json",
                    "jobs/j1/metadata.json",
                    "attempt-bytes",
                    media_type="application/json",
                )
                self.assertEqual(len(s3.upload_paths), 2)
                for path in s3.upload_paths:
                    self.assertEqual(
                        os.path.commonpath((scratch_root, os.path.realpath(path))),
                        scratch_root,
                    )
                    self.assertFalse(os.path.exists(path))
                self.assertEqual(os.listdir(scratch_root), [])

    def test_attempt_scoped_upload_and_verified_cross_worker_download(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        payload = b"durable artifact from worker A"
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source.bin")
            destination = os.path.join(directory, "worker-b", "copy.bin")
            with open(source, "wb") as stream:
                stream.write(payload)
            published = store.put_file(source, "jobs/j1/output.mp4", "attempt_01")
            self.assertEqual(
                published["checksum_sha256"],
                hashlib.sha256(payload).hexdigest(),
            )
            self.assertEqual(published["size_bytes"], len(payload))
            self.assertIs(published["readback_verified"], True)
            self.assertEqual(
                published["measurement_source"], "object_store_head_object"
            )
            self.assertIn("/.attempts/attempt_01/", published["uri"])
            head = store.head(published["uri"])
            self.assertEqual(head["size_bytes"], len(payload))
            restored = store.download_file(published["uri"], destination)
            self.assertEqual(restored["checksum_sha256"], published["checksum_sha256"])
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), payload)

    def test_upload_rejects_mismatched_object_store_head_readback(self):
        class MismatchedHeadS3(_S3):
            def head_object(self, Bucket, Key):
                result = super().head_object(Bucket, Key)
                result["ContentLength"] += 1
                return result

        store = S3ArtifactStore(MismatchedHeadS3(), "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            with open(source, "wb") as stream:
                stream.write(b"readback-check")
            with self.assertRaisesRegex(ArtifactStoreError, "readback"):
                store.put_file(source, "output.bin", "attempt-readback")

    def test_put_bytes_persists_json_without_exposing_local_path(self):
        store = S3ArtifactStore(_S3(), "media-output")
        payload = b'{"duration": 3.5}'
        published = store.put_bytes(
            payload,
            "jobs/j1/probe.json",
            "attempt_03",
            media_type="application/json",
        )
        self.assertTrue(published["uri"].startswith("s3://media-output/"))
        self.assertNotIn("/tmp/", published["uri"])
        self.assertEqual(
            published["checksum_sha256"],
            hashlib.sha256(payload).hexdigest(),
        )

    def test_attempt_key_is_create_only_but_identical_replay_is_idempotent(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            with open(source, "wb") as stream:
                stream.write(b"first")
            first = store.put_file(source, "out.bin", "attempt-immutable")
            replay = store.put_file(source, "out.bin", "attempt-immutable")
            self.assertEqual(replay, first)
            with open(source, "wb") as stream:
                stream.write(b"second")
            with self.assertRaises(ArtifactStoreError):
                store.put_file(source, "out.bin", "attempt-immutable")
            stored = s3.objects[("media-output", ".attempts/attempt-immutable/out.bin")]
            self.assertEqual(stored["body"], b"first")

    def test_upload_hashes_the_exact_private_snapshot_sent_to_storage(self):
        source_payload = b"hashed-and-uploaded-snapshot"
        replacement_payload = b"mutated-after-snapshot"
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            with open(source, "wb") as stream:
                stream.write(source_payload)

            class MutatingS3(_S3):
                def put_object(self, Bucket, Key, Body, **kwargs):
                    with open(source, "wb") as stream:
                        stream.write(replacement_payload)
                    super().put_object(Bucket, Key, Body, **kwargs)

            store = S3ArtifactStore(MutatingS3(), "media-output")
            published = store.put_file(source, "out.bin", "attempt-snapshot")
            self.assertEqual(
                published["checksum_sha256"],
                hashlib.sha256(source_payload).hexdigest(),
            )
            stored = store._client.objects[
                ("media-output", ".attempts/attempt-snapshot/out.bin")
            ]
            self.assertEqual(stored["body"], source_payload)

    def test_identical_bytes_with_wrong_attempt_metadata_are_not_replayed(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            with open(source, "wb") as stream:
                stream.write(b"same-bytes")
            key = ".attempts/attempt-metadata/output.bin"
            checksum = hashlib.sha256(b"same-bytes").hexdigest()
            s3.objects[("media-output", key)] = {
                "body": b"same-bytes",
                "Metadata": {
                    "sha256": checksum,
                    "attempt_id": "different-attempt",
                },
                "ContentType": "application/octet-stream",
            }
            with self.assertRaises(ArtifactStoreError):
                store.put_file(source, "output.bin", "attempt-metadata")

    def test_download_uses_unique_temporary_file_in_destination_directory(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            destination = os.path.join(directory, "destination")
            with open(source, "wb") as stream:
                stream.write(b"download-payload")
            published = store.put_file(source, "output.bin", "attempt-download")
            store.download_file(published["uri"], destination)
            self.assertFalse(os.path.exists(destination + ".partial"))
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), b"download-payload")

    def test_download_requires_a_valid_checksum_before_replacing_destination(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            destination = os.path.join(directory, "destination")
            with open(source, "wb") as stream:
                stream.write(b"payload")
            published = store.put_file(source, "out.bin", "attempt-no-digest")
            s3.objects[("media-output", ".attempts/attempt-no-digest/out.bin")][
                "Metadata"
            ].pop("sha256")
            with open(destination, "wb") as stream:
                stream.write(b"preserve")
            with self.assertRaises(ArtifactStoreError):
                store.download_file(published["uri"], destination)
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), b"preserve")

    def test_checksum_mismatch_never_replaces_destination(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "source")
            destination = os.path.join(directory, "destination")
            with open(source, "wb") as stream:
                stream.write(b"original")
            published = store.put_file(source, "out.bin", "attempt_02")
            with open(destination, "wb") as stream:
                stream.write(b"keep")
            with self.assertRaises(ArtifactStoreError):
                store.download_file(
                    published["uri"], destination, expected_sha256="0" * 64
                )
            with open(destination, "rb") as stream:
                self.assertEqual(stream.read(), b"keep")

    def test_ingestion_uploads_use_session_scratch_and_session_metadata(self):
        s3 = _S3()
        store = S3ArtifactStore(s3, "media-output")
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "ingestion-scratch")
            os.mkdir(scratch_root, 0o700)
            with tempfile.TemporaryDirectory(dir=scratch_root) as session_directory:
                source = os.path.join(parent, "source.bin")
                with open(source, "wb") as stream:
                    stream.write(b"session-owned-source")

                published = store.put_file_for_ingestion(
                    source,
                    "source/source.mp4",
                    "ingestion-0001",
                    session_directory,
                    scratch_root,
                )
                replay = store.put_file_for_ingestion(
                    source,
                    "source/source.mp4",
                    "ingestion-0001",
                    session_directory,
                    scratch_root,
                )
                self.assertEqual(replay, published)
                bucket, key = parse_artifact_uri(published["uri"])
                self.assertEqual(key, "ingestions/ingestion-0001/source/source.mp4")
                stored = s3.objects[(bucket, key)]
                self.assertEqual(stored["Metadata"]["ingestion_id"], "ingestion-0001")
                self.assertNotIn("attempt_id", stored["Metadata"])

                expected_chunk_uri = store.uri_for_ingestion(
                    "chunks/00000000", "ingestion-0001"
                )
                chunk = store.put_bytes_for_ingestion(
                    b"chunk-payload",
                    "chunks/00000000",
                    "ingestion-0001",
                    session_directory,
                    scratch_root,
                    chunk_id="chunk-0001",
                )
                self.assertEqual(chunk["uri"], expected_chunk_uri)
                chunk_bucket, chunk_key = parse_artifact_uri(chunk["uri"])
                self.assertEqual(
                    chunk_key, "ingestions/ingestion-0001/chunks/00000000"
                )
                chunk_metadata = s3.objects[(chunk_bucket, chunk_key)]["Metadata"]
                self.assertEqual(chunk_metadata["ingestion_id"], "ingestion-0001")
                self.assertEqual(chunk_metadata["chunk_id"], "chunk-0001")
                self.assertNotIn("attempt_id", chunk_metadata)

                self.assertEqual(len(s3.upload_paths), 2)
                for upload_path in s3.upload_paths:
                    self.assertEqual(
                        os.path.commonpath((session_directory, os.path.realpath(upload_path))),
                        os.path.realpath(session_directory),
                    )
                    self.assertFalse(os.path.exists(upload_path))
                self.assertEqual(os.listdir(session_directory), [])

    def test_ingestion_upload_rejects_scratch_directory_outside_root(self):
        store = S3ArtifactStore(_S3(), "media-output")
        with tempfile.TemporaryDirectory() as parent:
            scratch_root = os.path.join(parent, "scratch")
            os.mkdir(scratch_root, 0o700)
            with tempfile.TemporaryDirectory() as outside:
                source = os.path.join(parent, "source.bin")
                with open(source, "wb") as stream:
                    stream.write(b"payload")
                with self.assertRaises(ScratchPathIdentityError):
                    store.put_file_for_ingestion(
                        source,
                        "source/source.mp4",
                        "ingestion-0002",
                        outside,
                        scratch_root,
                    )


if __name__ == "__main__":
    unittest.main()
