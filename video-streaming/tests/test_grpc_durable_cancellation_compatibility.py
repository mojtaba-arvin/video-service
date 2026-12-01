"""gRPC revoke remains a thin compatibility adapter over durable cancellation."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from video_streaming.grpc.protos import streaming_pb2
from video_streaming.grpc.servicers.mixins.revoke_jobs import RevokeJobsMixin


class RevokeJobsCompatibilityTests(unittest.TestCase):
    def test_batch_is_authorized_before_durable_cancel_and_redis_fallback(self):
        order = []

        class FakeCancellationService:
            def __init__(self, _repository):
                pass

            def execute(self, job_id, _principal, reason):
                order.append(("cancel", job_id))
                self.assert_reason = reason
                return SimpleNamespace(
                    status="CANCELLED",
                    requested=True,
                )

        class Servicer(RevokeJobsMixin):
            pb2 = streaming_pb2

            def _revoke_job(self, job_id):
                order.append(("legacy-revoke", job_id))
                if job_id == "job-a":
                    status = streaming_pb2.RevokeSignalStatus.REVOKE_SIGNAL_SENT
                else:
                    # Match the production response when Redis has no legacy
                    # JOB_DETAILS projection; the adapter must preserve the
                    # durable cancellation result in this case.
                    status = streaming_pb2.RevokeSignalStatus.REQUEST_NOT_FOUND
                return streaming_pb2.RevokeDetails(
                    tracking_id=job_id,
                    has_been_sent=status,
                )

        request = streaming_pb2.RevokeJobsRequest(
            tracking_ids=["job-a", "job-b"]
        )
        with patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.require_job_access",
            side_effect=lambda job_id, _scope, _context: order.append(
                ("authorize", job_id)
            ),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_workflow_repository",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_request_principal",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.CancelJobService",
            FakeCancellationService,
        ):
            response = Servicer()._revoke_jobs(request, SimpleNamespace())

        self.assertEqual(order, [
            ("authorize", "job-a"),
            ("authorize", "job-b"),
            ("cancel", "job-a"),
            ("legacy-revoke", "job-a"),
            ("cancel", "job-b"),
            ("legacy-revoke", "job-b"),
        ])
        self.assertEqual(len(response.results), 2)
        self.assertEqual(
            [item.has_been_sent for item in response.results],
            [
                streaming_pb2.RevokeSignalStatus.REVOKE_SIGNAL_SENT,
                streaming_pb2.RevokeSignalStatus
                .DURABLE_CANCELLATION_ACCEPTED_SIGNAL_UNAVAILABLE,
            ],
        )

    def test_redis_failure_does_not_undo_or_hide_durable_cancellation(self):
        class FakeCancellationService:
            def __init__(self, _repository):
                pass

            def execute(self, _job_id, _principal, _reason):
                return SimpleNamespace(status="CANCELLED", requested=True)

        class Servicer(RevokeJobsMixin):
            pb2 = streaming_pb2

            def _revoke_job(self, _job_id):
                raise ConnectionError("Redis unavailable")

        request = streaming_pb2.RevokeJobsRequest(tracking_ids=["durable-job"])
        with patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.require_job_access"
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_workflow_repository",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_request_principal",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.CancelJobService",
            FakeCancellationService,
        ):
            response = Servicer()._revoke_jobs(request, SimpleNamespace())

        self.assertEqual(len(response.results), 1)
        self.assertEqual(
            response.results[0].has_been_sent,
            streaming_pb2.RevokeSignalStatus
            .DURABLE_CANCELLATION_ACCEPTED_SIGNAL_UNAVAILABLE,
        )

    def test_terminal_success_is_not_rewritten_as_a_revoke(self):
        class FakeCancellationService:
            def __init__(self, _repository):
                pass

            def execute(self, _job_id, _principal, _reason):
                return SimpleNamespace(status="FINISHED", requested=False)

        class Servicer(RevokeJobsMixin):
            pb2 = streaming_pb2

            def _revoke_job(self, _job_id):
                raise AssertionError("terminal Job must not receive Redis revoke")

        request = streaming_pb2.RevokeJobsRequest(tracking_ids=["finished-job"])
        servicer = Servicer()
        with patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.require_job_access"
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_workflow_repository",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.get_request_principal",
            return_value=object(),
        ), patch(
            "video_streaming.grpc.servicers.mixins.revoke_jobs.CancelJobService",
            FakeCancellationService,
        ), patch.object(servicer, "_revoke_job") as legacy_revoke:
            response = servicer._revoke_jobs(request, SimpleNamespace())

        legacy_revoke.assert_not_called()
        self.assertEqual(len(response.results), 1)
        self.assertEqual(
            response.results[0].has_been_sent,
            streaming_pb2.RevokeSignalStatus.REQUEST_NOT_FOUND,
        )


    def test_status_projection_maps_cancel_requested_to_existing_revoked_status(self):
        from video_streaming.grpc.servicers.mixins.get_results import GetResultsMixin

        class EmptyCache:
            @staticmethod
            def get(*_args, **_kwargs):
                return None

        class Servicer(GetResultsMixin):
            pb2 = streaming_pb2
            cache = EmptyCache()

            @staticmethod
            def _durable_output_status_counts(*_args, **_kwargs):
                return {"ready": 0, "revoked": 0, "failed": 0}

        snapshot = {
            "id": "cancel-requested-job",
            "status": "CANCEL_REQUESTED",
            "metadata": {
                "result_details": {
                    "reference_id": "cancel-requested-job",
                    "total_checks": 0,
                    "total_inputs": 0,
                    "total_outputs": 0,
                    "no_watermarked_playlists_ids": [],
                    "watermarked_playlists_ids": [],
                    "no_watermarked_thumbnails_ids": [],
                    "watermarked_thumbnails_ids": [],
                    "watermarked_outputs_ids": [],
                },
            },
            "workflow": {"execution_plan_fingerprint": None},
            "stages": [],
        }
        result = Servicer()._get_result(
            "cancel-requested-job", durable_snapshot=snapshot
        )
        self.assertIsNotNone(result)
        self.assertEqual(
            result.status,
            streaming_pb2.PrimaryStatus.Value("REVOKED"),
        )



if __name__ == "__main__":
    unittest.main()
