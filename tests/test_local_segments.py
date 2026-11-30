"""Real synthetic media checks for user-selected local segment assembly."""

import copy
import os
from pathlib import Path
import tempfile
import unittest

from video_localizer import local_segments as local


class ManualPartitionTests(unittest.TestCase):
    def test_complete_video_and_manual_routing(self):
        choices = [{"start_frame": 0, "end_frame": 20, "provider": "mediakit"},
                   {"start_frame": 20, "end_frame": 50, "provider": "vozo"},
                   {"start_frame": 50, "end_frame": 60, "provider": "passthrough"}]
        self.assertEqual(local.validate_segments(choices, {"frame_count": 60}), choices)
        self.assertEqual(local.validate_segments(
            [{"start_frame": 0, "end_frame": 60, "provider": "vozo"}], {"frame_count": 60})[0]["provider"], "vozo")

    def test_gaps_overlap_unsorted_missing_tail_and_invalid_provider_are_rejected(self):
        for choices in (
            [{"start_frame": 1, "end_frame": 60, "provider": "vozo"}],
            [{"start_frame": 0, "end_frame": 30, "provider": "vozo"},
             {"start_frame": 29, "end_frame": 60, "provider": "mediakit"}],
            [{"start_frame": 30, "end_frame": 60, "provider": "vozo"},
             {"start_frame": 0, "end_frame": 30, "provider": "mediakit"}],
            [{"start_frame": 0, "end_frame": 59, "provider": "vozo"}],
            [{"start_frame": 0, "end_frame": 60, "provider": "automatic"}],
            [{"start_frame": False, "end_frame": 60, "provider": "vozo"}],
        ):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                local.validate_segments(choices, {"frame_count": 60})


MEDIA = all(os.environ.get(name) for name in
            ("VIDEO_LOCALIZER_TEST_FFMPEG", "VIDEO_LOCALIZER_TEST_FFPROBE"))


@unittest.skipUnless(MEDIA, "Set VIDEO_LOCALIZER_TEST_FFMPEG/FFPROBE for synthetic segment tests")
class LocalSegmentMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="local-segments-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name).resolve()
        cls.options = {"ffmpeg": os.environ["VIDEO_LOCALIZER_TEST_FFMPEG"],
                       "ffprobe": os.environ["VIDEO_LOCALIZER_TEST_FFPROBE"]}
        cls.source = cls.root / "original ' colors.mp4"
        local._run([
            cls.options["ffmpeg"], "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=red:s=320x180:r=30:d=1",
            "-f", "lavfi", "-i", "color=green:s=320x180:r=30:d=1",
            "-f", "lavfi", "-i", "color=blue:s=320x180:r=30:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[video]",
            "-map", "[video]", "-map", "3:a", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-t", "3", str(cls.source)])
        cls.info = local.inspect_source(cls.source, cls.options)
        cls.choices = [{"start_frame": 0, "end_frame": 30, "provider": "mediakit"},
                       {"start_frame": 30, "end_frame": 60, "provider": "vozo"},
                       {"start_frame": 60, "end_frame": 90, "provider": "passthrough"}]

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="work ' unicode 中文 ", dir=self.root))
        self.manifest = local.cut_segments(self.source, self.work, self.choices, self.options)

    def candidates(self):
        paths = []
        for index, (size, fps) in enumerate((("160:90", "24"), ("320:180", "60"))):
            path = self.work / f"cloud-{index}.mp4"
            local._run(local.engine.ffinput(self.options["ffmpeg"], Path(self.manifest["segments"][index]["path"])) +
                       ["-map", "0:v:0", "-an", "-vf", f"scale={size},fps={fps}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)])
            paths.append(path)
        return paths + [None]

    def rgb(self, path, seconds):
        data = local._run(local.engine.ffinput(self.options["ffmpeg"], path) +
                          ["-ss", str(seconds), "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "pipe:1"])
        self.assertEqual(len(data), 3)
        return list(data)

    def test_mixed_sizes_fps_original_order_audio_and_frame_timeline(self):
        self.assertEqual(self.info["frame_count"], 90)
        self.assertEqual([item["frame_count"] for item in self.manifest["segments"]], [30, 30, 30])
        candidates = self.candidates()
        original_hash = local.engine.digest(self.source)
        result = local.join_segments(self.source, self.manifest, candidates, self.work / "joined.mp4", self.options)
        output = Path(result["path"])
        self.assertEqual(result["frame_count"], 90)
        self.assertEqual(result["fps_ratio"], "30")
        self.assertEqual((result["width"], result["height"]), (320, 180))
        self.assertEqual(result["duration_seconds"], 3)
        self.assertEqual(result["visual_acceptance"], "not_performed")
        self.assertEqual(local.engine.audio_hash(output, self.options), local.engine.audio_hash(self.source, self.options))
        self.assertEqual(local.engine.digest(self.source), original_hash)
        for seconds, channel in ((.5, 0), (1.5, 1), (2.5, 2)):
            rgb = self.rgb(output, seconds)
            self.assertGreater(rgb[channel], max(rgb[(channel + 1) % 3], rgb[(channel + 2) % 3]) + 50)

    def test_resume_preserves_cut_files_and_rejects_changed_saved_piece(self):
        times = {item["path"]: Path(item["path"]).stat().st_mtime_ns for item in self.manifest["segments"]}
        self.assertEqual(local.cut_segments(self.source, self.work, self.choices, self.options), self.manifest)
        self.assertEqual(times, {path: Path(path).stat().st_mtime_ns for path in times})
        with Path(self.manifest["segments"][0]["path"]).open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "哈希变化"):
            local.cut_segments(self.source, self.work, self.choices, self.options)

    def test_changed_duration_or_aspect_does_not_create_an_output(self):
        candidates = self.candidates()
        for name, changes, message in (
            ("short", ["-t", "0.8"], "时长改变"),
            ("square", ["-vf", "scale=180:180,setsar=1"], "画幅比例改变"),
        ):
            changed = self.work / (name + ".mp4")
            local._run(local.engine.ffinput(self.options["ffmpeg"], candidates[0]) +
                       changes + ["-c:v", "libx264", "-preset", "ultrafast", "-an", str(changed)])
            output = self.work / (name + "-joined.mp4")
            with self.assertRaisesRegex(ValueError, message):
                local.join_segments(self.source, self.manifest, [changed, candidates[1], None], output, self.options)
            self.assertFalse(output.exists())
            self.assertTrue(changed.is_file())

    def test_missing_candidate_tampered_plan_and_existing_output_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "缺少云端"):
            local.join_segments(self.source, self.manifest, [None, None, None], self.work / "missing.mp4", self.options)
        tampered = copy.deepcopy(self.manifest)
        tampered["segments"][0]["end_frame"] = 29
        with self.assertRaisesRegex(ValueError, "空隙"):
            local.join_segments(self.source, tampered, [None, None, None], self.work / "tampered.mp4", self.options)
        output = self.work / "existing.mp4"
        output.write_bytes(b"existing user file")
        with self.assertRaisesRegex(ValueError, "尚不存在"):
            local.join_segments(self.source, self.manifest, [None, None, None], output, self.options)
        self.assertEqual(output.read_bytes(), b"existing user file")

    def test_cancellation_stops_before_cutting_new_files(self):
        destination = self.work / "cancelled"
        with self.assertRaisesRegex(RuntimeError, "已取消"):
            local.cut_segments(self.source, destination, self.choices, self.options, cancelled=lambda: True)
        self.assertFalse(destination.exists())

    def test_single_whole_video_without_audio(self):
        source = self.work / "silent.mp4"
        local._run(local.engine.ffinput(self.options["ffmpeg"], self.source) +
                   ["-map", "0:v:0", "-an", "-c:v", "copy", str(source)])
        choices = [{"start_frame": 0, "end_frame": 90, "provider": "passthrough"}]
        manifest = local.cut_segments(source, self.work / "silent-work", choices, self.options)
        result = local.join_segments(source, manifest, [None], self.work / "silent-joined.mp4", self.options)
        self.assertEqual(result["frame_count"], 90)
        self.assertFalse(local.inspect_source(Path(result["path"]), self.options)["has_audio"])


if __name__ == "__main__":
    unittest.main()
