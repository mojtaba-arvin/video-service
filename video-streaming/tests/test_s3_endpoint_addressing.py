import unittest
from unittest.mock import patch

from video_streaming import settings
from video_streaming.workflows import tasks


class S3EndpointAddressingTests(unittest.TestCase):
    def test_custom_s3_endpoint_uses_path_style_addressing(self):
        with patch.object(settings, "S3_ENDPOINT_URL", "http://s3mock:9090"), \
             patch.object(settings, "S3_DEFAULT_OUTPUT_BUCKET_NAME", "video-output"), \
             patch("boto3.client") as s3_client:
            tasks._build_artifact_store()

        kwargs = s3_client.call_args.kwargs
        self.assertEqual(kwargs["endpoint_url"], "http://s3mock:9090")
        self.assertEqual(kwargs["config"].s3["addressing_style"], "path")
