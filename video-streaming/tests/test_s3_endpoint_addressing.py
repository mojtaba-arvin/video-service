from unittest.mock import patch

from video_streaming import settings
from video_streaming.workflows import tasks


def test_custom_s3_endpoint_uses_path_style_addressing():
    with patch.object(settings, "S3_ENDPOINT_URL", "http://s3mock:9090"), \
         patch.object(settings, "S3_DEFAULT_OUTPUT_BUCKET_NAME", "video-output"), \
         patch("boto3.client") as s3_client:
        tasks._build_artifact_store()

    kwargs = s3_client.call_args.kwargs
    assert kwargs["endpoint_url"] == "http://s3mock:9090"
    assert kwargs["config"].s3["addressing_style"] == "path"
