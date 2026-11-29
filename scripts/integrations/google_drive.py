"""Google Drive API operations used by the Google Drive sync stage."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def list_drive_pdfs(service: Any, root_folder_id: str) -> list[DrivePdf]:
    """Walk every folder below the configured Google Drive location and list PDFs."""
    pending: list[tuple[str, tuple[str, ...]]] = [(root_folder_id, ())]
    visited: set[str] = set()
    results: list[DrivePdf] = []

    while pending:
        parent_id, parent_path = pending.pop()
        if parent_id in visited:
            continue
        visited.add(parent_id)
        page_token = None
        while True:
            response = (
                service.files()
                .list(
                    q=f"'{parent_id}' in parents and trashed = false",
                    spaces="drive",
                    pageSize=1000,
                    pageToken=page_token,
                    fields="nextPageToken,files(id,name,mimeType,modifiedTime,md5Checksum)",
                    includeItemsFromAllDrives=True,
                    supportsAllDrives=True,
                )
                .execute()
            )
            for entry in response.get("files", []):
                name = str(entry.get("name", ""))
                path = parent_path + (name,)
                if entry.get("mimeType") == "application/vnd.google-apps.folder":
                    pending.append((entry["id"], path))
                elif (
                    entry.get("mimeType") == "application/pdf"
                    or name.casefold().endswith(".pdf")
                ):
                    results.append(
                        DrivePdf(
                            file_id=entry["id"],
                            name=name,
                            modified_time=entry.get("modifiedTime", ""),
                            relative_path=path,
                            md5_checksum=entry.get("md5Checksum", ""),
                        )
                    )
            page_token = response.get("nextPageToken")
            if not page_token:
                break

    return results


def download_pdf(service: Any, file_id: str, target: Path) -> None:
    """Download a Drive PDF to a temporary file before atomically replacing its target."""
    from googleapiclient.http import MediaIoBaseDownload

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".download")
    try:
        with temporary.open("wb") as destination:
            downloader = MediaIoBaseDownload(
                destination, service.files().get_media(fileId=file_id)
            )
            complete = False
            while not complete:
                _, complete = downloader.next_chunk()
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def create_read_only_service(service_account_json: str) -> Any:
    """Create a read-only Google Drive API client from service-account JSON."""
    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError("Install the packages listed in requirements.txt") from exc

    try:
        service_account_info = json.loads(service_account_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError("GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON must contain JSON") from exc

    credentials = Credentials.from_service_account_info(
        service_account_info,
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


@dataclass(frozen=True)
class DrivePdf:
    """Describe a Google Drive PDF and its location relative to the source folder."""

    file_id: str
    name: str
    modified_time: str
    relative_path: tuple[str, ...]
    md5_checksum: str = ""