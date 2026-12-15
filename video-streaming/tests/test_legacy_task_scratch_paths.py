import importlib.util
import unittest

if importlib.util.find_spec("celery"):
    from video_streaming.ffmpeg.tasks.base import BaseStreamingTask
    from video_streaming.ffmpeg.tasks.mixins.download_input import DownloadInputMixin
    from video_streaming.ffmpeg.tasks.mixins.output import BaseOutputMixin
else:
    BaseStreamingTask = None
    DownloadInputMixin = None
    BaseOutputMixin = None


@unittest.skipUnless(
    importlib.util.find_spec("celery"),
    "Celery is installed only in the integration runtime",
)
class LegacyTaskScratchPathTests(unittest.TestCase):
    def test_request_id_is_a_single_component_for_both_legacy_roots(self):
        class Task:
            TMP_DOWNLOADED_DIR = "/tmp/downloads"
            TMP_PROCESSED_DIR = "/tmp/processed"
            INPUTS_DIRECTORY_PREFIX = "inputs_"
            OUTPUTS_DIRECTORY_PREFIX = "outputs_"
            _legacy_path_component = staticmethod(BaseStreamingTask._legacy_path_component)
            get_inputs_root_directory = BaseStreamingTask.get_inputs_root_directory
            get_outputs_root_directory = BaseStreamingTask.get_outputs_root_directory

        task = Task()
        self.assertEqual(task.get_inputs_root_directory("job-123"), "/tmp/downloads/inputs_job-123")
        self.assertEqual(task.get_outputs_root_directory("job-123"), "/tmp/processed/outputs_job-123")

    def test_input_number_cannot_escape_legacy_input_root(self):
        class Task:
            get_inputs_root_directory = lambda self, request_id: "/tmp/inputs_" + request_id
            _legacy_path_component = staticmethod(BaseStreamingTask._legacy_path_component)

        with self.assertRaisesRegex(ValueError, "input_number"):
            DownloadInputMixin.generate_input_path(Task(), "source.mp4", "job-123", "../outside")

    def test_output_id_cannot_escape_legacy_output_root(self):
        class Task:
            _legacy_path_component = staticmethod(BaseStreamingTask._legacy_path_component)
            get_outputs_root_directory = lambda self, request_id: "/tmp/outputs_" + request_id

        with self.assertRaisesRegex(ValueError, "output_id"):
            BaseOutputMixin.ensure_set_output_location(
                Task(), "job-123", "../outside", None, "rendered.mp4"
            )

    def test_input_filename_cannot_escape_input_number_directory(self):
        class Task:
            get_inputs_root_directory = lambda self, request_id: "/tmp/inputs_" + request_id
            _legacy_path_component = staticmethod(BaseStreamingTask._legacy_path_component)

        for key in ("folder/..", "folder/", r"folder\\.."):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "s3_input_key filename"):
                    DownloadInputMixin.generate_input_path(
                        Task(), key, "job-123", 1
                    )

    def test_request_id_rejects_posix_windows_and_nul_path_syntax(self):
        for value in ("../outside", "/absolute", r"..\\outside", r"C:\\outside", "bad\\x00id"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "request_id"):
                    BaseStreamingTask._legacy_path_component(value, "request_id")

    def test_plain_identifiers_are_preserved(self):
        for value in ("job-123", "550e8400-e29b-41d4-a716-446655440000", 42):
            with self.subTest(value=value):
                self.assertEqual(BaseStreamingTask._legacy_path_component(value, "id"), str(value))


if __name__ == "__main__":
    unittest.main()
