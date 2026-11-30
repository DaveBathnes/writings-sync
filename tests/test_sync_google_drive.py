"""Tests for batched Google Drive PDF discovery, deduplication, and error handling."""

import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.sync_google_drive import (
    DrivePdf,
    list_drive_pdfs,
    main,
    safe_component,
    select_latest_pdfs,
    sync_google_drive_pdfs,
)


class FakeRequest:
    """Provide the minimal execute interface used by Google Drive API requests."""

    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeDriveFiles:
    """Simulate a Drive files resource over an in-memory folder hierarchy."""

    def __init__(self, folders):
        self.folders = folders
        self.queries = []

    def list(self, q, **_kwargs):
        self.queries.append(q)
        parent_ids = re.findall(r"'([^']+)' in parents", q)
        items = []
        for parent_id in parent_ids:
            for entry in self.folders.get(parent_id, []):
                enriched = dict(entry)
                enriched.setdefault("parents", [parent_id])
                items.append(enriched)
        return FakeRequest({"files": items})


class FakeDriveService:
    """Expose the fake files resource through the Drive service interface."""

    def __init__(self, folders):
        self._files = FakeDriveFiles(folders)

    def files(self):
        return self._files


class GoogleDriveSyncTests(unittest.TestCase):
    """Exercise batched recursive listing, duplicate selection, and error handling."""

    def test_lists_pdfs_recursively_and_batches_sibling_folder_queries(self):
        """Query sibling folders in one Drive API request per tree depth level."""
        service = FakeDriveService(
            {
                "onyx": [
                    {
                        "id": "device-a",
                        "name": "Tablet A",
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                    {
                        "id": "device-b",
                        "name": "Tablet B",
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                ],
                "device-a": [
                    {
                        "id": "journal",
                        "name": "Journal",
                        "mimeType": "application/vnd.google-apps.folder",
                    }
                ],
                "device-b": [
                    {
                        "id": "pdf-b",
                        "name": "Sketch.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-03T10:00:00Z",
                    }
                ],
                "journal": [
                    {
                        "id": "pdf-a",
                        "name": "Today.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-02T10:00:00Z",
                    }
                ],
            }
        )

        files = list_drive_pdfs(service, "onyx")

        self.assertEqual(len(files), 2)
        self.assertEqual(
            {f.relative_path for f in files},
            {("Tablet A", "Journal", "Today.pdf"), ("Tablet B", "Sketch.pdf")},
        )
        # 3 depth levels (onyx -> [device-a, device-b] -> journal) = 3 queries total, not 4.
        self.assertEqual(len(service.files().queries), 3)

    def test_selects_latest_copy_after_device_folder(self):
        """Choose the most recently modified matching note across device folders."""
        older = DrivePdf(
            "id-a", "Meeting.pdf", "2025-01-01T10:00:00Z", ("Tablet A", "Work", "Meeting.pdf")
        )
        newer = DrivePdf(
            "id-b", "Meeting.pdf", "2025-01-02T10:00:00Z", ("Tablet B", "Work", "Meeting.pdf")
        )

        selected = select_latest_pdfs([older, newer])

        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[("work", "meeting.pdf")], newer)

    def test_keeps_same_named_notes_in_different_folders(self):
        """Keep notes with matching filenames when their logical folders differ."""
        first = DrivePdf("id-a", "Notes.pdf", "2025-01-01", ("Tablet A", "Work", "Notes.pdf"))
        second = DrivePdf("id-b", "Notes.pdf", "2025-01-02", ("Tablet B", "Home", "Notes.pdf"))

        selected = select_latest_pdfs([first, second])

        self.assertEqual(set(selected), {("work", "notes.pdf"), ("home", "notes.pdf")})

    def test_sanitizes_unsafe_windows_path_components(self):
        """Replace unsafe filename characters and reserved Windows device names."""
        self.assertEqual(safe_component("CON"), "_CON")
        self.assertEqual(safe_component("ideas: 2025?.pdf"), "ideas_ 2025_.pdf")

    def test_sync_removes_previously_managed_paths_missing_from_drive(self):
        """Mirror removals and moves while preserving untracked archived PDFs."""
        service = FakeDriveService(
            {
                "source-folder": [
                    {
                        "id": "device-a",
                        "name": "Tablet A",
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                    {
                        "id": "device-b",
                        "name": "Tablet B",
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                ],
                "device-a": [
                    {
                        "id": "old-note",
                        "name": "Today.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-01T10:00:00Z",
                    }
                ],
                "device-b": [
                    {
                        "id": "new-note",
                        "name": "Today.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-02T10:00:00Z",
                    }
                ],
            }
        )

        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary)
            old_path = archive / "Old Folder" / "Today.pdf"
            old_path.parent.mkdir()
            old_path.write_text("old source", encoding="utf-8")
            (archive / "unrelated.pdf").write_text("untracked", encoding="utf-8")
            (archive / ".google-drive-sync.json").write_text(
                '{"files":{"Old Folder/Today.pdf":{"drive_file_id":"old-note"}}}',
                encoding="utf-8",
            )

            def download(_service, file_id, target):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(file_id, encoding="utf-8")

            with patch("scripts.sync_google_drive._download_pdf", side_effect=download):
                count, changed = sync_google_drive_pdfs(
                    service,
                    "source-folder",
                    archive,
                    return_change_status=True,
                )

            self.assertEqual(count, 1)
            self.assertTrue(changed)
            self.assertEqual((archive / "Today.pdf").read_text(encoding="utf-8"), "new-note")
            self.assertFalse(old_path.exists())
            self.assertEqual((archive / "unrelated.pdf").read_text(encoding="utf-8"), "untracked")
            self.assertTrue((archive / ".google-drive-sync.json").is_file())

    def test_sync_skips_download_for_unchanged_drive_file_version(self):
        """Reuse a local PDF when its file ID and Drive version metadata are unchanged."""
        service = FakeDriveService(
            {
                "source-folder": [
                    {
                        "id": "note-id",
                        "name": "Today.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-02T10:00:00Z",
                        "md5Checksum": "abc123",
                    }
                ]
            }
        )

        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary)

            def download(_service, _file_id, target):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"unchanged PDF")

            with patch("scripts.sync_google_drive._download_pdf", side_effect=download) as fetch:
                sync_google_drive_pdfs(service, "source-folder", archive)
                manifest_path = archive / ".google-drive-sync.json"
                manifest_modified = manifest_path.stat().st_mtime_ns
                count, changed = sync_google_drive_pdfs(
                    service,
                    "source-folder",
                    archive,
                    return_change_status=True,
                )

            fetch.assert_called_once()
            self.assertEqual(count, 1)
            self.assertFalse(changed)
            self.assertEqual(manifest_path.stat().st_mtime_ns, manifest_modified)

    @patch("scripts.sync_google_drive._create_drive_service")
    def test_main_rejects_placeholder_folder_id_before_connecting(self, create_service):
        """Reject a placeholder ID before creating a client or requesting Drive data."""
        with patch.dict(
            os.environ,
            {
                "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "service-account-json",
                "GOOGLE_DRIVE_FOLDER_ID": ".",
            },
            clear=True,
        ), self.assertRaisesRegex(SystemExit, "GOOGLE_DRIVE_FOLDER_ID"):
            main()

        create_service.assert_not_called()

    @patch("scripts.sync_google_drive.sync_google_drive_pdfs")
    @patch("scripts.sync_google_drive._create_drive_service", return_value=object())
    def test_main_explains_drive_folder_not_found(
        self, _create_service, sync_pdfs
    ):
        """Turn the API's 404 into directions for correcting folder ID or access."""
        class HttpError(Exception):
            def __init__(self):
                self.resp = types.SimpleNamespace(status=404)

        errors = types.ModuleType("googleapiclient.errors")
        errors.HttpError = HttpError
        googleapiclient = types.ModuleType("googleapiclient")
        googleapiclient.__path__ = []
        sync_pdfs.side_effect = HttpError()
        with patch.dict(
            os.environ,
            {
                "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "service-account-json",
                "GOOGLE_DRIVE_FOLDER_ID": "valid-folder-id",
            },
            clear=True,
        ), patch.dict(
            sys.modules,
            {"googleapiclient": googleapiclient, "googleapiclient.errors": errors},
        ), self.assertRaisesRegex(SystemExit, "GOOGLE_DRIVE_FOLDER_ID"):
            main()


if __name__ == "__main__":
    unittest.main()
