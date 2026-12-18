import hashlib
import json
import logging
import uuid

from video_streaming import settings


logger = logging.getLogger(__name__)

def _rebind_request_id_in_canvas(canvas, request_id, seen=None):
    """Replace provisional IDs in a prepared Celery canvas after idempotent submit."""
    if canvas is None:
        return
    if seen is None:
        seen = set()
    identity = id(canvas)
    if identity in seen:
        return
    seen.add(identity)

    kwargs = getattr(canvas, "kwargs", None)
    if isinstance(kwargs, dict) and "request_id" in kwargs:
        kwargs["request_id"] = request_id

    for attribute in ("tasks", "header", "body"):
        child = getattr(canvas, attribute, None)
        if isinstance(child, (list, tuple)):
            for item in child:
                _rebind_request_id_in_canvas(item, request_id, seen)
        elif child is not None and not isinstance(
                child, (str, bytes, dict)):
            _rebind_request_id_in_canvas(child, request_id, seen)


from celery import result as celery_result, chain, group, signature, \
    chord
from google.protobuf import reflection
from video_streaming.cache import RedisCache
from video_streaming.core.constants import CacheKeysTemplates, \
    PrimaryStatus
from video_streaming.core.services import S3Service
from video_streaming.ffmpeg import tasks
from video_streaming.ffmpeg.constants import VideoEncodingFormats, \
    InputType
from video_streaming.grpc import exceptions
from video_streaming.grpc.protos import streaming_pb2
from video_streaming.workflows.service import get_workflow_repository
from video_streaming.workflows.application import (
    SubmitJobCommand,
    SubmitJobService,
)
from video_streaming.grpc.authentication import get_request_principal


class CreateJobMixin(object):

    cache: RedisCache
    pb2: streaming_pb2

    def _get_format(self, output):
        encode_format = output.options.WhichOneof('encode_format')
        video_codec = None
        audio_codec = None

        if encode_format == VideoEncodingFormats.H264:
            video_codec, audio_codec = self._codec_names(
                format_cls=self.pb2.H264,
                video_codec_id=output.options.h264.video_codec,
                audio_codec_id=output.options.h264.audio_codec
            )
        elif encode_format == VideoEncodingFormats.HEVC:
            video_codec, audio_codec = self._codec_names(
                format_cls=self.pb2.Hevc,
                video_codec_id=output.options.hevc.video_codec,
                audio_codec_id=output.options.hevc.audio_codec
            )
        elif encode_format == VideoEncodingFormats.VP9:
            video_codec, audio_codec = self._codec_names(
                format_cls=self.pb2.Vp9,
                video_codec_id=output.options.vp9.video_codec,
                audio_codec_id=output.options.vp9.audio_codec
            )
        return encode_format, video_codec, audio_codec

    @staticmethod
    def _codec_names(
            format_cls: reflection.GeneratedProtocolMessageType,
            video_codec_id: int,
            audio_codec_id: int):
        video_codec = format_cls.VideoCodec.__dict__['_enum_type'].values[video_codec_id].name.lower()

        # 'libvpx-vp9' format due to the dashed line in the name, it is
        # defined as underline in the proto, so here just map it to correct name
        if video_codec == 'libvpx_vp9':
            video_codec = 'libvpx-vp9'

        audio_codec = format_cls.AudioCodec.__dict__['_enum_type'].values[audio_codec_id].name.lower()
        return video_codec.lower(), audio_codec

    def _build_durable_vod_request(self, request):
        """Translate the public protobuf request into the transport-neutral VOD shape.

        Keep protobuf and legacy Celery concerns at the gRPC boundary. The
        resulting mapping is safe to pass to the canonical plan builder; it
        deliberately excludes the raw webhook URL.
        """
        video = {
            "bucket": request.video.s3_input.bucket,
            "key": request.video.s3_input.key,
        }
        # Preserve the raw bucket-creation flag even when the optional
        # watermark object has no key; the authorization boundary must reject
        # unkeyed bucket-creation requests too.
        watermark = {
            "create_bucket": request.watermark.upload_to.create_bucket,
        }
        if request.watermark.s3_input.key.strip():
            watermark.update({
                "input_bucket": request.watermark.s3_input.bucket,
                "input_key": request.watermark.s3_input.key,
            })
        if request.watermark.upload_to.key.strip():
            watermark.update({
                "output_bucket": request.watermark.upload_to.bucket,
                "output_key": request.watermark.upload_to.key,
                "output_id": CacheKeysTemplates.WATERMARKED_VIDEO_OUTPUT_ID.format(
                    number=0
                ),
                "create_bucket": request.watermark.upload_to.create_bucket,
                "dont_replace": request.watermark.upload_to.dont_replace,
            })

        playlists = []
        for number, output in enumerate(request.playlists):
            if not output.upload_to.key or output.upload_to.key.isspace():
                # A partially configured output must reject the whole request.
                # Silently omitting it here would make the durable DAG smaller
                # than the legacy Celery graph built from the protobuf request.
                raise exceptions.S3KeyCanNotBeEmptyException
            encode_format, video_codec, audio_codec = self._get_format(output)
            if output.protocol == self.pb2.Protocol.HLS:
                protocol = "hls"
            elif output.protocol == self.pb2.Protocol.DASH:
                protocol = "dash"
            else:
                raise ValueError("unsupported VOD playlist protocol")

            playlists.append({
                "bucket": output.upload_to.bucket,
                "key": output.upload_to.key,
                "output_id": (
                    CacheKeysTemplates.WATERMARKED_PLAYLIST_OUTPUT_ID.format(
                        number=number
                    ) if output.use_watermark else
                    CacheKeysTemplates.PLAYLIST_OUTPUT_ID.format(number=number)
                ),
                "protocol": protocol,
                "quality_names": self._parse_quality_names(
                    output.options.quality_names
                ),
                "encode_format": encode_format,
                "video_codec": video_codec,
                "audio_codec": audio_codec,
                "fragmented": output.options.fmp4,
                "custom_qualities": self._parse_custom_qualities(
                    output.options.custom_qualities
                ),
                "use_watermark": output.use_watermark,
                "create_bucket": output.upload_to.create_bucket,
                "dont_replace": output.upload_to.dont_replace,
            })

        thumbnails = []
        for number, output in enumerate(request.thumbnails):
            if not output.upload_to.key or output.upload_to.key.isspace():
                # Keep durable and legacy representations all-or-nothing.
                raise exceptions.S3KeyCanNotBeEmptyException
            thumbnails.append({
                "bucket": output.upload_to.bucket,
                "key": output.upload_to.key,
                "output_id": (
                    CacheKeysTemplates.WATERMARKED_THUMBNAIL_OUTPUT_ID.format(
                        number=number
                    ) if output.use_watermark else
                    CacheKeysTemplates.THUMBNAIL_OUTPUT_ID.format(number=number)
                ),
                "thumbnail_time": output.thumbnail_time,
                "scale_width": output.options.scale_width,
                "scale_height": output.options.scale_height,
                "use_watermark": output.use_watermark,
                "create_bucket": output.upload_to.create_bucket,
                "dont_replace": output.upload_to.dont_replace,
            })

        return {
            "video": video,
            "watermark": watermark,
            "playlists": playlists,
            "thumbnails": thumbnails,
        }

    def _build_durable_vod_plan(
            self, job_id, request, webhook_secret_ref=None,
            webhook_signing_secret_ref=None):
        """Compile the public request into the complete, transport-neutral VOD DAG.

        Terminal output Stage keys retain legacy IDs (p0/wp0/t0/wt0/wv0) for
        status and output-revoke compatibility; every internal node is durable.
        """
        from video_streaming.workflows.vod_plan import build_vod_execution_plan
        return build_vod_execution_plan(
            job_id=job_id,
            request=self._build_durable_vod_request(request),
            webhook_secret_ref=webhook_secret_ref,
            webhook_signing_secret_ref=webhook_signing_secret_ref,
        )

    @staticmethod
    def _has_create_flag(output_bucket, *outputs):
        # check bucket has one create flag
        for output in outputs:
            if output.upload_to.bucket == output_bucket and \
                    output.upload_to.create_bucket:
                return True
        return False

    def _parse_quality_names(self, qualities):
        quality_names = []
        for idx in qualities:
            quality_names.append(
                (
                    self.pb2.
                    QualityName.
                    __dict__['_enum_type'].
                    values[idx].
                    name
                ).lower()[2:]
                # remove "r_" from the name
            )
        # sample : ["360p", "480p", "720p"]
        return quality_names

    @staticmethod
    def _parse_custom_qualities(qualities):
        custom_qualities = []
        for quality in qualities:

            size = None
            # width and height can not be zero
            if quality.size.width and quality.size.height:
                size = [quality.size.width, quality.size.height]

            bitrate = None
            # bitrate required one of (video, audio or overall) at least
            if quality.bitrate.overall or \
                    quality.bitrate.video or \
                    quality.bitrate.audio:
                bitrate = [
                    quality.bitrate.video or None,  # map 0 to None
                    quality.bitrate.audio or None,
                    quality.bitrate.overall or None
                ]

            # When size and bitrate are None, not append
            # quality_dict to the custom_qualities
            if not size and not bitrate:
                continue

            quality_dict = dict(
                size=size,
                bitrate=bitrate
            )
            custom_qualities.append(quality_dict)
        # sample : [dict(size=[256, 144], bitrate=[97280, 65536])]
        return custom_qualities

    def _append_playlists_tasks(
            self,
            request_id: str,
            playlists: streaming_pb2.PlaylistOutput,
            no_watermarked_tasks: list[chain],
            watermarked_tasks: list[chain],
            request_has_watermark: bool,
            no_watermarked_playlists_ids: list[str],
            watermarked_playlists_ids: list[str]):
        """initial processing tasks by playlists formats
        and chains them with upload task
        """
        for number, output in enumerate(playlists):
            if output.use_watermark and not request_has_watermark:
                raise exceptions.NoWatermarkToUseException

            if output.use_watermark:
                output_id: str = CacheKeysTemplates.WATERMARKED_PLAYLIST_OUTPUT_ID.format(
                    number=number)
            else:
                output_id: str = CacheKeysTemplates.PLAYLIST_OUTPUT_ID.format(
                    number=number)

            encode_format, video_codec, audio_codec = self._get_format(
                output)
            quality_names: list[str] = self._parse_quality_names(
                output.options.quality_names)
            custom_qualities: list[dict] = self._parse_custom_qualities(
                output.options.custom_qualities)

            # chain of create playlist and upload_directory
            chain_tasks = chain(
                # video_path will come from third level
                tasks.create_playlist.s(
                    s3_output_key=output.upload_to.key,
                    fragmented=output.options.fmp4,
                    # just for HLS type
                    encode_format=encode_format,
                    video_codec=video_codec,
                    audio_codec=audio_codec,
                    quality_names=quality_names,
                    custom_qualities=custom_qualities,
                    request_id=request_id,
                    output_id=output_id,
                    is_hls=output.protocol == self.pb2.Protocol.HLS,
                    legacy_video_consumer_key=(
                        output_id
                        if (
                            settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            and not output.use_watermark
                        )
                        else None
                    ),
                ),
                # directory will come from create playlist task and callback
                tasks.upload_directory.s(
                    s3_output_key=output.upload_to.key,
                    s3_output_bucket=output.upload_to.bucket,
                    request_id=request_id,
                    output_id=output_id,
                    protocol=("hls" if output.protocol == self.pb2.Protocol.HLS else "dash")
                ),
                tasks.call_webhook.s(
                    request_id=request_id, delivery_stage_key=output_id
                )
            )
            if output.use_watermark:
                watermarked_playlists_ids.append(output_id)
                watermarked_tasks.append(
                    chain_tasks)
            else:
                no_watermarked_playlists_ids.append(output_id)
                no_watermarked_tasks.append(
                    chain_tasks)

    def _append_thumbnails_tasks(
            self,
            request_id: str,
            thumbnails: streaming_pb2.ThumbnailOutput,
            no_watermarked_tasks: list[chain],
            watermarked_tasks: list[chain],
            request_has_watermark,
            no_watermarked_thumbnails_ids: list[str],
            watermarked_thumbnails_ids: list[str]):
        """initial processing tasks by thumbnails options
        and chains them with upload task
        """
        for number, output in enumerate(thumbnails):
            if output.use_watermark and not request_has_watermark:
                raise exceptions.NoWatermarkToUseException

            if output.use_watermark:
                output_id: str = CacheKeysTemplates.WATERMARKED_THUMBNAIL_OUTPUT_ID.format(
                    number=number)
            else:
                output_id: str = CacheKeysTemplates.THUMBNAIL_OUTPUT_ID.format(
                    number=number)

            # chain of create generate_thumbnail and upload_file and callback
            chain_tasks = chain(
                # video_path will come from third level
                tasks.generate_thumbnail.s(
                    s3_output_key=output.upload_to.key,
                    request_id=request_id,
                    output_id=output_id,
                    thumbnail_time=output.thumbnail_time,
                    scale_width=output.options.scale_width,
                    scale_height=output.options.scale_height,
                    legacy_video_consumer_key=(
                        output_id
                        if (
                            settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            and not output.use_watermark
                        )
                        else None
                    ),
                ),
                # file_path will come from generate_thumbnail task
                tasks.upload_file.s(
                    s3_output_key=output.upload_to.key,
                    s3_output_bucket=output.upload_to.bucket,
                    request_id=request_id,
                    output_id=output_id
                ),
                tasks.call_webhook.s(
                    request_id=request_id, delivery_stage_key=output_id
                )
            )

            if output.use_watermark:
                watermarked_thumbnails_ids.append(output_id)
                watermarked_tasks.append(
                    chain_tasks)
            else:
                no_watermarked_thumbnails_ids.append(output_id)
                no_watermarked_tasks.append(
                    chain_tasks)

    def _apply_job(
            self,
            request_id,
            ordered_levels):

        chain_items = []
        for level_tasks in ordered_levels:
            if not level_tasks:
                continue
            # A singleton group is not a useful parallel boundary and can
            # discard the preceding result when Celery links groups/chords.
            # Keep serial stages as signatures; use groups only for fan-out.
            if len(level_tasks) == 1:
                chain_items.append(level_tasks[0])
            else:
                chain_items.append(group(*level_tasks))

        job = chain(*chain_items)

        # set first primary status as QUEUING_CHECKS
        self.cache.set(
            CacheKeysTemplates.PRIMARY_STATUS.format(
                request_id=request_id),
            PrimaryStatus.QUEUING_CHECKS
        )

        # apply tasks
        result = job.apply_async()

        # is GroupResult or AsyncResult
        # if len(ordered_levels[-1]) > 1:
        #     result: celery_result.GroupResult
        #     result.save()

        # saving celery result id of the request
        self.cache.set(
            CacheKeysTemplates.REQUEST_RESULT_ID.format(
                request_id=request_id
            ),
            str(result.id)
        )

    def _job_response(self, request_id):
        response = self.pb2.JobResponse()
        response.tracking_id = request_id
        return response

    @staticmethod
    def _validate_output_bucket(output):
        """when output bucket is filled and has create flag,
        then check the output bucket is compatible with s3
        """
        if output.upload_to.bucket \
            and output.upload_to.create_bucket \
            and not S3Service.validate_bucket_name(
                output.upload_to.bucket):
            raise exceptions.BucketNameIsNotValidException

    @staticmethod
    def _validate_output_key(output):
        """check the output key is filled"""
        if output.upload_to.key.isspace():
            raise exceptions.S3KeyCanNotBeEmptyException

    @staticmethod
    def _has_any_output(*outputs):
        # print(outputs)
        return any(output.upload_to.key and not output.upload_to.key.isspace() for output in outputs)

    def _create_job(self, request, context):
        principal = get_request_principal()
        SubmitJobService.authorize(
            principal,
            request.project_id or None,
            request.project_revision_id or None,
        )
        request_id: str = str(uuid.uuid4())
        logger.info(
            "Accepted video job",
            extra={"job_id": request_id},
        )

        first_level: list = []
        second_level: list = []
        third_level: list = []
        fourth_level: list = []
        fifth_level: list = []
        no_watermarked_tasks: list = []
        watermarked_tasks: list = []
        watermarked_outputs_ids: list[str] = []
        watermarked_playlists_ids: list[str] = []
        watermarked_thumbnails_ids: list[str] = []
        no_watermarked_playlists_ids: list[str] = []
        no_watermarked_thumbnails_ids: list[str] = []
        request_has_watermark: bool = bool(
            request.watermark.s3_input.key
            and not request.watermark.s3_input.key.isspace()
        )
        upload_watermarked_video: bool = bool(
            request.watermark.upload_to.key
            and not request.watermark.upload_to.key.isspace()
        )
        if upload_watermarked_video and not request_has_watermark:
            raise exceptions.NoWatermarkToUseException
        watermark_is_consumed = request_has_watermark and (
            upload_watermarked_video
            or any(output.use_watermark for output in request.playlists)
            or any(output.use_watermark for output in request.thumbnails)
        )
        watermarked_video_output_id: str = CacheKeysTemplates. \
            WATERMARKED_VIDEO_OUTPUT_ID.format(number=0)
        request_outputs: list = [
            *request.playlists,
            *request.thumbnails,
            request.watermark]
        request_inputs: tuple = (
            (0, request.video, InputType.VIDEO_INPUT),
            (1, request.watermark, InputType.WATERMARK_INPUT),
        )

        # For strings in proto3, the default value is the empty string
        # check input key to not be empty string
        if not request.video.s3_input.key or request.video.s3_input.key.isspace():
            raise exceptions.S3KeyCanNotBeEmptyException

        input_specs = []
        for input_number, input_object, input_type in request_inputs:
            if (
                    settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                    and input_type == InputType.WATERMARK_INPUT
                    and not watermark_is_consumed):
                continue
            if not input_object.s3_input.key or input_object.s3_input.key.isspace():
                # watermark is optional input, skip it if empty
                continue
            source_bucket = input_object.s3_input.bucket
            source_key = input_object.s3_input.key
            if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
                source_file_name = source_key.rpartition("/")[2]
                if (
                        not source_bucket
                        or len(source_bucket) > 255
                        or "/" in source_bucket
                        or "\\" in source_bucket
                        or len(source_key.encode("utf-8")) > 1024
                        or not source_file_name
                        or source_file_name in (".", "..")
                        or len(source_file_name.encode("utf-8")) > 255
                        or "\\" in source_file_name):
                    raise ValueError("invalid legacy input source reference")
            input_specs.append({
                "input_number": input_number,
                "input_type": input_type,
                "bucket_name": source_bucket,
                "object_key": source_key,
            })
            if not settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
                first_level.append(
                    tasks.check_input_key.s(
                        s3_input_key=input_object.s3_input.key,
                        s3_input_bucket=input_object.s3_input.bucket,
                        request_id=request_id,
                        input_type=input_type)
                )
                third_level.append(
                    chain(
                        tasks.download_input.s(
                            request_id=request_id,
                            s3_input_key=input_object.s3_input.key,
                            s3_input_bucket=input_object.s3_input.bucket,
                            input_number=input_number,
                            input_type=input_type)
                        ,
                        tasks.analyze_input.s(
                            request_id=request_id,
                            input_number=input_number,
                            input_type=input_type)
                    )
                )

        fourth_level.append(
            tasks.inputs_funnel.s(request_id=request_id)
        )

        # is there any defined output
        if not self._has_any_output(*request_outputs):
            raise exceptions.OneOutputIsRequiredException(
                context=context)

        # check output keys are not empty and bucket names
        # are compatible with s3
        output_buckets: list[str] = []
        output_locations: list[tuple] = []
        for output in request_outputs:
            if not output.upload_to.key or output.upload_to.key.isspace():
                continue

            self._validate_output_bucket(output)

            # to use for getting unique output buckets names
            output_buckets.append(output.upload_to.bucket)

            # to use for checking duplicate output locations
            output_locations.append(
                (output.upload_to.bucket, output.upload_to.key))

            if output.upload_to.dont_replace:
                # check to can be replace output
                # when output key is already exist
                second_level.append(
                    tasks.check_output_key.s(
                        s3_output_key=output.upload_to.key,
                        s3_output_bucket=output.upload_to.bucket,
                        s3_dont_replace=output.upload_to.dont_replace,
                        request_id=request_id
                    )
                )

        # check duplicate output locations in current request
        if len(output_locations) != len(set(output_locations)):
            raise exceptions.DuplicateOutputLocationsException

        # check unique output buckets are exist on the cloud or
        # create them if has one create flag ,as first level tasks
        for bucket in set(output_buckets):
            # search bucket has one create flag
            s3_create_bucket = self._has_create_flag(
                bucket, *request_outputs)

            first_level.append(
                tasks.check_output_bucket.s(
                    s3_output_bucket=bucket,
                    s3_create_bucket=s3_create_bucket,
                    request_id=request_id
                )
            )

        # initial processing tasks by output formats
        # and chains them with upload task
        self._append_playlists_tasks(
            request_id=request_id,
            playlists=request.playlists,
            no_watermarked_tasks=no_watermarked_tasks,
            watermarked_tasks=watermarked_tasks,
            request_has_watermark=request_has_watermark,
            no_watermarked_playlists_ids=no_watermarked_playlists_ids,
            watermarked_playlists_ids=watermarked_playlists_ids)
        watermarked_outputs_ids.extend(watermarked_playlists_ids)

        self._append_thumbnails_tasks(
            request_id=request_id,
            thumbnails=request.thumbnails,
            no_watermarked_tasks=no_watermarked_tasks,
            watermarked_tasks=watermarked_tasks,
            request_has_watermark=request_has_watermark,
            no_watermarked_thumbnails_ids=no_watermarked_thumbnails_ids,
            watermarked_thumbnails_ids=watermarked_thumbnails_ids)
        watermarked_outputs_ids.extend(watermarked_thumbnails_ids)

        # add all no watermarked outputs to fifth_level
        fifth_level.extend(no_watermarked_tasks)

        # update watermarked_tasks
        if request_has_watermark and upload_watermarked_video:
            watermarked_outputs_ids.append(watermarked_video_output_id)
            watermarked_tasks.append(
                chain(
                    # file_path will come from add_watermark task
                    tasks.upload_file.s(
                        s3_output_key=request.watermark.upload_to.key,
                        s3_output_bucket=request.watermark.upload_to.bucket,
                        request_id=request_id,
                        output_id=watermarked_video_output_id
                    ),
                    tasks.call_webhook.s(
                        request_id=request_id,
                        delivery_stage_key=watermarked_video_output_id,
                    )
                )
            )

        # Register every original-input reader before the output fan-out starts.
        video_consumer_keys = list(
            no_watermarked_playlists_ids + no_watermarked_thumbnails_ids
        )
        watermark_consumer_keys = []
        if request_has_watermark and watermarked_tasks:
            video_consumer_keys.append("watermark-transform")
            watermark_consumer_keys.append("watermark-transform")
        if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
            if not video_consumer_keys:
                raise RuntimeError(
                    "scratch mode requires at least one video input consumer"
                )
            fourth_level[0].kwargs.update({
                "legacy_video_consumer_keys": video_consumer_keys,
                "legacy_watermark_consumer_keys": watermark_consumer_keys,
            })

        # append add_watermark task to fifth_level
        if request_has_watermark and watermarked_tasks:
            fifth_level.append(
                chain(
                    # video_path and watermark_path
                    # will come from previous level
                    tasks.add_watermark.s(
                        s3_output_key=request.watermark.upload_to.key,
                        request_id=request_id,
                        output_id=watermarked_video_output_id,
                        legacy_video_consumer_key=(
                            "watermark-transform"
                            if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            else None
                        ),
                        legacy_watermark_consumer_key=(
                            "watermark-transform"
                            if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            else None
                        ),
                    ),
                    # add all watermarked outputs
                    group(*watermarked_tasks)
                )
            )

        request_for_hash = self.pb2.JobRequest()
        request_for_hash.CopyFrom(request)
        request_for_hash.idempotency_key = ""
        request_hash = hashlib.sha256(
            request_for_hash.SerializeToString(deterministic=True)
        ).hexdigest()
        client_idempotency_key = request.idempotency_key.strip()
        durable_idempotency_key = client_idempotency_key or request_id
        # Encrypt callback material before opening the Job transaction. Only
        # the opaque reference enters the immutable plan; ciphertext is
        # persisted atomically with Job/Workflow/Stages by create_job().
        webhook_envelopes = []
        webhook_secret_ref = None
        webhook_signing_secret_ref = None
        if request.webhook_signing_secret and not request.webhook_url.strip():
            raise exceptions.WebhookSigningSecretInvalidException(
                message="webhook_signing_secret requires webhook_url"
            )
        if request.webhook_signing_secret:
            signing_bytes = request.webhook_signing_secret.encode("utf-8")
            if not 32 <= len(signing_bytes) <= 16 * 1024:
                raise exceptions.WebhookSigningSecretInvalidException(
                    message=(
                        "webhook_signing_secret must contain 32 to 16384 UTF-8 bytes"
                    )
                )
        if request.webhook_url and request.webhook_url.strip():
            from video_streaming.security.secret_store import (
                SecretContext, prepare_secret,
            )
            from video_streaming.workflows.secret_runtime import (
                get_workflow_secret_key_provider,
            )
            webhook_envelope = prepare_secret(
                request.webhook_url,
                SecretContext(
                    job_id=request_id,
                    tenant_id=principal.tenant_id,
                    issuer=principal.issuer,
                    subject=principal.subject,
                    purpose="webhook.callback",
                ),
                get_workflow_secret_key_provider(),
            )
            webhook_envelopes.append(webhook_envelope)
            webhook_secret_ref = webhook_envelope.secret_id
            if request.webhook_signing_secret:
                signing_envelope = prepare_secret(
                    request.webhook_signing_secret,
                    SecretContext(
                        job_id=request_id,
                        tenant_id=principal.tenant_id,
                        issuer=principal.issuer,
                        subject=principal.subject,
                        purpose="webhook.signing",
                    ),
                    get_workflow_secret_key_provider(),
                )
                webhook_envelopes.append(signing_envelope)
                webhook_signing_secret_ref = signing_envelope.secret_id

        # Compile all preflight, input, processing, upload and callback nodes.
        # The repository derives Stage rows and dependency edges atomically.
        execution_plan = self._build_durable_vod_plan(
            request_id, request,
            webhook_secret_ref=webhook_secret_ref,
            webhook_signing_secret_ref=webhook_signing_secret_ref,
        )

        submission = SubmitJobService(
            get_workflow_repository()
        ).execute(
            SubmitJobCommand(
                job_id=request_id,
                idempotency_key=durable_idempotency_key,
                request_hash=request_hash,
                reference_id=request.reference_id,
                execution_plan=execution_plan,
                execution_backend=(
                    "durable_vod_v1" if
                    settings.WORKFLOW_DURABLE_DISPATCH_ENABLED
                    else "legacy_celery"
                ),
                enqueue_dispatch=settings.WORKFLOW_DURABLE_DISPATCH_ENABLED,
                outbox_dedupe_key=(
                    "workflow.dispatch:{}".format(request_id)
                    if settings.WORKFLOW_DURABLE_DISPATCH_ENABLED else None
                ),
                principal=principal,
                project_id=request.project_id or None,
                project_revision_id=request.project_revision_id or None,
                secret_envelopes=webhook_envelopes,
                quota_enforcement_enabled=(
                    settings.TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED
                ),
                metadata={
                    "reference_id": request.reference_id,
                    "output_count": sum(
                        node["operation"] in (
                            "video.output.upload_directory",
                            "video.output.upload_file",
                        )
                        for node in execution_plan["nodes"]
                    ),
                    "result_details": {
                        "reference_id": request.reference_id,
                        "total_checks": (
                            len(input_specs) + len(first_level) + len(second_level)
                            if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            else len(first_level) + len(second_level)
                        ),
                        "total_inputs": (
                            len(input_specs)
                            if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                            else len(third_level)
                        ),
                        "total_outputs": (
                            len(no_watermarked_tasks) + len(watermarked_tasks)
                        ),
                        "total_playlists": len(request.playlists),
                        "total_thumbnails": len(request.thumbnails),
                        "watermarked_outputs_ids": list(watermarked_outputs_ids),
                        "watermarked_playlists_ids": list(watermarked_playlists_ids),
                        "watermarked_thumbnails_ids": list(watermarked_thumbnails_ids),
                        "no_watermarked_playlists_ids": list(no_watermarked_playlists_ids),
                        "no_watermarked_thumbnails_ids": list(no_watermarked_thumbnails_ids),
                    },
                },
            )
        )
        persisted_request_id = submission.job_id
        is_new_job = submission.created
        if persisted_request_id != request_id:
            for level in (
                    first_level, second_level, third_level,
                    fourth_level, fifth_level):
                for canvas in level:
                    _rebind_request_id_in_canvas(
                        canvas, persisted_request_id
                    )
            request_id = persisted_request_id
        if (
                settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                and not settings.WORKFLOW_DURABLE_DISPATCH_ENABLED):
            source_specs = []
            for input_spec in input_specs:
                source_reference = {
                    "bucket_name": input_spec["bucket_name"],
                    "object_key": input_spec["object_key"],
                    "file_name": input_spec["object_key"].rpartition("/")[2],
                    "input_type": input_spec["input_type"],
                }
                source_specs.append({
                    "stage_key": "legacy-input:{}:{}:download:0".format(
                        input_spec["input_type"], input_spec["input_number"]
                    ),
                    "task_family": "DOWNLOAD_INPUT",
                    "source_ref_sha256": hashlib.sha256(
                        "\0".join((
                            input_spec["input_type"].strip().lower(),
                            input_spec["bucket_name"],
                            input_spec["object_key"],
                        )).encode("utf-8")
                    ).hexdigest(),
                    "source_reference": source_reference,
                })
            batch = get_workflow_repository().create_legacy_task_executions(
                persisted_request_id, source_specs
            )
            for input_spec, execution in zip(
                    input_specs, batch["executions"]):
                execution_kwargs = (
                    {"legacy_video_execution_id": execution["id"]}
                    if input_spec["input_type"] == InputType.VIDEO_INPUT
                    else {"legacy_watermark_execution_id": execution["id"]}
                )
                first_level.append(
                    tasks.check_input_key.s(
                        request_id=persisted_request_id,
                        input_type=input_spec["input_type"],
                        **execution_kwargs,
                    )
                )
                third_level.append(
                    chain(
                        tasks.download_input.s(
                            request_id=persisted_request_id,
                            input_number=input_spec["input_number"],
                            input_type=input_spec["input_type"],
                            **execution_kwargs,
                        ),
                        tasks.analyze_input.s(
                            request_id=persisted_request_id,
                            input_number=input_spec["input_number"],
                            input_type=input_spec["input_type"],
                        ),
                    )
                )
            if not is_new_job and not batch["created_any"]:
                return self._job_response(persisted_request_id)
        elif not is_new_job:
            return self._job_response(persisted_request_id)

        job_details = dict(
            reference_id=request.reference_id,
            total_checks=(
                len(input_specs) + len(first_level)
                if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                else len(first_level)
            ) + len(second_level),
            total_inputs=(
                len(input_specs)
                if settings.WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED
                else len(third_level)
            ),
            total_outputs=len(no_watermarked_tasks) + len(watermarked_tasks),
            total_playlists=len(request.playlists),
            total_thumbnails=len(request.thumbnails),
            watermarked_outputs_ids=watermarked_outputs_ids,
            watermarked_playlists_ids=watermarked_playlists_ids,
            watermarked_thumbnails_ids=watermarked_thumbnails_ids,
            no_watermarked_playlists_ids=no_watermarked_playlists_ids,
            no_watermarked_thumbnails_ids=no_watermarked_thumbnails_ids
        )
        # Redis contains status metadata only. Callback destinations are
        # encrypted in the workflow database and resolved by the IAM worker.

        # saving job details
        self.cache.set(
            CacheKeysTemplates.JOB_DETAILS.format(
                request_id=request_id
            ),
            json.dumps(job_details))

        ordered_levels = [
            first_level,  # checks
            second_level,  # checks

            third_level,  # downloads
            fourth_level,  # wait

            fifth_level  # outputs
        ]

        # With the durable feature gate enabled, CreateJob and its initial
        # plan-dispatch intent were committed atomically above. The scheduled
        # outbox relay owns broker publication; never also enqueue the legacy
        # Celery graph for the same Job.
        if not settings.WORKFLOW_DURABLE_DISPATCH_ENABLED:
            self._apply_job(request_id, ordered_levels)
        return self._job_response(request_id)
