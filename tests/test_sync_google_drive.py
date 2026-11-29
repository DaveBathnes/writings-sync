"""Tests for Google Drive PDF synchronization error handling."""

import os
import sys
import types
import unittest
from unittest.mock import patch

from scripts.sync_google_drive import main


class GoogleDriveSyncTests(unittest.TestCase):
    """Report missing or inaccessible source folders with actionable guidance."""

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
        self, _create_service, sync_google_drive_pdfs
    ):
        """Turn the API's 404 into directions for correcting folder ID or access."""
        class HttpError(Exception):
            """Stand in for googleapiclient's HTTP error without that dependency."""

            def __init__(self):
                self.resp = types.SimpleNamespace(status=404)

        errors = types.ModuleType("googleapiclient.errors")
        errors.HttpError = HttpError
        googleapiclient = types.ModuleType("googleapiclient")
        googleapiclient.__path__ = []
        sync_google_drive_pdfs.side_effect = HttpError()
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