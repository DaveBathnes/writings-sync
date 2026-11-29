"""Mirror the newest PDF for each logical note from a Google Drive folder."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any


@dataclass(frozen=True)
class DrivePdf:
    """Describe a Google Drive PDF and its location relative to the source folder."""

    file_id: str
    name: str
    modified_time: str
    relative_path: tuple[str, ...]
    md5_checksum: str = ""


def select_latest_pdfs(
    files: list[DrivePdf], device_folder_levels: int = 1
) -> dict[tuple[str, ...], DrivePdf]:
    """Select the newest copy, comparing paths after configured duplicate folders."""
    selected: dict[tuple[str, ...], DrivePdf] = {}
    for drive_file in files:
        parts = drive_file.relative_path
        logical_parts = parts[device_folder_levels:] if len(parts) > device_folder_levels else parts
        if not logical_parts:
            logical_parts = (drive_file.name,)
        key = tuple(part.casefold() for part in logical_parts)
        previous = selected.get(key)
        if previous is None or (drive_file.modified_time, drive_file.file_id) > (
            previous.modified_time,
            previous.file_id,
        ):
            selected[key] = drive_file
    return selected


def safe_component(value: str) -> str:
    """Make a Google Drive name safe as a Windows- and Linux-compatible path part."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip().rstrip(".")
    if not value or value in {".", ".."}:
        value = "untitled"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", value):
        value = f"_{value}"
    return value


def _relative_output_path(logical_parts: tuple[str, ...]) -> Path:
    """Build a safe local PDF path from its logical Google Drive path parts."""
    safe_parts = [safe_component(part) for part in logical_parts]
    if not Path(safe_parts[-1]).suffix:
        safe_parts[-1] += ".pdf"
    return Path(*safe_parts)


def _remove_stale_managed_files(
    output_dir: Path, previous_files: dict[str, Any], current_files: dict[str, Any]
) -> None:
    """Remove formerly indexed PDFs absent from the complete current Drive listing."""
    root = output_dir.resolve()
    for relative_name in previous_files.keys() - current_files.keys():
        if not isinstance(relative_name, str) or "\\" in relative_name or ":" in relative_name:
            continue
        relative = PurePosixPath(relative_name)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            continue
        target = output_dir.joinpath(*relative.parts)
        try:
            target.resolve().relative_to(root)
        except ValueError:
            continue
        if target.is_file() and not target.is_symlink():
            target.unlink()
            parent = target.parent
            while parent != output_dir and parent.is_dir() and not parent.is_symlink():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent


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


def _download_pdf(service: Any, file_id: str, target: Path) -> None:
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


def sync_google_drive_pdfs(
    service: Any,
    root_folder_id: str,
    output_dir: Path,
    device_folder_levels: int = 1,
    return_change_status: bool = False,
) -> int | tuple[int, bool]:
    """Download each newest logical note and write a Google Drive metadata index."""
    files = list_drive_pdfs(service, root_folder_id)
    latest = select_latest_pdfs(files, device_folder_levels)
    output_dir.mkdir(parents=True, exist_ok=True)
    changed = False
    manifest: dict[str, dict[str, str]] = {}
    used_paths: set[str] = set()
    index_path = output_dir / ".google-drive-sync.json"
    try:
        previous_index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        previous_index = {}
    previous_files = previous_index.get("files", {}) if isinstance(previous_index, dict) else {}
    if not isinstance(previous_files, dict):
        previous_files = {}

    for drive_file in sorted(latest.values(), key=lambda item: item.relative_path):
        logical_parts = (
            drive_file.relative_path[device_folder_levels:]
            if len(drive_file.relative_path) > device_folder_levels
            else drive_file.relative_path
        )
        if not logical_parts:
            logical_parts = (drive_file.name,)
        relative = _relative_output_path(logical_parts)
        if relative.as_posix().casefold() in used_paths:
            relative = relative.with_name(
                f"{relative.stem}-{drive_file.file_id[:8]}{relative.suffix}"
            )
        used_paths.add(relative.as_posix().casefold())
        target = output_dir / relative
        previous = previous_files.get(relative.as_posix(), {})
        same_version = (
            isinstance(previous, dict)
            and previous.get("drive_file_id") == drive_file.file_id
            and previous.get("modified_time", "") == drive_file.modified_time
            and (
                not drive_file.md5_checksum
                or not previous.get("md5_checksum")
                or previous.get("md5_checksum") == drive_file.md5_checksum
            )
        )
        if not (same_version and target.is_file()):
            _download_pdf(service, drive_file.file_id, target)
            changed = True
        manifest[relative.as_posix()] = {
            "drive_file_id": drive_file.file_id,
            "modified_time": drive_file.modified_time,
            "source_path": "/".join(drive_file.relative_path),
            "md5_checksum": drive_file.md5_checksum,
        }

    _remove_stale_managed_files(output_dir, previous_files, manifest)
    if set(previous_files) != set(manifest):
        changed = True
    manifest_content = json.dumps(
        {"files": manifest}, indent=2, ensure_ascii=False
    ) + "\n"
    try:
        existing_manifest = index_path.read_text(encoding="utf-8")
    except OSError:
        existing_manifest = None
    if existing_manifest != manifest_content:
        temporary_index = index_path.with_name(index_path.name + ".tmp")
        temporary_index.write_text(manifest_content, encoding="utf-8")
        os.replace(temporary_index, index_path)
        changed = True
    if return_change_status:
        return len(latest), changed
    return len(latest)


def _create_drive_service(service_account_json: str) -> Any:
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


def main() -> None:
    """Read source settings from the environment and sync the latest Drive PDFs."""
    service_account_json = os.environ.get("GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON", "")
    folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")
    if not service_account_json or not folder_id:
        raise SystemExit(
            "Set GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON and GOOGLE_DRIVE_FOLDER_ID before syncing Google Drive PDFs."
        )
    if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
        raise SystemExit(
            "GOOGLE_DRIVE_FOLDER_ID must be the folder ID from the Drive URL "
            "(the value after /folders/), not a path or full URL."
        )
    try:
        device_folder_levels = int(
            os.environ.get("GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS") or "1"
        )
    except ValueError as exc:
        raise SystemExit(
            "GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS must be a non-negative integer"
        ) from exc
    if device_folder_levels < 0:
        raise SystemExit(
            "GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS must be a non-negative integer"
        )

    service = _create_drive_service(service_account_json)
    from googleapiclient.errors import HttpError

    try:
        count, changed = sync_google_drive_pdfs(
            service,
            folder_id,
            Path(os.environ.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"),
            device_folder_levels,
            return_change_status=True,
        )
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 404:
            raise SystemExit(
                "Google Drive could not find or access the configured source folder. "
                "Check GOOGLE_DRIVE_FOLDER_ID (the value after /folders/) and share "
                "the folder with the service account as Viewer, then update the "
                "GitHub Actions secret."
            ) from exc
        raise
    print(f"Synced {count} latest Google Drive PDF(s).")
    print(f"GOOGLE_DRIVE_SOURCE_CHANGED={str(changed).lower()}")


if __name__ == "__main__":
    main()