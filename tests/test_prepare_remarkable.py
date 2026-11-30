"""Tests for safe extraction, UUID deduplication, and staging of reMarkable archives."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.prepare_remarkable import (
    discover_remarkable_documents,
    prepare_remarkable,
    remarkable_document_paths,
    split_remarkable_documents,
    stage_selected_documents,
)


class PrepareRemarkableTests(unittest.TestCase):
    """Check archive extraction, UUID deduplication, and isolated staging."""

    def test_extracts_notebook_files_into_xochitl_root_and_ignores_zip_slip_paths(self):
        """Expose metadata at the root where Remarks searches for Xochitl files."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            archive = source / "Work" / "Projects" / "notebook.rmdoc"
            archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(archive, "w") as notebook:
                notebook.writestr("abc.metadata", '{"type":"DocumentType"}')
                notebook.writestr("abc.content", "{}")
                notebook.writestr("abc/page-1.rm", "stroke data")
                notebook.writestr("../outside.txt", "must not escape")

            destination = root / "prepared"
            count = prepare_remarkable(source, destination)

            self.assertEqual(count, 3)
            self.assertTrue((destination / "abc.metadata").is_file())
            self.assertTrue((destination / "abc.content").is_file())
            self.assertTrue((destination / "abc" / "page-1.rm").is_file())
            self.assertFalse((root / "outside.txt").exists())

    def test_copies_already_expanded_source_files(self):
        """Copy non-archive files into the prepared source directory."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            source.mkdir()
            (source / "note.metadata").write_text("{}", encoding="utf-8")
            (source / "note.content").write_text("{}", encoding="utf-8")

            destination = root / "prepared"
            self.assertEqual(prepare_remarkable(source, destination), 2)
            self.assertTrue((destination / "note.metadata").exists())
            self.assertTrue((destination / "note.content").exists())

    def test_maps_document_id_to_original_archive_folder(self):
        """Recover the source hierarchy from the metadata inside each archive."""
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "cloud"
            archive = source / "Work" / "Projects" / "Typed note.rmdoc"
            archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(archive, "w") as notebook:
                notebook.writestr("abc.metadata", '{"type":"DocumentType"}')

            self.assertEqual(
                remarkable_document_paths(source),
                {"abc": Path("Work/Projects/Typed note")},
            )

    def test_deduplicates_moved_or_renamed_archives_by_uuid_and_last_modified(self):
        """Select the newer archive when Raw/reMarkable retains an older moved copy."""
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "Raw" / "reMarkable"
            old_archive = source / "Z_OldFolder" / "Old Name.rmdoc"
            new_archive = source / "A_NewFolder" / "New Name.rmdoc"
            old_archive.parent.mkdir(parents=True)
            new_archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(old_archive, "w") as zf:
                zf.writestr(
                    "doc-1.metadata",
                    json.dumps({"lastModified": "1700000000000", "visibleName": "Old Name"}),
                )
            with zipfile.ZipFile(new_archive, "w") as zf:
                zf.writestr(
                    "doc-1.metadata",
                    json.dumps({"lastModified": "1700000999000", "visibleName": "New Name"}),
                )

            discovered = discover_remarkable_documents(source)

            self.assertEqual(len(discovered), 1)
            self.assertEqual(discovered["doc-1"].logical_path, Path("A_NewFolder/New Name"))
            self.assertEqual(
                discovered["doc-1"].seen_archives,
                ("A_NewFolder/New Name.rmdoc", "Z_OldFolder/Old Name.rmdoc"),
            )

    def test_newly_added_archive_path_breaks_equal_timestamp_ties_on_move(self):
        """Prefer the newly seen archive path if a folder move kept lastModified unchanged."""
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "Raw" / "reMarkable"
            old_archive = source / "Z_Old" / "Note.rmdoc"
            new_archive = source / "A_New" / "Note.rmdoc"
            old_archive.parent.mkdir(parents=True)
            new_archive.parent.mkdir(parents=True)
            for path in (old_archive, new_archive):
                with zipfile.ZipFile(path, "w") as zf:
                    zf.writestr("doc-1.metadata", json.dumps({"lastModified": "100"}))

            discovered = discover_remarkable_documents(
                source,
                previous_documents={
                    "doc-1": {"seen_archives": ["Z_Old/Note.rmdoc"]}
                },
            )

            self.assertEqual(discovered["doc-1"].logical_path, Path("A_New/Note"))

    def test_stages_selected_documents_directly_into_isolated_directories(self):
        """Extract only requested documents directly without an intermediate full copy."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Raw" / "reMarkable"
            for doc_id, name in (("keep-id", "Changed"), ("skip-id", "Unchanged")):
                archive = source / f"{name}.rmdoc"
                archive.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(f"{doc_id}.metadata", "{}")
                    zf.writestr(f"{doc_id}/page.rm", "strokes")

            discovered = discover_remarkable_documents(source)
            staged = stage_selected_documents(
                source, [discovered["keep-id"]], root / "staging"
            )

            self.assertEqual(staged, [root / "staging" / "keep-id"])
            self.assertTrue((root / "staging" / "keep-id" / "keep-id.metadata").is_file())
            self.assertFalse((root / "staging" / "skip-id").exists())

    def test_splits_documents_with_only_their_own_page_files(self):
        """Give each Remarks invocation one matching metadata and page namespace."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "prepared"
            source.mkdir()
            for document_id in ("first", "second"):
                (source / f"{document_id}.metadata").write_text(
                    "{}", encoding="utf-8"
                )
                (source / f"{document_id}.content").write_text(
                    "{}", encoding="utf-8"
                )
                page_directory = source / document_id
                page_directory.mkdir()
                (page_directory / "page.rm").write_text(
                    "page data", encoding="utf-8"
                )

            document_directories = split_remarkable_documents(
                source, root / "isolated-documents"
            )

            self.assertEqual(len(document_directories), 2)
            for document_directory in document_directories:
                metadata_files = list(document_directory.glob("*.metadata"))
                self.assertEqual(len(metadata_files), 1)
                document_id = metadata_files[0].stem
                self.assertTrue(
                    (document_directory / f"{document_id}.content").is_file()
                )
                self.assertTrue(
                    (document_directory / document_id / "page.rm").is_file()
                )
                other_id = "second" if document_id == "first" else "first"
                self.assertFalse((document_directory / f"{other_id}.metadata").exists())
                self.assertFalse((document_directory / other_id).exists())

    def test_rejects_invalid_document_ids_before_creating_staging_paths(self):
        """Do not let malformed metadata names escape the staging directory."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "prepared"
            source.mkdir()
            (source / "..metadata").touch()

            with self.assertRaisesRegex(RuntimeError, "Invalid reMarkable document ID"):
                split_remarkable_documents(source, root / "isolated-documents")


if __name__ == "__main__":
    unittest.main()
