"""Tests for recursive Google Drive PDF discovery and duplicate-note syncing."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.sync_google_drive import (
    DrivePdf,
    list_drive_pdfs,
    safe_component,
    select_latest_pdfs,
    sync_google_drive_pdfs,
)


class FakeRequest:
    """Provide the minimal execute interface used by Google Drive API requests."""

    def __init__(self, value):
        """Store the fake API response returned by execute."""
        self.value = value

    def execute(self):
        """Return the configured fake API response."""
        return self.value


class FakeDriveFiles:
    """Simulate a Drive files resource over an in-memory folder hierarchy."""

    def __init__(self, folders):
        """Keep the mapping from folder IDs to their child entries."""
        self.folders = folders

    def list(self, q, **_kwargs):
        """Return children for the parent ID encoded in the API query."""
        parent_id = q.split("'")[1]
        return FakeRequest({"files": self.folders.get(parent_id, [])})


class FakeDriveService:
    """Expose the fake files resource through the Drive service interface."""

    def __init__(self, folders):
        """Create a fake files resource backed by the supplied hierarchy."""
        self._files = FakeDriveFiles(folders)

    def files(self):
        """Return the fake Drive files resource."""
        return self._files


class GoogleDriveSyncTests(unittest.TestCase):
    """Exercise recursive listing, duplicate selection, and archive synchronization."""

    def test_lists_pdfs_recursively_below_device_folders(self):
        """Discover PDF files nested beneath a device folder and a note folder."""
        service = FakeDriveService(
            {
                "onyx": [
                    {
                        "id": "device-a",
                        "name": "Tablet A",
                        "mimeType": "application/vnd.google-apps.folder",
                    }
                ],
                "device-a": [
                    {
                        "id": "journal",
                        "name": "Journal",
                        "mimeType": "application/vnd.google-apps.folder",
                    }
                ],
                "journal": [
                    {
                        "id": "pdf-id",
                        "name": "Today.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2025-01-02T10:00:00Z",
                    }
                ],
            }
        )

        files = list_drive_pdfs(service, "onyx")

        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].relative_path, ("Tablet A", "Journal", "Today.pdf"))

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
                """Write the selected fake Drive file ID to the requested target."""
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
                """Write stable test bytes for the selected Drive file."""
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


if __name__ == "__main__":
    unittest.main()