"""
settings
"""
import os
from decouple import Config, RepositoryEnv
from video_streaming.env_config import ENV_FILE_PATH

env_config = Config(RepositoryEnv(ENV_FILE_PATH))
PROJECT_NAME = "video_streaming"

##################################################
#   celery                                       #
##################################################

#: Only add pickle to this list if your broker is secured
#: from unwanted access (see userguide/security.html)

CELERY_BROKER_URL = env_config.get(
    "CELERY_BROKER_URL",
    default="",
    cast=str)
CELERY_RESULT_BACKEND = env_config.get(
    "CELERY_RESULT_BACKEND",
    default="",
    cast=str)
CELERY_ACCEPT_CONTENT = ['application/json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_BROKER_HEARTBEAT = 60


# load task modules from modules
AUTO_DISCOVER_TASKS = [
    f'{PROJECT_NAME}.core',
    f'{PROJECT_NAME}.grpc',
    f'{PROJECT_NAME}.ffmpeg',
    f'{PROJECT_NAME}.workflows',
]

BASE_TASK_CLASS = 'video_streaming.core.tasks:BaseTask'
TASK_RETRY_BACKOFF_MAX = env_config.get(
    "TASK_RETRY_BACKOFF_MAX",
    default=10,
    cast=int)
TASK_RETRY_FFMPEG_COMMAND_MAX = env_config.get(
    "TASK_RETRY_FFMPEG_COMMAND_MAX",
    default=1,
    cast=int)

# Bound webhook delivery network waits. Retries remain owned by Celery.
WEBHOOK_CONNECT_TIMEOUT_SECONDS = env_config.get(
    "WEBHOOK_CONNECT_TIMEOUT_SECONDS",
    default=3.0,
    cast=float)

WEBHOOK_READ_TIMEOUT_SECONDS = env_config.get(
    "WEBHOOK_READ_TIMEOUT_SECONDS",
    default=10.0,
    cast=float)

# Only test/development harnesses may send callbacks to loopback. Private,
# link-local and metadata destinations remain blocked in every mode.
WEBHOOK_ALLOW_LOOPBACK_CALLBACKS = env_config.get(
    "WEBHOOK_ALLOW_LOOPBACK_CALLBACKS",
    default=False,
    cast=bool)

if WEBHOOK_CONNECT_TIMEOUT_SECONDS <= 0:
    raise ValueError("WEBHOOK_CONNECT_TIMEOUT_SECONDS must be greater than zero")
if WEBHOOK_READ_TIMEOUT_SECONDS <= 0:
    raise ValueError("WEBHOOK_READ_TIMEOUT_SECONDS must be greater than zero")

##################################################
#    Tasks Default Parameters                    #
##################################################

# HLS or MPEG-Dash
DEFAULT_PLAYLIST_IS_HLS = env_config.get(
    "DEFAULT_PLAYLIST_IS_HLS",
    default=env_config.get(
        "DEBUG_PLAYLIST_IS_HLS",
        default=True,
        cast=bool),
    cast=bool)

# to use fmp4 segment type in HLS playlist
DEFAULT_SEGMENT_TYPE_IS_FMP4 = env_config.get(
    "DEFAULT_SEGMENT_TYPE_IS_FMP4",
    default=True,
    cast=bool)

# Check if s3_output_key is already exist, ignore the task
DONT_REPLACE_OUTPUT = env_config.get(
    "DONT_REPLACE_OUTPUT",
    default=True,
    cast=bool)

# Create the output bucket If not exist
CREATE_OUTPUT_BUCKET = env_config.get(
    "CREATE_OUTPUT_BUCKET",
    default=True,
    cast=bool)

# The encode format of playlist,
# e.g "h264", "hevc" or "vp9"
DEFAULT_ENCODE_FORMAT = env_config.get(
    "DEFAULT_ENCODE_FORMAT",
    default="h264",
    cast=str)


##################################################
#    S3 Object Storage                           #
##################################################

"""
Setup s3 client
"""

S3_ENDPOINT_URL = env_config.get(
    "S3_ENDPOINT_URL",
    default="",
    cast=str)
S3_ACCESS_KEY_ID = env_config.get(
    "S3_ACCESS_KEY_ID",
    default="",
    cast=str)
S3_SECRET_ACCESS_KEY = env_config.get(
    "S3_SECRET_ACCESS_KEY",
    default="",
    cast=str)
S3_REGION_NAME = env_config.get(
    "S3_REGION_NAME",
    default=None,
    cast=str)
S3_IS_SECURE = env_config.get(
    "S3_IS_SECURE",
    default=False,
    cast=bool)

"""
Default bucket names
"""

S3_DEFAULT_BUCKET = env_config.get(
    "S3_DEFAULT_BUCKET",
    default="",
    cast=str)
S3_DEFAULT_INPUT_BUCKET_NAME = env_config.get(
    "S3_DEFAULT_INPUT_BUCKET_NAME",
    default=S3_DEFAULT_BUCKET,
    cast=str)
S3_DEFAULT_OUTPUT_BUCKET_NAME = env_config.get(
    "S3_DEFAULT_OUTPUT_BUCKET_NAME",
    default=S3_DEFAULT_BUCKET,
    cast=str)

"""
Configuration object for managed S3 transfers
"""

# The transfer size threshold for which multipart uploads, downloads,
# and copies will automatically be triggered.
S3_TRANSFER_MULTIPART_THRESHOLD = env_config.get(
    "S3_TRANSFER_MULTIPART_THRESHOLD",
    default=8 * 1024 * 1024,  # 8MB
    cast=int)

# The maximum number of threads that will be making requests to perform
# a transfer. If use_threads is set to False, the value provided is
# ignored as the transfer will only ever use the main thread.
S3_TRANSFER_MAX_CONCURRENCY = env_config.get(
    "S3_TRANSFER_MAX_CONCURRENCY",
    default=10,
    cast=int)

# The partition size of each part for a multipart transfer.
S3_TRANSFER_MULTIPART_CHUNKSIZE = env_config.get(
    "S3_TRANSFER_MULTIPART_CHUNKSIZE",
    default=8 * 1024 * 1024,  # 8MB
    cast=int)

# The number of download attempts that will be retried upon errors
# with downloading an object in S3. Note that these retries account
# for errors that occur when streaming down the data from s3
# (i.e. socket errors and read timeouts that occur after receiving
# an OK response from s3). Other retryable exceptions such as
# throttling errors and 5xx errors are already retried by botocore
# (this default is 5). This does not take into account the number
# of exceptions retried by botocore.
S3_TRANSFER_NUM_DOWNLOAD_ATTEMPTS = env_config.get(
    "S3_TRANSFER_NUM_DOWNLOAD_ATTEMPTS",
    default=5,
    cast=int)

# The maximum amount of read parts that can be queued in memory to be
# written for a download. The size of each of these read parts is at
# most the size of io_chunksize.
S3_TRANSFER_MAX_IO_QUEUE = env_config.get(
    "S3_TRANSFER_MAX_IO_QUEUE",
    default=100,
    cast=int)

# The max size of each chunk in the io queue. Currently, this is size
# used when read is called on the downloaded stream as well.
S3_TRANSFER_IO_CHUNKSIZE = env_config.get(
    "S3_TRANSFER_IO_CHUNKSIZE",
    default=256 * 1024,  # 256KB
    cast=int)

# If True, threads will be used when performing S3 transfers. If False,
# no threads will be used in performing transfers: all logic will be ran
# in the main thread.
S3_TRANSFER_USE_THREADS = env_config.get(
    "S3_TRANSFER_USE_THREADS",
    default=True,
    cast=bool)

##################################################
#    File System                                 #
##################################################

# temporary directory of downloaded videos
TMP_DOWNLOADED_DIR = env_config.get(
    "TMP_DOWNLOADED_DIR",
    default="",
    cast=str)
# temporary directory of processed videos
TMP_PROCESSED_DIR = env_config.get(
    "TMP_PROCESSED_DIR",
    default="",
    cast=str)

# Optional dedicated filesystem root for private durable-workflow Attempt scratch.
# An empty value uses the system temporary directory; this does not enforce quota.
WORKFLOW_ATTEMPT_SCRATCH_ROOT = env_config.get(
    "WORKFLOW_ATTEMPT_SCRATCH_ROOT", default="", cast=str
).strip()
if WORKFLOW_ATTEMPT_SCRATCH_ROOT and not os.path.isabs(WORKFLOW_ATTEMPT_SCRATCH_ROOT):
    raise ValueError("WORKFLOW_ATTEMPT_SCRATCH_ROOT must be an absolute path")
# Optional sampled allocation telemetry for durable Attempt-owned scratch.
# This is best-effort observation only and never enforces a disk quota.
WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED = env_config.get(
    "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED", default=False, cast=bool
)
WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS = env_config.get(
    "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS",
    default=10.0,
    cast=float,
)
if not 0.1 <= WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS <= 300:
    raise ValueError(
        "WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS must be between 0.1 and 300"
    )

# Optional dedicated root for session-owned incremental-ingestion assembly.
# This is separate from Attempt scratch because ingestion sessions have no
# WorkflowNodeContext.attempt_id. The directory must be provisioned in advance.
WORKFLOW_INGESTION_SCRATCH_ROOT = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_ROOT", default="", cast=str
).strip()
if WORKFLOW_INGESTION_SCRATCH_ROOT and not os.path.isabs(WORKFLOW_INGESTION_SCRATCH_ROOT):
    raise ValueError("WORKFLOW_INGESTION_SCRATCH_ROOT must be an absolute path")

# Dedicated root for legacy Celery task scratch. It is intentionally separate
# from Attempt and Ingestion scratch and must be provisioned on every worker host.
WORKFLOW_LEGACY_TASK_SCRATCH_ROOT = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_ROOT", default="", cast=str
).strip()
if WORKFLOW_LEGACY_TASK_SCRATCH_ROOT and not os.path.isabs(WORKFLOW_LEGACY_TASK_SCRATCH_ROOT):
    raise ValueError("WORKFLOW_LEGACY_TASK_SCRATCH_ROOT must be an absolute path")
# Task-path opt-in is separate from cleanup/reaper opt-in. Keep false until
# download, analysis, output consumers and owning-host recovery are all accepted.
WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED", default=False, cast=bool
)

##################################################
#    FFmpeg                                      #
##################################################

FFPROBE_BIN_PATH = env_config.get(
    "FFPROBE_BIN_PATH",
    default="/usr/local/bin/ffprobe",
    cast=str)

# Independent wall-time budget for metadata validation subprocesses.
FFPROBE_TIMEOUT_SECONDS = env_config.get(
    "FFPROBE_TIMEOUT_SECONDS",
    default=30,
    cast=int)

if FFPROBE_TIMEOUT_SECONDS <= 0:
    raise ValueError("FFPROBE_TIMEOUT_SECONDS must be greater than zero")
FFMPEG_BIN_PATH = env_config.get(
    "FFMPEG_BIN_PATH",
    default="/usr/local/bin/ffmpeg",
    cast=str)

# Attempt-scoped cgroup v2 enforcement is opt-in until Linux runtime
# acceptance has verified delegated controllers and production limits.
ATTEMPT_CGROUP_V2_ENABLED = env_config.get(
    "ATTEMPT_CGROUP_V2_ENABLED", default=False, cast=bool)
ATTEMPT_CGROUP_V2_ROOT = env_config.get(
    "ATTEMPT_CGROUP_V2_ROOT", default="", cast=str)
# Stable identity shared by the worker and supervisor on one host. It must
# differ between hosts because cgroup roots are local, not fleet-global.
ATTEMPT_CGROUP_V2_WORKER_ID = env_config.get(
    "ATTEMPT_CGROUP_V2_WORKER_ID", default="", cast=str)
ATTEMPT_CGROUP_V2_CPU_MAX = env_config.get(
    "ATTEMPT_CGROUP_V2_CPU_MAX", default="100000 100000", cast=str)
ATTEMPT_CGROUP_V2_MEMORY_MAX_BYTES = env_config.get(
    "ATTEMPT_CGROUP_V2_MEMORY_MAX_BYTES",
    default=2 * 1024 * 1024 * 1024, cast=int)
ATTEMPT_CGROUP_V2_PIDS_MAX = env_config.get(
    "ATTEMPT_CGROUP_V2_PIDS_MAX", default=64, cast=int)
ATTEMPT_CGROUP_V2_EXECUTABLE = env_config.get(
    "ATTEMPT_CGROUP_V2_EXECUTABLE",
    default="/usr/local/bin/video-cgroup-exec", cast=str)
ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS = env_config.get(
    "ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS", default=5.0, cast=float)

worker_identity = ATTEMPT_CGROUP_V2_WORKER_ID.strip()
if worker_identity and (
        len(worker_identity) > 255
        or any(
            not ((char.isascii() and char.isalnum()) or char in "._:-")
            for char in worker_identity
        )
        or not worker_identity[0].isascii()
        or not worker_identity[0].isalnum()):
    raise ValueError(
        "ATTEMPT_CGROUP_V2_WORKER_ID must be a stable, safe per-host "
        "identity of at most 255 ASCII characters"
    )
if ATTEMPT_CGROUP_V2_ENABLED:
    if not ATTEMPT_CGROUP_V2_ROOT:
        raise ValueError(
            "ATTEMPT_CGROUP_V2_ROOT is required when cgroup v2 is enabled"
        )
    if not worker_identity:
        raise ValueError(
            "ATTEMPT_CGROUP_V2_WORKER_ID is required when cgroup v2 is enabled"
        )
    if ATTEMPT_CGROUP_V2_MEMORY_MAX_BYTES <= 0:
        raise ValueError("ATTEMPT_CGROUP_V2_MEMORY_MAX_BYTES must be positive")
    if ATTEMPT_CGROUP_V2_PIDS_MAX <= 0:
        raise ValueError("ATTEMPT_CGROUP_V2_PIDS_MAX must be positive")
    if not 0 < ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS <= 300:
        raise ValueError(
            "ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS must be between 0 and 300"
        )
ATTEMPT_CGROUP_V2_WORKER_ID = worker_identity

# Stable host identity for ingestion finalization and its host-local scratch
# reaper. This is independent of cgroup-v2 enforcement. The cgroup worker ID
# remains a compatibility fallback for existing deployments.
WORKFLOW_HOST_WORKER_ID = env_config.get(
    "WORKFLOW_HOST_WORKER_ID", default="", cast=str
).strip()
if WORKFLOW_HOST_WORKER_ID and (
        len(WORKFLOW_HOST_WORKER_ID) > 255
        or any(
            not ((char.isascii() and char.isalnum()) or char in "._:-")
            for char in WORKFLOW_HOST_WORKER_ID
        )
        or not WORKFLOW_HOST_WORKER_ID[0].isascii()
        or not WORKFLOW_HOST_WORKER_ID[0].isalnum()):
    raise ValueError(
        "WORKFLOW_HOST_WORKER_ID must be a stable, safe per-host "
        "identity of at most 255 ASCII characters"
    )

if WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED:
    if not WORKFLOW_LEGACY_TASK_SCRATCH_ROOT:
        raise ValueError(
            "WORKFLOW_LEGACY_TASK_SCRATCH_ROOT is required when legacy task scratch is enabled"
        )
    if not (WORKFLOW_HOST_WORKER_ID or ATTEMPT_CGROUP_V2_WORKER_ID):
        raise ValueError(
            "WORKFLOW_HOST_WORKER_ID is required when legacy task scratch is enabled"
        )

# Host-local scratch cleanup is opt-in and requires authenticated cgroup
# termination evidence. It never enables cgroup enforcement by itself.
WORKFLOW_SCRATCH_REAPER_ENABLED = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_ENABLED", default=False, cast=bool
)
WORKFLOW_SCRATCH_REAPER_INTERVAL_SECONDS = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_INTERVAL_SECONDS", default=60, cast=int
)
WORKFLOW_SCRATCH_REAPER_BATCH_SIZE = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_BATCH_SIZE", default=25, cast=int
)
WORKFLOW_SCRATCH_REAPER_CLAIM_TTL_SECONDS = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_CLAIM_TTL_SECONDS", default=600, cast=int
)
WORKFLOW_SCRATCH_REAPER_MAX_ATTEMPTS = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_MAX_ATTEMPTS", default=3, cast=int
)
WORKFLOW_SCRATCH_REAPER_RETRY_DELAY_SECONDS = env_config.get(
    "WORKFLOW_SCRATCH_REAPER_RETRY_DELAY_SECONDS", default=30, cast=int
)
if not 5 <= WORKFLOW_SCRATCH_REAPER_INTERVAL_SECONDS <= 3600:
    raise ValueError("WORKFLOW_SCRATCH_REAPER_INTERVAL_SECONDS must be between 5 and 3600")
if not 1 <= WORKFLOW_SCRATCH_REAPER_BATCH_SIZE <= 100:
    raise ValueError("WORKFLOW_SCRATCH_REAPER_BATCH_SIZE must be between 1 and 100")
if not 10 <= WORKFLOW_SCRATCH_REAPER_CLAIM_TTL_SECONDS <= 600:
    raise ValueError("WORKFLOW_SCRATCH_REAPER_CLAIM_TTL_SECONDS must be between 10 and 600")
if not 1 <= WORKFLOW_SCRATCH_REAPER_MAX_ATTEMPTS <= 10:
    raise ValueError("WORKFLOW_SCRATCH_REAPER_MAX_ATTEMPTS must be between 1 and 10")
if not 1 <= WORKFLOW_SCRATCH_REAPER_RETRY_DELAY_SECONDS <= 3600:
    raise ValueError("WORKFLOW_SCRATCH_REAPER_RETRY_DELAY_SECONDS must be between 1 and 3600")
if WORKFLOW_SCRATCH_REAPER_ENABLED:
    if not ATTEMPT_CGROUP_V2_ENABLED:
        raise ValueError(
            "WORKFLOW_SCRATCH_REAPER_ENABLED requires authenticated cgroup v2 supervision"
        )
    if not WORKFLOW_ATTEMPT_SCRATCH_ROOT:
        raise ValueError(
            "WORKFLOW_ATTEMPT_SCRATCH_ROOT is required when the scratch reaper is enabled"
        )
    if not ATTEMPT_CGROUP_V2_WORKER_ID:
        raise ValueError(
            "ATTEMPT_CGROUP_V2_WORKER_ID is required when the scratch reaper is enabled"
        )

# Ingestion scratch recovery is a separate host-local feature. It uses
# persisted process identity and does not require or enable cgroup v2.
WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED", default=False, cast=bool
)
WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS", default=60, cast=int
)
WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE", default=25, cast=int
)
WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS", default=600, cast=int
)
WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS", default=3, cast=int
)
WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS = env_config.get(
    "WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS", default=30, cast=int
)
if not 5 <= WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS <= 3600:
    raise ValueError(
        "WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS must be between 5 and 3600"
    )
if not 1 <= WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE <= 100:
    raise ValueError(
        "WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE must be between 1 and 100"
    )
if not 10 <= WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS <= 600:
    raise ValueError(
        "WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS must be between 10 and 600"
    )
if not 1 <= WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS <= 10:
    raise ValueError(
        "WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS must be between 1 and 10"
    )
if not 1 <= WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS <= 3600:
    raise ValueError(
        "WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS must be between 1 and 3600"
    )
if WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED:
    if not WORKFLOW_INGESTION_SCRATCH_ROOT:
        raise ValueError(
            "WORKFLOW_INGESTION_SCRATCH_ROOT is required when the ingestion scratch reaper is enabled"
        )
    if not (WORKFLOW_HOST_WORKER_ID or ATTEMPT_CGROUP_V2_WORKER_ID):
        raise ValueError(
            "WORKFLOW_HOST_WORKER_ID is required when the ingestion scratch reaper is enabled"
        )


# Fair incremental-upload admission is opt-in. Runtime admission must never be
# enabled without its owner-terminal recovery worker: lease expiry alone is
# not proof that an in-flight object-store request has stopped. The host ID
# must be stable and unique per physical host, never shared across replicas.
WORKFLOW_UPLOAD_ADMISSION_ENABLED = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_ENABLED", default=False, cast=bool
)
WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED", default=False, cast=bool
)
WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED", default=256, cast=int
)
WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED_PER_TENANT = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED_PER_TENANT", default=64, cast=int
)
WORKFLOW_UPLOAD_ADMISSION_LEASE_TTL_SECONDS = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_LEASE_TTL_SECONDS", default=300, cast=int
)
WORKFLOW_UPLOAD_ADMISSION_DISCOVERY_TENANTS = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_DISCOVERY_TENANTS", default=128, cast=int
)
WORKFLOW_UPLOAD_ADMISSION_REAPER_BATCH_SIZE = env_config.get(
    "WORKFLOW_UPLOAD_ADMISSION_REAPER_BATCH_SIZE", default=25, cast=int
)
if not 1 <= WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED <= 100000:
    raise ValueError(
        "WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED must be between 1 and 100000"
    )
if not (
    1 <= WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED_PER_TENANT
    <= WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED
):
    raise ValueError(
        "WORKFLOW_UPLOAD_ADMISSION_MAX_QUEUED_PER_TENANT must be positive "
        "and no greater than the global queue bound"
    )
if not 30 <= WORKFLOW_UPLOAD_ADMISSION_LEASE_TTL_SECONDS <= 3600:
    raise ValueError(
        "WORKFLOW_UPLOAD_ADMISSION_LEASE_TTL_SECONDS must be between 30 and 3600"
    )
if not 1 <= WORKFLOW_UPLOAD_ADMISSION_DISCOVERY_TENANTS <= 512:
    raise ValueError(
        "WORKFLOW_UPLOAD_ADMISSION_DISCOVERY_TENANTS must be between 1 and 512"
    )
if not 1 <= WORKFLOW_UPLOAD_ADMISSION_REAPER_BATCH_SIZE <= 100:
    raise ValueError(
        "WORKFLOW_UPLOAD_ADMISSION_REAPER_BATCH_SIZE must be between 1 and 100"
    )
if WORKFLOW_UPLOAD_ADMISSION_ENABLED:
    if not WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED:
        raise ValueError(
            "WORKFLOW_UPLOAD_ADMISSION_ENABLED requires its owner-terminal reaper"
        )
    if not WORKFLOW_HOST_WORKER_ID:
        raise ValueError(
            "WORKFLOW_HOST_WORKER_ID is required when upload admission is enabled"
        )
if WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED and not WORKFLOW_HOST_WORKER_ID:
    raise ValueError(
        "WORKFLOW_HOST_WORKER_ID is required when the upload admission reaper is enabled"
    )

# Legacy Celery scratch recovery is host-local and opt-in. It does not enable
# any Celery task path or remove the existing TMP_* roots.
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED", default=False, cast=bool
)
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS", default=60, cast=int
)
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE", default=25, cast=int
)
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS", default=600, cast=int
)
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS", default=3, cast=int
)
WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS = env_config.get(
    "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS", default=30, cast=int
)
if not 5 <= WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS <= 3600:
    raise ValueError(
        "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_INTERVAL_SECONDS must be between 5 and 3600"
    )
if not 1 <= WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE <= 100:
    raise ValueError(
        "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_BATCH_SIZE must be between 1 and 100"
    )
if not 10 <= WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS <= 600:
    raise ValueError(
        "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_CLAIM_TTL_SECONDS must be between 10 and 600"
    )
if not 1 <= WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS <= 10:
    raise ValueError(
        "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_MAX_ATTEMPTS must be between 1 and 10"
    )
if not 1 <= WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS <= 3600:
    raise ValueError(
        "WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_RETRY_DELAY_SECONDS must be between 1 and 3600"
    )
if WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED:
    if not WORKFLOW_LEGACY_TASK_SCRATCH_ROOT:
        raise ValueError(
            "WORKFLOW_LEGACY_TASK_SCRATCH_ROOT is required when the legacy task scratch reaper is enabled"
        )
    if not (WORKFLOW_HOST_WORKER_ID or ATTEMPT_CGROUP_V2_WORKER_ID):
        raise ValueError(
            "WORKFLOW_HOST_WORKER_ID is required when the legacy task scratch reaper is enabled"
        )

# Maximum wall time for one thumbnail render command.
FFMPEG_THUMBNAIL_TIMEOUT_SECONDS = env_config.get(
    "FFMPEG_THUMBNAIL_TIMEOUT_SECONDS",
    default=300,
    cast=int)

# Maximum wall time for one watermark render. This is deliberately longer
# than the thumbnail limit because the operation re-encodes the full video.
FFMPEG_WATERMARK_TIMEOUT_SECONDS = env_config.get(
    "FFMPEG_WATERMARK_TIMEOUT_SECONDS",
    default=3600,
    cast=int)

# Maximum wall time for one playlist encode, including FFmpeg supervision.
FFMPEG_PLAYLIST_TIMEOUT_SECONDS = env_config.get(
    "FFMPEG_PLAYLIST_TIMEOUT_SECONDS",
    default=7200,
    cast=int)
if FFMPEG_PLAYLIST_TIMEOUT_SECONDS <= 0:
    raise ValueError("FFMPEG_PLAYLIST_TIMEOUT_SECONDS must be greater than zero")

# Metadata-only ffprobe validation timeout per package/rendition.
PACKAGE_METADATA_PROBE_TIMEOUT_SECONDS = env_config.get(
    "PACKAGE_METADATA_PROBE_TIMEOUT_SECONDS",
    default=10,
    cast=int)

##################################################
#    Durable workflow database                  #
##################################################

WORKFLOW_DATABASE_URL = env_config.get(
    "WORKFLOW_DATABASE_URL",
    default="",
    cast=str)

WORKFLOW_DATABASE_POOL_SIZE = env_config.get(
    "WORKFLOW_DATABASE_POOL_SIZE",
    default=5,
    cast=int)

WORKFLOW_DATABASE_MAX_OVERFLOW = env_config.get(
    "WORKFLOW_DATABASE_MAX_OVERFLOW",
    default=5,
    cast=int)

# CDN delivery evidence expires from ingestion time. The cleanup task runs
# hourly; deployments must align this bounded range with approved policy.
CDN_TELEMETRY_RETENTION_DAYS = env_config.get(
    "CDN_TELEMETRY_RETENTION_DAYS",
    default=30,
    cast=int)
if not 1 <= CDN_TELEMETRY_RETENTION_DAYS <= 90:
    raise ValueError("CDN_TELEMETRY_RETENTION_DAYS must be between 1 and 90")

# Enforce tenant active-Job policies only after every tenant is provisioned.
# Default off preserves the existing admission behavior during rollout.
TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED = env_config.get(
    "TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED",
    default=False,
    cast=bool)

# Operator-owned per-tenant S3 bucket/prefix allowlists. Empty configuration
# intentionally denies authenticated storage submissions (fail closed).
TENANT_STORAGE_NAMESPACE_MAP = env_config.get(
    "TENANT_STORAGE_NAMESPACE_MAP", default="{}", cast=str
)

# Lease duration shared by processing and publication worker integrations.
WORKFLOW_ATTEMPT_LEASE_TTL_SECONDS = env_config.get(
    "WORKFLOW_ATTEMPT_LEASE_TTL_SECONDS",
    default=60,
    cast=int)

if not 1 <= WORKFLOW_ATTEMPT_LEASE_TTL_SECONDS <= 86400:
    raise ValueError(
        "WORKFLOW_ATTEMPT_LEASE_TTL_SECONDS must be between 1 and 86400"
    )

# Package objects are retained for at least one day before an explicit
# database-guarded cleanup task may reclaim an abandoned Attempt namespace.
WORKFLOW_PACKAGE_ORPHAN_RETENTION_SECONDS = env_config.get(
    "WORKFLOW_PACKAGE_ORPHAN_RETENTION_SECONDS",
    default=86400,
    cast=int)
if not 3600 <= WORKFLOW_PACKAGE_ORPHAN_RETENTION_SECONDS <= 2592000:
    raise ValueError(
        "WORKFLOW_PACKAGE_ORPHAN_RETENTION_SECONDS must be between "
        "3600 and 2592000"
    )

# Optional infrastructure price card. Resource measurements are persisted
# even when no monetary rates are configured.
WORKFLOW_PRICING_MODEL_ID = env_config.get(
    "WORKFLOW_PRICING_MODEL_ID",
    default="",
    cast=str)

WORKFLOW_PRICING_MODEL_VERSION = env_config.get(
    "WORKFLOW_PRICING_MODEL_VERSION",
    default="",
    cast=str)

WORKFLOW_COST_CURRENCY = env_config.get(
    "WORKFLOW_COST_CURRENCY",
    default="USD",
    cast=str)

WORKFLOW_CPU_COST_PER_SECOND = env_config.get(
    "WORKFLOW_CPU_COST_PER_SECOND",
    default=0.0,
    cast=float)

WORKFLOW_MEMORY_GB_SECOND_COST = env_config.get(
    "WORKFLOW_MEMORY_GB_SECOND_COST",
    default=0.0,
    cast=float)

WORKFLOW_STORAGE_GB_COST = env_config.get(
    "WORKFLOW_STORAGE_GB_COST",
    default=0.0,
    cast=float)

##################################################
#    Redis                                       #
##################################################

REDIS_TIMEOUT_SECOND = env_config.get(
    "REDIS_TIMEOUT_SECOND",
    default=60 * 60 * 24,
    cast=int)

REDIS_URL = env_config.get(
    "REDIS_URL",
    default="",
    cast=str
)


##################################################
#    gRPC authentication                         #
##################################################

GRPC_AUTH_MODE = env_config.get(
    "GRPC_AUTH_MODE", default="oidc", cast=str
).strip().lower()
OIDC_ISSUER = env_config.get("OIDC_ISSUER", default="", cast=str)
OIDC_AUDIENCE = env_config.get("OIDC_AUDIENCE", default="", cast=str)
OIDC_JWKS_URI = env_config.get("OIDC_JWKS_URI", default="", cast=str)
OIDC_ALLOWED_ALGORITHMS = tuple(
    item.strip() for item in env_config.get(
        "OIDC_ALLOWED_ALGORITHMS", default="RS256", cast=str
    ).split(",") if item.strip()
)
OIDC_TENANT_CLAIM = env_config.get(
    "OIDC_TENANT_CLAIM", default="tenant_id", cast=str
)
OIDC_SUBJECT_CLAIM = env_config.get(
    "OIDC_SUBJECT_CLAIM", default="sub", cast=str
)
OIDC_SCOPES_CLAIM = env_config.get(
    "OIDC_SCOPES_CLAIM", default="scope", cast=str
)
OIDC_ROLES_CLAIM = env_config.get(
    "OIDC_ROLES_CLAIM", default="roles", cast=str
)
OIDC_JWKS_TIMEOUT_SECONDS = env_config.get(
    "OIDC_JWKS_TIMEOUT_SECONDS", default=5, cast=int
)
OIDC_CLOCK_LEEWAY_SECONDS = env_config.get(
    "OIDC_CLOCK_LEEWAY_SECONDS", default=0, cast=int
)


# MCP is an optional Python 3.12+ HTTP adapter. Its audience is deliberately
# distinct/configurable and must be registered with the trusted OIDC issuer.
MCP_RESOURCE_URL = env_config.get("MCP_RESOURCE_URL", default="", cast=str)
MCP_OIDC_AUDIENCE = env_config.get(
    "MCP_OIDC_AUDIENCE", default=MCP_RESOURCE_URL, cast=str
)
MCP_HOST = env_config.get("MCP_HOST", default="127.0.0.1", cast=str)
MCP_PORT = env_config.get("MCP_PORT", default=3000, cast=int)
MCP_ALLOWED_HOSTS = tuple(
    item.strip() for item in env_config.get(
        "MCP_ALLOWED_HOSTS",
        default="127.0.0.1:3000,localhost:3000",
        cast=str,
    ).split(",") if item.strip()
)
MCP_ALLOWED_ORIGINS = tuple(
    item.strip() for item in env_config.get(
        "MCP_ALLOWED_ORIGINS", default="", cast=str
    ).split(",") if item.strip()
)


CELERY_BEAT_SCHEDULE = {
    "purge-expired-cdn-delivery-telemetry": {
        "task": "video_streaming.workflows.purge_delivery_telemetry",
        "schedule": 3600.0,
        "options": {"expires": 1800},
    },
    "cleanup-abandoned-package-attempts": {
        "task": "cleanup_abandoned_packages",
        "schedule": 3600.0,
        "options": {"expires": 1800},
    },
}


##################################################
#    Durable workflow secret envelope             #
##################################################

# Durable callback secrets are disabled unless a KMS key and an exact
# workload-role ARN prefix are configured. No local/static fallback exists.
WORKFLOW_SECRET_KMS_KEY_ID = env_config.get(
    "WORKFLOW_SECRET_KMS_KEY_ID", default="", cast=str)
WORKFLOW_SECRET_KMS_REGION = env_config.get(
    "WORKFLOW_SECRET_KMS_REGION", default=S3_REGION_NAME, cast=str)
WORKFLOW_SECRET_WORKER_ROLE_ARN_PREFIX = env_config.get(
    "WORKFLOW_SECRET_WORKER_ROLE_ARN_PREFIX", default="", cast=str)


# Durable workflow dispatch remains opt-in until the complete production
# operation registry and real infrastructure acceptance suite are installed.
WORKFLOW_DURABLE_DISPATCH_ENABLED = env_config.get(
    "WORKFLOW_DURABLE_DISPATCH_ENABLED", default=False, cast=bool)
WORKFLOW_HANDLER_FACTORY = env_config.get(
    "WORKFLOW_HANDLER_FACTORY",
    default="video_streaming.workflows.handler_factory:build_workflow_handlers",
    cast=str)


# Cancellation finalization is safety-critical even while durable dispatch
# remains default-off. In that mode the task only recovers CANCEL_REQUESTED
# Jobs and cannot retry/dispatch ordinary work.
CELERY_BEAT_SCHEDULE["recover-expired-workflow-attempts"] = {
    "task": "video_streaming.workflows.recover_expired_attempts",
    "schedule": 15.0,
    "options": {"expires": 14},
}


# Start the transactional outbox relay only when the durable backend has been
# explicitly enabled. The relay itself validates the complete handler registry
# before claiming rows.
if WORKFLOW_DURABLE_DISPATCH_ENABLED:
    CELERY_BEAT_SCHEDULE["relay-durable-workflow-outbox"] = {
        "task": "video_streaming.workflows.relay_outbox",
        "schedule": 5.0,
        "options": {"expires": 4},
    }
    CELERY_BEAT_SCHEDULE["reconcile-expired-durable-workflows"] = {
        "task": "video_streaming.workflows.reconcile_expired_attempts",
        "schedule": 15.0,
        "options": {"expires": 14},
    }
    CELERY_BEAT_SCHEDULE["reconcile-capacity-deferred-workflow-stages"] = {
        "task": "video_streaming.workflows.reconcile_capacity_deferred_stages",
        "schedule": 15.0,
        "options": {"expires": 14},
    }


# Vendor-neutral durable workflow tracing is disabled unless explicitly enabled.
WORKFLOW_TRACING_ENABLED = env_config.get(
    "WORKFLOW_TRACING_ENABLED", default=False, cast=bool
)
WORKFLOW_OTLP_ENDPOINT = env_config.get(
    "WORKFLOW_OTLP_ENDPOINT", default="", cast=str
)
WORKFLOW_OTLP_TIMEOUT_SECONDS = env_config.get(
    "WORKFLOW_OTLP_TIMEOUT_SECONDS", default=1.0, cast=float
)
if WORKFLOW_OTLP_TIMEOUT_SECONDS <= 0 or WORKFLOW_OTLP_TIMEOUT_SECONDS > 5:
    raise ValueError("WORKFLOW_OTLP_TIMEOUT_SECONDS must be between 0 and 5")

# Expose parsed .env settings to the lazy tracing module without importing
# settings from low-level workflow/executor modules.
os.environ["WORKFLOW_TRACING_ENABLED"] = (
    "true" if WORKFLOW_TRACING_ENABLED else "false"
)
os.environ["WORKFLOW_OTLP_ENDPOINT"] = WORKFLOW_OTLP_ENDPOINT
os.environ["WORKFLOW_OTLP_TIMEOUT_SECONDS"] = str(
    WORKFLOW_OTLP_TIMEOUT_SECONDS
)
