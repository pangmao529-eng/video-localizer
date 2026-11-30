"""Exercise the exact local release files without legacy or vision modules."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("local_release_build", ROOT / "packaging" / "build_windows.py")
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


class LocalDistributionTests(unittest.TestCase):
    def test_packaged_entrypoints_import_without_legacy_or_vision_libraries(self):
        code = r'''
import importlib, importlib.abc, json, pkgutil, sys
sys.path.insert(0, sys.argv[1])
blocked = {"hunyuan", "controller", "executor", "model", "context", "media",
           "frame_program", "quality_rules", "batch", "backend", "seedance",
           "seedance_batch", "seedance_segment_batch", "seedance_server_batch",
           "seedance_segments", "seedance_client", "selfhost_media", "mediakit_batch",
           "mediakit_client", "mediakit_subtitles", "mediakit_config", "vozo_client"}
class RejectUnused(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"cv2", "numpy", "PIL"}:
            raise AssertionError("Unused vision library requested: " + fullname)
        if fullname.startswith("video_localizer.") and fullname.split(".")[1] in blocked:
            raise AssertionError("Legacy module requested: " + fullname)
sys.meta_path.insert(0, RejectUnused())
import video_localizer
names = {module.name for module in pkgutil.iter_modules(video_localizer.__path__)}
assert names.isdisjoint(blocked), sorted(names & blocked)
for name in sorted(names):
    importlib.import_module("video_localizer." + name)
print(json.dumps({"modules": sorted(names)}))
'''
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            app = sandbox / "app"
            build.copy_application(app / "video_localizer")
            configuration = sandbox / "user-data"
            configuration.mkdir()
            env = {key: value for key, value in os.environ.items() if not key.startswith("VIDEO_LOCALIZER_")}
            env["LOCALAPPDATA"] = str(configuration)
            result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", code, str(app)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            self.assertEqual(result.stderr, b"")
            expected = sorted(Path(name).stem for name in build.APPLICATION_FILES
                              if name.endswith(".py") and name != "__init__.py")
            self.assertEqual(json.loads(result.stdout), {"modules": expected})
            self.assertEqual(list(configuration.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
