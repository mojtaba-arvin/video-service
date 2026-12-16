"""Tests for path-free S3 downloads into caller-owned descriptors."""
from io import BytesIO
import unittest
from unittest.mock import Mock

from video_streaming.core.services.s3 import S3Service


class S3FileObjectDownloadTests(unittest.TestCase):
    def test_download_writes_to_caller_owned_file_object(self):
        service = S3Service.__new__(S3Service)
        service.transfer_config = object()
        client = Mock()

        def write_object(**kwargs):
            kwargs["Fileobj"].write(b"streamed object")
        client.download_fileobj.side_effect = write_object
        service.client = client
        target = BytesIO()

        result = service.download_to_fileobj(
            "source/video.mp4",
            target,
            bucket_name="input-bucket",
            extra_args={"VersionId": "v1"},
            callback="progress",
            config="transfer-config",
        )

        self.assertTrue(result)
        self.assertEqual(target.getvalue(), b"streamed object")
        client.download_fileobj.assert_called_once_with(
            Bucket="input-bucket",
            Key="source/video.mp4",
            Fileobj=target,
            ExtraArgs={"VersionId": "v1"},
            Callback="progress",
            Config="transfer-config",
        )

    def test_download_rejects_non_writable_file_objects(self):
        service = S3Service.__new__(S3Service)
        with self.assertRaises(ValueError):
            service.download_to_fileobj("source/video.mp4", None)

    def test_download_delegates_storage_errors_to_existing_handler(self):
        service = S3Service.__new__(S3Service)
        service.transfer_config = object()
        service.client = Mock()
        service.client.download_fileobj.side_effect = OSError("storage unavailable")
        service._exception_handler = Mock(return_value=None)
        target = BytesIO()

        result = service.download_to_fileobj("source/video.mp4", target)

        self.assertIsNone(result)
        service._exception_handler.assert_called_once()
