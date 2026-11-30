import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


BUILD_PATH = Path(__file__).resolve().parents[1] / "packaging" / "build_windows.py"
SPEC = importlib.util.spec_from_file_location("video_localizer_windows_build", BUILD_PATH)
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


class LauncherIdentityTests(unittest.TestCase):
    def test_lf_and_crlf_checkouts_share_windows_identity_and_legacy_lf_alias(self):
        lf = b'using System;\nclass Launcher {\n    static void Main() {}\n}\n'
        crlf = lf.replace(b"\n", b"\r\n")
        expected = (hashlib.sha256(crlf).hexdigest()[:32], hashlib.sha256(lf).hexdigest()[:32])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Launcher.cs"
            for raw in (lf, crlf):
                with self.subTest(line_endings="CRLF" if b"\r\n" in raw else "LF"):
                    path.write_bytes(raw)
                    self.assertEqual(build.launcher_identities(path), expected)
                    self.assertEqual(path.read_bytes(), raw)

    def test_real_source_change_changes_both_launcher_identities(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Launcher.cs"
            path.write_bytes(b'class Launcher { const int Version = 1; }\r\n')
            original = build.launcher_identities(path)
            path.write_bytes(b'class Launcher { const int Version = 2; }\n')
            changed = build.launcher_identities(path)
        self.assertTrue(set(original).isdisjoint(changed))

    def test_installer_skips_executable_write_for_both_equivalent_identities(self):
        script = (BUILD_PATH.parent / "installer.nsi").read_text(encoding="utf-8")
        guard = script.split('FileRead $1 $2', 1)[1].split('  write_launcher:', 1)[0]
        self.assertIn('StrCmp $2 "${LAUNCHER_ID}" launcher_present', guard)
        self.assertIn('StrCmp $2 "${LAUNCHER_LEGACY_LF_ID}" launcher_present', guard)
        write = script.split('  write_launcher:', 1)[1].split('  launcher_present:', 1)[0]
        self.assertIn('File "${LAUNCHER}"', write)
        self.assertIn('FileWrite $1 "${LAUNCHER_ID}"', write)


class OfflineCacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = Path(self.directory.name)
        self.payload = b"pinned dependency"
        self.spec = {
            "file": "dependency.zip", "url": "https://example.invalid/dependency.zip",
            "sha256": hashlib.sha256(self.payload).hexdigest(),
        }

    def test_verified_cache_is_used_without_network(self):
        target = self.cache / self.spec["file"]
        target.write_bytes(self.payload)
        with patch.object(build.urllib.request, "urlopen") as network:
            self.assertEqual(build.fetch(self.cache, self.spec, offline=True), target)
        network.assert_not_called()

    def test_missing_dependency_fails_without_network(self):
        with patch.object(build.urllib.request, "urlopen") as network:
            with self.assertRaisesRegex(RuntimeError, "Offline dependency cache missing"):
                build.fetch(self.cache, self.spec, offline=True)
        network.assert_not_called()
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_tampered_dependency_is_preserved_and_rejected_without_network(self):
        target = self.cache / self.spec["file"]
        target.write_bytes(b"changed bytes")
        with patch.object(build.urllib.request, "urlopen") as network:
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                build.fetch(self.cache, self.spec, offline=True)
        network.assert_not_called()
        self.assertEqual(target.read_bytes(), b"changed bytes")


class LocalPayloadTests(unittest.TestCase):
    def test_only_local_workflow_is_copied_even_when_legacy_files_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            for name in build.APPLICATION_FILES:
                (source / name).write_text("# local workflow\n", encoding="utf-8")
            for name in ("seedance_batch.py", "mediakit_batch.py", "selfhost_media.py",
                         "vozo_client.py", "old-configuration.ps1", "settings.json"):
                (source / name).write_text("must not ship", encoding="utf-8")
            (source / "__pycache__").mkdir()
            (source / "__pycache__" / "hunyuan.pyc").write_bytes(b"legacy cache")
            output = Path(directory) / "payload"
            build.copy_application(output, source)
            self.assertEqual({path.name for path in output.iterdir()}, set(build.APPLICATION_FILES))

    def test_missing_local_module_stops_before_any_payload_is_written(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            for name in build.APPLICATION_FILES:
                if name != "runtime.py":
                    (source / name).write_text("# local workflow\n", encoding="utf-8")
            output = Path(directory) / "payload"
            with self.assertRaisesRegex(ValueError, "runtime.py"):
                build.copy_application(output, source)
            self.assertFalse(output.exists())

    def test_release_does_not_require_vision_wheels_or_font_downloads(self):
        specs = json.loads(build.LOCKFILE.read_text(encoding="utf-8"))
        self.assertEqual(set(specs), {"python", "ffmpeg", "nsis"})

    def test_silent_update_migrates_after_switch_without_opening_configuration(self):
        script = (BUILD_PATH.parent / "installer.nsi").read_text(encoding="utf-8")
        migration = script.index("nsExec::ExecToStack")
        self.assertLess(script.index("kernel32::MoveFileExW"), migration)
        command = script[migration:script.index("\n", migration)]
        self.assertIn("migrate-configuration", command)
        self.assertNotIn("setup", command)
        self.assertNotIn("--gui", command)
        self.assertIn('StrCmp $1 "0" migration_done', script)
        self.assertIn("configuration-migration-warning.txt", script)
        for line in script.splitlines():
            if line.strip().startswith("MessageBox "):
                self.assertIn("/SD IDOK", line)

    def test_installer_replaces_legacy_shortcut_with_local_workflow(self):
        script = (BUILD_PATH.parent / "installer.nsi").read_text(encoding="utf-8")
        install, uninstall = script.split('Section "Uninstall"', 1)
        self.assertIn('CreateShortCut "$SMPROGRAMS\\Video Localizer 本地工作流.lnk"', install)
        self.assertIn('Delete "$SMPROGRAMS\\Video Localizer 模型配置.lnk"', install)
        self.assertNotIn('CreateShortCut "$SMPROGRAMS\\Video Localizer 模型配置.lnk"', install)
        for name in ("Video Localizer 本地工作流.lnk", "Video Localizer 模型配置.lnk"):
            self.assertIn('Delete "$SMPROGRAMS\\' + name + '"', uninstall)
        labels = [line for line in script.splitlines() if line.startswith("LangString Configure ")]
        self.assertEqual(len(labels), 3)
        self.assertTrue(all("API" not in line and "model" not in line for line in labels))


if __name__ == "__main__":
    unittest.main()
