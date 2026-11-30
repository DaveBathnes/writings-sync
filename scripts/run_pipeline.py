"""Validate settings and orchestrate the GitHub Actions note-processing pipeline."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Mapping

if __package__:
    from .common import read_json_dict, write_json_atomic, write_private_log
    from .integrations import remarkable as remarkable_integration
    from .publish_outputs import publish_outputs, restore_outputs
    from .remarkable_source_hash import save_source_fingerprint
    from .sync_google_drive import sync_from_environment as sync_google_drive_from_env
    from .transcribe_pdfs import (
        DEFAULT_GEMINI_MODEL,
        MARKDOWN_FORMAT_VERSION,
        MARKDOWN_FORMAT_VERSION_KEY,
        _pending_sources,
        _store_pending_sources,
        transcribe_pdf_sources,
    )
else:
    import integrations.remarkable as remarkable_integration
    from common import read_json_dict, write_json_atomic, write_private_log
    from publish_outputs import publish_outputs, restore_outputs
    from remarkable_source_hash import save_source_fingerprint
    from sync_google_drive import sync_from_environment as sync_google_drive_from_env
    from transcribe_pdfs import (
        DEFAULT_GEMINI_MODEL,
        MARKDOWN_FORMAT_VERSION,
        MARKDOWN_FORMAT_VERSION_KEY,
        _pending_sources,
        _store_pending_sources,
        transcribe_pdf_sources,
    )


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
RMAPI_REPOSITORY = remarkable_integration.RMAPI_REPOSITORY
RMAPI_REVISION = remarkable_integration.RMAPI_REVISION
REMARKS_REPOSITORY = remarkable_integration.REMARKS_REPOSITORY
REMARKS_REVISION = remarkable_integration.REMARKS_REVISION
REMARKS_NIXPKGS_REVISION = remarkable_integration.REMARKS_NIXPKGS_REVISION
RENDERED_SOURCES_KEY = "_rendered_sources"
REMARKABLE_RENDER_VERSION_KEY = "_remarkable_render_version"
REMARKABLE_RENDER_VERSION = 3
_configure_remarks_fontconfig = remarkable_integration.configure_remarks_fontconfig


class WorkflowConfigurationError(ValueError):
    """Describe invalid workflow settings without exposing any secret values."""


def _remarkable_device_settings(
    environment: Mapping[str, str],
) -> tuple[str, dict[str, str]]:
    """Read an optional document-ID map and default renderer device profile."""
    try:
        return remarkable_integration.device_settings(environment)
    except ValueError as exc:
        raise WorkflowConfigurationError(str(exc)) from exc


def validate_configuration(environment: Mapping[str, str]) -> dict[str, bool]:
    """Validate configured sources and destinations and return workflow feature flags."""
    _remarkable_device_settings(environment)
    google_service_account = bool(
        environment.get("GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    )
    google_folder_id_value = environment.get("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    google_folder_id = bool(google_folder_id_value)
    if google_service_account != google_folder_id:
        raise WorkflowConfigurationError(
            "Configure both GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON and "
            "GOOGLE_DRIVE_FOLDER_ID for the Google Drive source."
        )
    if google_folder_id and not re.fullmatch(
        r"[A-Za-z0-9_-]+", google_folder_id_value
    ):
        raise WorkflowConfigurationError(
            "GOOGLE_DRIVE_FOLDER_ID must be the folder ID from the Drive URL "
            "(the value after /folders/), not a path or full URL."
        )
    google_drive_enabled = google_service_account and google_folder_id

    rmapi_configured = bool(environment.get("RMAPI_CONFIG_YAML", "").strip())
    rmapi_device_token = bool(environment.get("RMAPI_DEVICE_TOKEN", "").strip())
    rmapi_user_token = bool(environment.get("RMAPI_USER_TOKEN", "").strip())
    remarkable_enabled = rmapi_configured or rmapi_device_token or rmapi_user_token
    if remarkable_enabled and not (rmapi_configured or rmapi_device_token):
        raise WorkflowConfigurationError(
            "Configure RMAPI_CONFIG_YAML or RMAPI_DEVICE_TOKEN for the reMarkable source."
        )
    if not google_drive_enabled and not remarkable_enabled:
        raise WorkflowConfigurationError(
            "Configure at least one source: Google Drive or reMarkable."
        )

    github_repository = bool(
        environment.get("OUTPUT_GITHUB_REPOSITORY", "").strip()
    )
    github_token = bool(environment.get("OUTPUT_GITHUB_TOKEN", "").strip())
    if github_repository != github_token:
        raise WorkflowConfigurationError(
            "Configure both OUTPUT_GITHUB_REPOSITORY and OUTPUT_GITHUB_TOKEN "
            "for GitHub output."
        )

    google_drive_output = bool(
        environment.get("OUTPUT_GOOGLE_DRIVE_REMOTE", "").strip()
    )
    onedrive_output = bool(environment.get("OUTPUT_ONEDRIVE_REMOTE", "").strip())
    if not google_drive_output and not onedrive_output and not github_repository:
        raise WorkflowConfigurationError(
            "Set at least one output destination: OUTPUT_GOOGLE_DRIVE_REMOTE, "
            "OUTPUT_ONEDRIVE_REMOTE, or OUTPUT_GITHUB_REPOSITORY."
        )

    rclone_configured = google_drive_output or onedrive_output
    if rclone_configured and not environment.get("RCLONE_CONFIG_CONTENT", "").strip():
        raise WorkflowConfigurationError(
            "Set RCLONE_CONFIG_CONTENT for configured rclone destinations."
        )

    return {
        "GOOGLE_DRIVE_ENABLED": google_drive_enabled,
        "REMARKABLE_ENABLED": remarkable_enabled,
        "RCLONE_CONFIGURED": bool(rclone_configured),
        "GITHUB_OUTPUT_CONFIGURED": bool(github_repository),
        "REMARKABLE_SOURCE_CHANGED": False,
        "REMARKABLE_RENDER_REQUIRED": False,
        "GOOGLE_DRIVE_SOURCE_CHANGED": False,
    }


def _write_github_environment(values: Mapping[str, bool]) -> None:
    """Append non-secret feature flags to GitHub Actions' environment file."""
    environment_file = os.environ.get("GITHUB_ENV")
    if not environment_file:
        return
    with Path(environment_file).open("a", encoding="utf-8") as output:
        for name, value in values.items():
            output.write(f"{name}={str(value).lower()}\n")


def _has_untranscribed_pdfs(
    source_name: str,
    source_dir: Path,
    state: Mapping[str, object],
    target_model: str | None = None,
) -> bool:
    """Return True if any PDF lacks a completed transcription at target_model."""
    if not source_dir.is_dir():
        return False
    for pdf_path in source_dir.rglob("*"):
        if (
            not pdf_path.is_file()
            or pdf_path.suffix.casefold() != ".pdf"
            or pdf_path.name.casefold().endswith("_remarks.pdf")
        ):
            continue
        cache_key = f"{source_name}/{pdf_path.relative_to(source_dir).as_posix()}"
        entry = state.get(cache_key)
        if not isinstance(entry, Mapping) or not entry.get("complete", True):
            return True
        if target_model and entry.get("model") != target_model:
            return True
    return False


def _load_transcription_state() -> dict:
    """Load persisted note state used to resume work after a runner is replaced."""
    return read_json_dict(REPOSITORY_ROOT / "Markdown" / ".transcription-state.json")


def _mark_transcription_sources_pending(sources: set[str]) -> None:
    """Persist that newly synced source data still needs its transcription stage."""
    state = _load_transcription_state()
    pending = _pending_sources(state)
    pending.update(sources)
    _store_pending_sources(state, pending)
    if "reMarkable" in sources:
        rendered_sources = state.get(RENDERED_SOURCES_KEY, [])
        if isinstance(rendered_sources, list):
            rendered_sources = [
                source for source in rendered_sources if source != "reMarkable"
            ]
            if rendered_sources:
                state[RENDERED_SOURCES_KEY] = rendered_sources
            else:
                state.pop(RENDERED_SOURCES_KEY, None)
    write_json_atomic(
        REPOSITORY_ROOT / "Markdown" / ".transcription-state.json", state
    )


def _mark_remarkable_rendered() -> None:
    """Persist that rendered reMarkable PDFs are ready to resume transcription."""
    state = _load_transcription_state()
    rendered_sources = state.get(RENDERED_SOURCES_KEY, [])
    if not isinstance(rendered_sources, list):
        rendered_sources = []
    if "reMarkable" not in rendered_sources:
        rendered_sources.append("reMarkable")
    state[RENDERED_SOURCES_KEY] = rendered_sources
    state[REMARKABLE_RENDER_VERSION_KEY] = REMARKABLE_RENDER_VERSION
    write_json_atomic(
        REPOSITORY_ROOT / "Markdown" / ".transcription-state.json", state
    )


def _remarkable_render_is_current(state: dict) -> bool:
    """Return whether the restored output has PDFs from the current source snapshot."""
    rendered_sources = state.get(RENDERED_SOURCES_KEY, [])
    return (
        isinstance(rendered_sources, list)
        and "reMarkable" in rendered_sources
        and state.get(REMARKABLE_RENDER_VERSION_KEY) == REMARKABLE_RENDER_VERSION
    )


def _output_settings(environment: Mapping[str, str]):
    """Build common output arguments from environment settings."""
    return (
        REPOSITORY_ROOT,
        environment.get("OUTPUT_GOOGLE_DRIVE_REMOTE", ""),
        environment.get("OUTPUT_ONEDRIVE_REMOTE", ""),
        environment.get("RCLONE_CONFIG_CONTENT", ""),
        Path(environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"),
        environment.get("OUTPUT_GITHUB_REPOSITORY", ""),
        environment.get("OUTPUT_GITHUB_TOKEN", ""),
    )


def _restore_archive(environment: Mapping[str, str]) -> int:
    """Restore persisted managed folders into REPOSITORY_ROOT."""
    return restore_outputs(*_output_settings(environment))


def _publish_archive(
    environment: Mapping[str, str],
    only: tuple[Path, ...] | None = None,
    github_only: bool = False,
) -> int:
    """Publish selected managed folders to configured destinations."""
    return publish_outputs(
        *_output_settings(environment),
        only=only,
        github_only=github_only,
    )


def _publish_checkpoint(*directories: str) -> None:
    """Persist an intermediate checkpoint, targeting GitHub only when configured."""
    environment = os.environ
    github_only = bool(environment.get("OUTPUT_GITHUB_REPOSITORY", "").strip())
    only = tuple(Path(directory) for directory in directories) if directories else None
    _publish_archive(environment, only=only, github_only=github_only)


def _run(
    command: list[str],
    cwd: Path = REPOSITORY_ROOT,
    env: dict[str, str] | None = None,
    capture_output: bool = False,
    text: bool = False,
):
    """Run an external CLI command and fail immediately on errors."""
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=True,
        capture_output=capture_output,
        text=text,
    )


def _runner_temp() -> Path:
    """Return the temporary directory provided by Actions or the local system."""
    return Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())


def _prepare_rmapi() -> tuple[Path, Path]:
    """Build rmapi and create its private runner-local authentication file."""
    try:
        return remarkable_integration.prepare_rmapi(
            _runner_temp(), os.environ, _run
        )
    except ValueError as exc:
        raise WorkflowConfigurationError(str(exc)) from exc


def _sync_remarkable(executable: Path, config_file: Path) -> bool:
    """Incrementally update the restored raw archive with reMarkable changes."""
    return remarkable_integration.sync_source(
        REPOSITORY_ROOT,
        executable,
        config_file,
        os.environ,
        _run,
    )


def _sync_google_drive(environment: Mapping[str, str]) -> bool:
    """Incrementally sync Google Drive PDFs in-process and return change status."""
    _count, changed = sync_google_drive_from_env(environment, REPOSITORY_ROOT)
    return changed


def sync_sources() -> None:
    """Restore prior outputs and download the configured sources for this run."""
    environment = os.environ
    _restore_archive(environment)

    remarkable_enabled = (
        environment.get("REMARKABLE_ENABLED", "false").casefold() == "true"
    )
    google_drive_enabled = (
        environment.get("GOOGLE_DRIVE_ENABLED", "false").casefold() == "true"
    )
    remarkable_changed = False
    google_drive_changed = False

    if remarkable_enabled:
        executable, config_file = _prepare_rmapi()
        remarkable_changed = _sync_remarkable(executable, config_file)
    if google_drive_enabled:
        google_drive_changed = _sync_google_drive(environment)

    newly_synced_sources = set()
    if remarkable_changed:
        newly_synced_sources.add("reMarkable")
    if google_drive_changed:
        newly_synced_sources.add("Google Drive")

    if newly_synced_sources:
        if remarkable_changed:
            save_source_fingerprint(
                REPOSITORY_ROOT / "Raw" / "reMarkable",
                REPOSITORY_ROOT / "Raw" / ".remarkable-source-state.json",
            )
        _mark_transcription_sources_pending(newly_synced_sources)

        changed_directories = []
        if "reMarkable" in newly_synced_sources:
            changed_directories.append("Raw")
        if "Google Drive" in newly_synced_sources:
            changed_directories.append(
                Path(environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive")
                .as_posix()
            )
        changed_directories.append("Markdown")
        print("Publishing downloaded source snapshots before rendering/transcription.")
        _publish_checkpoint(*changed_directories)

    target_model = environment.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    state = _load_transcription_state()
    pending_sources = _pending_sources(state)
    markdown_upgrade_needed = bool(state) and (
        state.get(MARKDOWN_FORMAT_VERSION_KEY) != MARKDOWN_FORMAT_VERSION
    )
    remarkable_changed = remarkable_changed or (
        remarkable_enabled
        and (
            "reMarkable" in pending_sources
            or markdown_upgrade_needed
            or _has_untranscribed_pdfs(
                "reMarkable", REPOSITORY_ROOT / "reMarkable", state, target_model
            )
        )
    )
    remarkable_changed = remarkable_changed or (
        remarkable_enabled and not _remarkable_render_is_current(state)
    )
    remarkable_render_required = remarkable_changed and (
        not _remarkable_render_is_current(state)
    )
    google_drive_changed = (
        google_drive_changed
        or (
            google_drive_enabled
            and ("Google Drive" in pending_sources or markdown_upgrade_needed)
        )
        or (
            google_drive_enabled
            and _has_untranscribed_pdfs(
                "Google Drive",
                REPOSITORY_ROOT
                / Path(environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"),
                state,
                target_model,
            )
        )
    )
    print(f"reMarkable source changed: {str(remarkable_changed).lower()}")
    print(f"Google Drive source changed: {str(google_drive_changed).lower()}")
    if remarkable_changed or google_drive_changed:
        write_private_log(
            REPOSITORY_ROOT / "Markdown" / ".sync.log",
            f"Sync started: reMarkable_changed={remarkable_changed}, "
            f"render_required={remarkable_render_required}, "
            f"google_drive_changed={google_drive_changed}",
        )
    _write_github_environment(
        {
            "REMARKABLE_SOURCE_CHANGED": remarkable_changed,
            "REMARKABLE_RENDER_REQUIRED": remarkable_render_required,
            "GOOGLE_DRIVE_SOURCE_CHANGED": google_drive_changed,
        }
    )


def _render_remarks(input_directory: Path, output_directory: Path) -> None:
    """Build and run the open-source Remarks renderer for unpacked reMarkable files."""
    remarkable_integration.render(
        REPOSITORY_ROOT,
        _runner_temp(),
        os.environ,
        input_directory,
        output_directory,
        _run,
        configure_fontconfig=_configure_remarks_fontconfig,
        write_github_environment=_write_github_environment,
    )


def _render_remarkable_incremental() -> int:
    """Incrementally render changed reMarkable documents in a single container."""
    return remarkable_integration.render_incremental(
        REPOSITORY_ROOT,
        _runner_temp(),
        os.environ,
        REMARKABLE_RENDER_VERSION,
        _run,
        configure_fontconfig=_configure_remarks_fontconfig,
        write_github_environment=_write_github_environment,
    )


def render_changed_sources() -> None:
    """Render changed reMarkable inputs and checkpoint PDFs before transcription."""
    environment = os.environ
    remarkable_changed = (
        environment.get("REMARKABLE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    render_required = environment.get("REMARKABLE_RENDER_REQUIRED")
    if render_required is None:
        render_required = str(remarkable_changed).lower()
    render_required = render_required.casefold() == "true"
    remarkable_enabled = (
        environment.get("REMARKABLE_ENABLED", "false").casefold() == "true"
    )
    if not remarkable_enabled or not render_required:
        print("No changed reMarkable source; skipping rendering.")
        return

    _render_remarkable_incremental()
    _mark_remarkable_rendered()
    _publish_checkpoint("reMarkable", "Markdown")


def _transcribe_sources(
    include_remarkable: bool, include_google_drive: bool
) -> int:
    """Run PDF transcription in-process."""
    environment = os.environ
    google_drive_subdir = Path(
        environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"
    )
    remarks_output = _runner_temp() / "remarks-output"
    return transcribe_pdf_sources(
        REPOSITORY_ROOT / google_drive_subdir,
        REPOSITORY_ROOT / "reMarkable",
        remarks_output if remarks_output.is_dir() else None,
        REPOSITORY_ROOT / "Markdown",
        environment.get("GEMINI_API_KEY", ""),
        environment.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
        include_remarkable=include_remarkable,
        include_google_drive=include_google_drive,
        checkpoint_callback=(
            (lambda: _publish_checkpoint("Markdown"))
            if environment.get("OUTPUT_GITHUB_REPOSITORY", "").strip()
            else None
        ),
    )


def transcribe_changed_sources() -> None:
    """Transcribe PDFs selected by the sync stage, reusing saved page progress."""
    environment = os.environ
    remarkable_changed = (
        environment.get("REMARKABLE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    remarkable_enabled = (
        environment.get("REMARKABLE_ENABLED", "false").casefold() == "true"
    )
    google_drive_enabled = (
        environment.get("GOOGLE_DRIVE_ENABLED", "false").casefold() == "true"
    )
    google_drive_changed = (
        environment.get("GOOGLE_DRIVE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    if not remarkable_changed and not google_drive_changed:
        print("No changed sources or pending transcriptions; skipping Gemini.")
        return

    try:
        _transcribe_sources(
            include_remarkable=remarkable_enabled and remarkable_changed,
            include_google_drive=google_drive_enabled and google_drive_changed,
        )
    except Exception as error:
        if environment.get("OUTPUT_GITHUB_REPOSITORY", "").strip():
            try:
                _publish_checkpoint("Markdown")
            except Exception as checkpoint_error:
                error.add_note(
                    "Also failed to checkpoint partial Gemini progress to GitHub: "
                    f"{checkpoint_error}"
                )
        raise


def publish_changed_outputs() -> None:
    """Publish changed managed folders after processing succeeds."""
    environment = os.environ
    remarkable_changed = (
        environment.get("REMARKABLE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    google_drive_changed = (
        environment.get("GOOGLE_DRIVE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    force_publish = (
        environment.get("FORCE_OUTPUT_PUBLISH", "false").casefold() == "true"
    )
    if not remarkable_changed and not google_drive_changed:
        if force_publish:
            print("Publishing all output folders as requested by the manual run.")
            _publish_archive(environment)
        else:
            print("No changed outputs; skipping publication.")
        return

    if force_publish:
        _publish_archive(environment)
        return

    changed_directories: list[Path] = []
    if remarkable_changed:
        changed_directories.extend((Path("Raw"), Path("reMarkable")))
    if google_drive_changed:
        changed_directories.append(
            Path(environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive")
        )
    changed_directories.append(Path("Markdown"))
    _publish_archive(environment, only=tuple(changed_directories))


def process_and_publish() -> None:
    """Run rendering, transcription, and publishing in order for local callers."""
    render_changed_sources()
    transcribe_changed_sources()
    publish_changed_outputs()


def main() -> None:
    """Run the requested workflow phase from the Actions runner environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "phase",
        choices=("validate", "sync", "render", "transcribe", "publish", "process"),
    )
    args = parser.parse_args()
    try:
        if args.phase == "validate":
            flags = validate_configuration(os.environ)
            _write_github_environment(flags)
            print("Source and output configuration is valid.")
        elif args.phase == "sync":
            sync_sources()
        elif args.phase == "render":
            render_changed_sources()
        elif args.phase == "transcribe":
            transcribe_changed_sources()
        elif args.phase == "publish":
            publish_changed_outputs()
        else:
            process_and_publish()
    except (WorkflowConfigurationError, ValueError, RuntimeError) as error:
        if isinstance(error, WorkflowConfigurationError):
            raise SystemExit(str(error)) from error
        raise


if __name__ == "__main__":
    main()
