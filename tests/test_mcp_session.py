"""Current local MCP state, cancellation, and retired operation rejection."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from video_localizer import mcp, local_pipeline


class SessionTests(unittest.TestCase):
    def arguments(self):
        root = Path(tempfile.gettempdir()).resolve()
        return {"videos": [{"input_path": str(root / "synthetic.mp4"), "kind": "simple"}],
                "output_dir": str(root / "output")}

    def test_incomplete_states_stay_incomplete(self):
        for state in ("waiting_for_results", "needs_review", "cancelled"):
            with self.subTest(state=state), patch.object(local_pipeline, "prepare", return_value={"status": state}):
                session = mcp.Session()
                self.assertEqual(session.call("prepare_local_batch", self.arguments())["status"], "processing")
                self.assertTrue(session.done.wait(2))
                self.assertEqual(session.call("batch_progress", {"wait_seconds": 0})["status"], state)

    def test_cancel_reaches_worker_and_competing_work_is_rejected(self):
        entered = threading.Event()
        def run(*, cancelled, **kwargs):
            entered.set()
            for _ in range(200):
                if cancelled():
                    return {"status": "cancelled", "batch_dir": "saved-batch"}
                threading.Event().wait(.005)
            raise AssertionError("Cancellation was not observed")
        with patch.object(local_pipeline, "prepare", side_effect=run):
            session = mcp.Session()
            self.addCleanup(session.cancel.set)
            session.call("prepare_local_batch", self.arguments())
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ValueError):
                session.call("prepare_local_batch", self.arguments())
            self.assertTrue(session.call("cancel_batch", {})["cancellation_requested"])
            self.assertTrue(session.done.wait(2))
        self.assertEqual(session.state["status"], "cancelled")
        self.assertEqual(session.state["batch_dir"], "saved-batch")

    def test_invalid_paths_types_and_removed_tools_never_start(self):
        root = str(Path(tempfile.gettempdir()).resolve())
        cases = [("prepare_local_batch", {"videos": [{"input_path": "relative.mp4", "kind": "simple"}], "output_dir": root}),
                 ("resume_local_preparation", {"batch_dir": "relative"}),
                 ("import_local_result", {"batch_dir": root, "video_index": True, "segment_index": 1, "result_path": root}),
                 ("batch_progress", {"wait_seconds": True})]
        cases += [(name, {}) for name in ("convert_videos", "convert_subtitles", "check_model", "resume_batch", "submit_review")]
        with patch.object(mcp.Session, "_start") as start:
            for name, args in cases:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    mcp.Session().call(name, args)
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
