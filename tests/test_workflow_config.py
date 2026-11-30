"""Actual current-workflow status and reversible retired-config migration."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from video_localizer import workflow_config as workflow


class WorkflowConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "application"
        self.root.mkdir()
        self.app = patch.object(workflow, "app_dir", return_value=self.root)
        self.app.start()
        self.addCleanup(self.app.stop)
        self.vault = patch("video_localizer.config.read_key", side_effect=AssertionError("must not read vault"))
        self.vault.start()
        self.addCleanup(self.vault.stop)
        self.store = patch("video_localizer.config._store_key", side_effect=AssertionError("must not write vault"))
        self.store.start()
        self.addCleanup(self.store.stop)

    def test_status_and_console_setup_do_not_read_old_contents_or_mutate_files(self):
        old = self.root / "settings.json"
        old.write_text('{"key":"do-not-expose-this"}', encoding="utf-8")
        timestamp = old.stat().st_mtime_ns
        state = {"local_processing_ready": True, "local_error": None,
                 "automatic_cloud_workflow_ready": False, "network_contacted": False}
        with patch("video_localizer.local_pipeline.check_setup", return_value=state), \
                patch.object(workflow, "_dialog") as dialog, \
                patch.object(Path, "read_text", side_effect=AssertionError("status must not read files")):
            result = workflow.configure()
            self.assertEqual(result, workflow.summary())
        self.assertFalse(result["automatic_cloud_workflow_ready"])
        self.assertFalse(result["credential_input_supported"])
        self.assertFalse(result["credentials_read"])
        self.assertEqual(result["retired_configuration_files"], ["settings.json"])
        self.assertNotIn("do-not-expose-this", json.dumps(result))
        self.assertEqual(old.stat().st_mtime_ns, timestamp)
        self.assertEqual([p.name for p in self.root.iterdir()], ["settings.json"])
        dialog.assert_not_called()

    def test_migration_moves_only_allowlisted_files_and_is_idempotent(self):
        originals = {"settings.json": b'{"provider":"seedance"}',
                     "profiles.json": b'{"old":"profile"}', "media-upload.json": b'{"endpoint":"retired"}'}
        for name, content in originals.items():
            (self.root / name).write_bytes(content)
        (self.root / "mediakit.json").write_bytes(b"keep mediakit config")
        (self.root / "unrelated.json").write_bytes(b"keep unrelated file")
        result = workflow.migrate_legacy_configuration()
        self.assertEqual(result["status"], "migrated")
        self.assertFalse(result["credentials_changed"])
        self.assertEqual(len(result["archived_files"]), 3)
        for item in result["archived_files"]:
            self.assertEqual(Path(item["archive_path"]).read_bytes(), originals[item["name"]])
            self.assertFalse((self.root / item["name"]).exists())
        self.assertEqual((self.root / "mediakit.json").read_bytes(), b"keep mediakit config")
        self.assertEqual((self.root / "unrelated.json").read_bytes(), b"keep unrelated file")
        again = workflow.migrate_legacy_configuration()
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(again["archived_files"], [])
        self.assertEqual(len(list(Path(result["archive_dir"]).glob("*.json"))), 3)

    def test_recreated_identical_profile_and_changed_revision_preserve_archive(self):
        source = self.root / "settings.json"
        source.write_bytes(b"first version")
        first = workflow.migrate_legacy_configuration()
        source.write_bytes(b"first version")
        duplicate = workflow.migrate_legacy_configuration()
        self.assertEqual(first["archived_files"], duplicate["archived_files"])
        source.write_bytes(b"second version")
        second = workflow.migrate_legacy_configuration()
        self.assertNotEqual(first["archived_files"], second["archived_files"])
        self.assertEqual(Path(first["archived_files"][0]["archive_path"]).read_bytes(), b"first version")
        self.assertEqual(Path(second["archived_files"][0]["archive_path"]).read_bytes(), b"second version")

    def test_invalid_source_preflight_leaves_all_sources_untouched(self):
        source = self.root / "settings.json"
        source.write_bytes(b"preserve this")
        (self.root / "profiles.json").mkdir()
        with self.assertRaisesRegex(ValueError, "普通文件"):
            workflow.migrate_legacy_configuration()
        self.assertEqual(source.read_bytes(), b"preserve this")
        self.assertFalse((self.root / "configuration-archive").exists())

    def test_hardlinked_config_cannot_move_external_file(self):
        outside = self.root.parent / "external.json"
        outside.write_bytes(b"external")
        os.link(outside, self.root / "settings.json")
        with self.assertRaisesRegex(ValueError, "独立普通文件"):
            workflow.migrate_legacy_configuration()
        self.assertEqual(outside.read_bytes(), b"external")
        self.assertTrue((self.root / "settings.json").exists())

    def test_corrupted_existing_archive_aborts_before_move(self):
        source = self.root / "settings.json"
        source.write_bytes(b"preserve source")
        archive = self.root.joinpath(*workflow.ARCHIVE_PARTS)
        archive.mkdir(parents=True)
        target = archive / ("settings-" + hashlib.sha256(source.read_bytes()).hexdigest() + ".json")
        target.write_bytes(b"unexpected archive bytes")
        with self.assertRaisesRegex(ValueError, "归档内容不一致"):
            workflow.migrate_legacy_configuration()
        self.assertEqual(source.read_bytes(), b"preserve source")
        self.assertEqual(target.read_bytes(), b"unexpected archive bytes")

    def test_missing_application_root_is_not_created(self):
        missing = self.root / "not-created"
        with patch.object(workflow, "app_dir", return_value=missing):
            result = workflow.migrate_legacy_configuration()
        self.assertEqual(result["status"], "unchanged")
        self.assertFalse(missing.exists())

    def test_dialog_actions_only_status_and_explicit_assistant_connection(self):
        with patch.object(workflow, "check_setup", return_value={"local_processing_ready": True}) as status:
            self.assertTrue(workflow._dialog_action({"action": "status"})["ok"])
            status.assert_called_once_with()
        with patch("video_localizer.hosts.connect", return_value={"connected": "codex"}) as connect:
            self.assertTrue(workflow._dialog_action({"action": "connect", "host": "codex"})["ok"])
            connect.assert_called_once_with("codex")
        for request in ({"action": "save", "key": "should-not-be-accepted"},
                        {"action": "connect", "host": "unknown"}, {"action": "status", "extra": True}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                workflow._dialog_action(request)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell GUI syntax")
    def test_windows_dialog_syntax_and_no_credential_fields(self):
        path = Path(workflow.__file__).with_name("configuration-dialog.ps1")
        contents = path.read_text(encoding="utf-8")
        for retired in ("Seedance", "Hunyuan", "Ark", "VL_DIALOG_API", "UseSystemPasswordChar", "Add-Field"):
            self.assertNotIn(retired, contents)
        self.assertIn("$details.ReadOnly = $true", contents)
        self.assertIn("云端两步替换尚未接入／实测", contents)
        self.assertIn("V2 API 调用版本待确认", contents)
        script = "$taskTokens = $null; $taskErrors = $null; [void][Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText($env:VL_TEST_WORKFLOW_DIALOG), [ref]$taskTokens, [ref]$taskErrors); if ($taskErrors.Count) { $taskErrors | ForEach-Object { $_.Message }; exit 1 }"
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
                                env={**os.environ, "VL_TEST_WORKFLOW_DIALOG": str(path)})
        self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
