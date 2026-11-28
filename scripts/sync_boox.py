"""Backward-compatible entry point for the Google Drive PDF source."""

from scripts.sync_google_drive import (
    DrivePdf,
    _create_drive_service,
    _download_pdf,
    list_drive_pdfs,
    main,
    safe_component,
    select_latest_pdfs,
    sync_google_drive_pdfs,
)

sync_boox_pdfs = sync_google_drive_pdfs


if __name__ == "__main__":
    main()