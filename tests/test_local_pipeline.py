"""Manual routing, interruption safety and assembly, using synthetic media only."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from video_localizer import __main__ as cli, local_pipeline as pipeline, mcp


class SelectionTests(unittest.TestCase):
    info = {"frame_count": 900, "fps_ratio": "30"}

    def test_explicit_selection_supports_whole_video_and_mixed_ranges(self):
        self.assertEqual(pipeline.select_segments({"kind": "complex"}, self.info),
                         [{"start_frame": 0, "end_frame": 900, "provider": "vozo"}])
        parts = pipeline.select_segments({"segments": [
            {"start_seconds": 0, "end_seconds": 10, "kind": "simple"},
            {"start_seconds": 10, "end_seconds": 30, "kind": "complex"}]}, self.info)
        self.assertEqual(parts, [{"start_frame": 0, "end_frame": 300, "provider": "mediakit"},
                                {"start_frame": 300, "end_frame": 900, "provider": "vozo"}])

    def test_no_implicit_classifier_or_incomplete_partition(self):
        cases = [{}, {"kind": "auto"}, {"kind": "simple", "segments": []},
                 {"segments": [{"start_seconds": 0, "end_seconds": 29, "kind": "simple"}]},
                 {"segments": [{"start_seconds": 0, "end_seconds": 10, "kind": "simple"},
                               {"start_seconds": 10.001, "end_seconds": 30, "kind": "complex"}]},
                 {"segments": [{"start_seconds": False, "end_seconds": 30, "kind": "simple"}]}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                pipeline.select_segments(case, self.info)

    def test_cloud_readiness_does_not_claim_erase_is_complete_translation_or_public_api_is_v2(self):
        providers = pipeline.provider_status()
        self.assertFalse(providers["mediakit"]["automatic_submission_ready"])
        self.assertFalse(providers["vozo"]["automatic_submission_ready"])

    def test_mcp_rejects_implicit_routing_before_start(self):
        root = Path(tempfile.gettempdir()).resolve()
        with patch.object(mcp.Session, "_start") as start, self.assertRaises(ValueError):
            mcp.Session().call("prepare_local_batch", {"videos": [{"input_path": str(root / "in.mp4")}],
                                                       "output_dir": str(root)})
        start.assert_not_called()

    def test_mcp_calls_local_worker_without_seedance_or_subtitle_rendering(self):
        root = Path(tempfile.gettempdir()).resolve()
        args = {"videos": [{"input_path": str(root / "in.mp4"), "kind": "simple"}], "output_dir": str(root)}
        with patch.object(pipeline, "prepare", return_value={"status": "waiting_for_results"}) as prepare:
            session = mcp.Session()
            session.call("prepare_local_batch", args)
            self.assertTrue(session.done.wait(2))
        self.assertEqual(prepare.call_args.kwargs["videos"], args["videos"])
        self.assertEqual(session.state["status"], "waiting_for_results")

    def test_cli_loads_manual_plan_and_reports_incomplete_state(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            plan = [{"input_path": str(root / "source.mp4"), "kind": "complex"}]
            path = root / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            with patch("sys.argv", ["video-localizer", "local-prepare", "--plan", str(path), "--output", str(root)]), \
                    patch.object(pipeline, "prepare", return_value={"status": "waiting_for_results"}) as prepare, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = cli.main()
            self.assertEqual(code, 1)
            self.assertEqual(prepare.call_args.args[0], plan)

    def test_chunked_import_cancellation_preserves_existing_result_and_can_retry(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            folder = root / "batch"
            result_dir = folder / "video-001" / "results"
            result_dir.mkdir(parents=True)
            previous = result_dir / "segment-001-previous.mp4"
            previous.write_bytes(b"previous complete result")
            source = root / "new-result.mp4"
            source.write_bytes(b"x" * (4 * 1024 * 1024))
            source_hash = pipeline.engine.digest(source)
            plan = [{"start_frame": 0, "end_frame": 60, "provider": "vozo"}]
            manifest = {"segments": [{"path": str(source)}]}
            info = {"fps_ratio": "30", "width": 320, "height": 180, "duration_seconds": 2}
            old_record = {"path": str(previous), "sha256": pipeline.engine.digest(previous)}
            report = {"schema": pipeline.SCHEMA, "status": "needs_review", "videos": [{
                "index": 1, "source": str(source), "source_info": info,
                "plan": plan, "plan_hash": pipeline._fingerprint(plan),
                "manifest": manifest, "manifest_hash": pipeline._fingerprint(manifest),
                "results": {"1": old_record}, "status": "needs_review",
                "output": str(folder / "previous-joined.mp4"), "output_sha256": "saved-output-hash"}]}
            pipeline._save(folder, report)
            cancellation = {"requested": False, "copied_bytes": 0}

            def cancelled():
                for path in result_dir.iterdir():
                    if path != previous and path.stat().st_size >= 1024 * 1024:
                        cancellation.update(requested=True, copied_bytes=path.stat().st_size)
                return cancellation["requested"]

            # Mock only the media probe; copy, hashes, lock and checkpoint are real.
            options = {"ffmpeg": str(source), "ffprobe": str(source)}
            with patch.object(pipeline.local_segments, "inspect_source",
                              return_value={**info, "sha256": source_hash}) as inspect:
                result = pipeline.import_result(str(folder), 1, 1, str(source),
                                                options=options, cancelled=cancelled)
                self.assertIs(inspect.call_args.kwargs["cancelled"], cancelled)
                self.assertEqual(result["status"], "cancelled")
                self.assertEqual(result["batch_dir"], str(folder))
                self.assertGreater(cancellation["copied_bytes"], 0)
                self.assertLess(cancellation["copied_bytes"], source.stat().st_size)
                self.assertEqual(list(result_dir.iterdir()), [previous])
                saved = pipeline._load(folder)[1]
                self.assertEqual(saved["status"], "cancelled")
                self.assertEqual(saved["videos"][0]["results"], {"1": old_record})
                self.assertEqual(saved["videos"][0]["output"], report["videos"][0]["output"])
                self.assertEqual(pipeline.engine.digest(source), source_hash)
                retried = pipeline.import_result(str(folder), 1, 1, str(source), options=options)
            self.assertEqual(retried["status"], "waiting_for_results")
            imported = Path(retried["videos"][0]["segments"][0]["result_path"])
            self.assertEqual(pipeline.engine.digest(imported), source_hash)
            self.assertEqual(previous.read_bytes(), b"previous complete result")


MEDIA = all(os.environ.get(key) for key in ("VIDEO_LOCALIZER_TEST_FFMPEG", "VIDEO_LOCALIZER_TEST_FFPROBE"))


@unittest.skipUnless(MEDIA, "Set VIDEO_LOCALIZER_TEST_FFMPEG/FFPROBE for synthetic media tests")
class PipelineMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name).resolve()
        cls.options = {"ffmpeg": os.environ["VIDEO_LOCALIZER_TEST_FFMPEG"],
                       "ffprobe": os.environ["VIDEO_LOCALIZER_TEST_FFPROBE"]}
        cls.source = cls.root / "original.mp4"
        pipeline.engine.command([cls.options["ffmpeg"], "-nostdin", "-hide_banner", "-loglevel", "error",
                                 "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
                                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "4",
                                 "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                                 "-c:a", "aac", "-shortest", str(cls.source)])

    def prepare(self):
        return pipeline.prepare([{"input_path": str(self.source), "segments": [
            {"start_seconds": 0, "end_seconds": 2, "kind": "simple"},
            {"start_seconds": 2, "end_seconds": 4, "kind": "complex"}]}], str(self.root), options=self.options)

    def test_mixed_plan_import_join_resume_and_source_audio(self):
        before = pipeline.engine.digest(self.source)
        report = self.prepare()
        folder = report["batch_dir"]
        self.assertEqual(report["cloud_tasks_submitted"], 0)
        self.assertFalse(report["subtitle_rendering"])
        with self.assertRaisesRegex(ValueError, "尚无完整"):
            pipeline.join(folder, options=self.options)
        parts = report["videos"][0]["segments"]
        for i, part in enumerate(parts, 1):
            pipeline.import_result(folder, 1, i, part["input_path"], options=self.options)
        assembled = pipeline.join(folder, options=self.options)
        output = Path(assembled["videos"][0]["output"])
        self.assertEqual(assembled["status"], "needs_review")
        self.assertEqual(assembled["videos"][0]["visual_acceptance"], "not_performed")
        self.assertEqual(pipeline.engine.audio_hash(self.source, self.options), pipeline.engine.audio_hash(output, self.options))
        self.assertEqual(before, pipeline.engine.digest(self.source))
        timestamp = output.stat().st_mtime_ns
        pipeline.import_result(folder, 1, 1, parts[0]["input_path"], options=self.options)
        self.assertEqual(pipeline.join(folder, options=self.options)["videos"][0]["output"], str(output))
        self.assertEqual(output.stat().st_mtime_ns, timestamp)

    def test_cancellation_inside_cut_persists_resumable_state(self):
        report = self.prepare()
        flag = {"cancelled": False}
        def interrupted(*args, **kwargs):
            flag["cancelled"] = True
            raise RuntimeError("本地处理已取消")
        with patch.object(pipeline.local_segments, "cut_segments", side_effect=interrupted):
            result = pipeline.resume_prepare(report["batch_dir"], options=self.options,
                                             cancelled=lambda: flag["cancelled"])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(pipeline.status(report["batch_dir"])["status"], "cancelled")
        self.assertEqual(pipeline.resume_prepare(report["batch_dir"], options=self.options)["status"], "waiting_for_results")

    def test_wrong_duration_and_changed_plan_cannot_be_imported_or_reused(self):
        report = self.prepare()
        folder = report["batch_dir"]
        with self.assertRaisesRegex(ValueError, "时长"):
            pipeline.import_result(folder, 1, 1, str(self.source), options=self.options)
        path = Path(folder) / "local-batch.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["videos"][0]["plan"][0]["provider"] = "vozo"
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "计划已变化"):
            pipeline.status(folder)


if __name__ == "__main__":
    unittest.main()
