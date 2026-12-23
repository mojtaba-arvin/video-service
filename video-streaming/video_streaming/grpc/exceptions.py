import grpc

from video_streaming.core.constants import ErrorMessages, ErrorCodes
from video_streaming.core.exceptions import GrpcBaseException


__all__ = [
    'S3KeyCanNotBeEmptyException',
    'BucketNameIsNotValidException',
    'DuplicateOutputLocationsException',
    'OneOutputIsRequiredException',
    'JobNotFoundException',
    'JobIsFailedException',
    'JobIsRevokedException',
    'JobIsFinishedException',
    'NoWatermarkToUseException',
    'ResourceNotFoundOrDeniedException',
    'WebhookSigningSecretInvalidException',
]


class S3KeyCanNotBeEmptyException(GrpcBaseException):
    status_code = ErrorCodes.S3_KEY_CAN_NOT_BE_EMPTY
    message = ErrorMessages.S3_KEY_CAN_NOT_BE_EMPTY


class BucketNameIsNotValidException(GrpcBaseException):
    status_code = ErrorCodes.S3_BUCKET_NAME_IS_NOT_VALID
    message = ErrorMessages.S3_BUCKET_NAME_IS_NOT_VALID


class DuplicateOutputLocationsException(GrpcBaseException):
    status_code = ErrorCodes.DUPLICATE_OUTPUT_LOCATIONS
    message = ErrorMessages.DUPLICATE_OUTPUT_LOCATIONS


class OneOutputIsRequiredException(GrpcBaseException):
    status_code = ErrorCodes.ONE_OUTPUT_IS_REQUIRED
    message = ErrorMessages.ONE_OUTPUT_IS_REQUIRED


class JobNotFoundException(GrpcBaseException):
    status_code = ErrorCodes.JOB_NOT_FOUND_BY_TRACKING_ID
    message = ErrorMessages.JOB_NOT_FOUND_BY_TRACKING_ID


class JobIsFailedException(GrpcBaseException):
    status_code = ErrorCodes.JOB_IS_FAILED
    message = ErrorMessages.JOB_IS_FAILED


class JobIsRevokedException(GrpcBaseException):
    status_code = ErrorCodes.JOB_IS_REVOKED
    message = ErrorMessages.JOB_IS_REVOKED


class JobIsFinishedException(GrpcBaseException):
    status_code = ErrorCodes.JOB_IS_FINISHED
    message = ErrorMessages.JOB_IS_FINISHED


class NoWatermarkToUseException(GrpcBaseException):
    status_code = ErrorCodes.NO_WATERMARK_TO_USE
    message = ErrorMessages.NO_WATERMARK_TO_USE


class ResourceNotFoundOrDeniedException(GrpcBaseException):
    """Non-enumerating authorization denial for tenant-scoped resources."""

    status_code = grpc.StatusCode.NOT_FOUND
    message = "Resource not found"


class WebhookSigningSecretInvalidException(GrpcBaseException):
    """A caller supplied an invalid webhook signing-key configuration."""

    status_code = grpc.StatusCode.INVALID_ARGUMENT
    message = "Webhook signing secret is invalid"


class TenantJobQuotaExceededException(GrpcBaseException):
    """The authenticated tenant has no remaining active Job capacity."""

    status_code = grpc.StatusCode.RESOURCE_EXHAUSTED
    message = "Tenant active Job quota has been reached"


class TenantSubmissionRateExceededException(GrpcBaseException):
    """The authenticated tenant has exhausted its rolling submission window."""

    status_code = grpc.StatusCode.RESOURCE_EXHAUSTED
    message = "Tenant submission rate limit has been reached"


class TenantQuotaPolicyMissingException(GrpcBaseException):
    """Quota enforcement is enabled but tenant policy provisioning is incomplete."""

    status_code = grpc.StatusCode.FAILED_PRECONDITION
    message = "Tenant quota policy is not provisioned"
