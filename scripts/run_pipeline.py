"""Validate settings and orchestrate the GitHub Actions note-processing pipeline."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Mapping

if __package__:
    from .prepare_remarkable import split_remarkable_documents
else:
    from prepare_remarkable import split_remarkable_documents


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
RMAPI_REPOSITORY = "https://github.com/ddvk/rmapi.git"
RMAPI_REVISION = "aa60dac8a8dbb1b4eb6a25f2caf2f3daea573373"
REMARKS_REPOSITORY = "https://github.com/Scrybbling-together/remarks.git"
REMARKS_REVISION = "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051"
# The upstream flake lock pins GLIBC 2.42, but current rm-lines-sys needs 2.43+.
REMARKS_NIXPKGS_REVISION = "78cc855faf4382e44b781c23bf9f456b924ef0e2"
REMARKABLE_PLUGIN_REPOSITORY = (
    "https://github.com/TimDommett/Remarkable-Sync---Obsidian-Plugin.git"
)
REMARKABLE_PLUGIN_REVISION = "1.0.9"


class WorkflowConfigurationError(ValueError):
    """Describe invalid workflow settings without exposing any secret values."""


def validate_configuration(environment: Mapping[str, str]) -> dict[str, bool]:
    """Validate configured sources and destinations and return workflow feature flags."""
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
        "REMARKABLE_TOKEN_CONFIGURED": bool(
            environment.get("REMARKABLE_TOKEN_JSON", "").strip()
        ),
        "REMARKABLE_SOURCE_CHANGED": False,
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


def _run(
    command: list[str],
    cwd: Path = REPOSITORY_ROOT,
    env: dict[str, str] | None = None,
    capture_output: bool = False,
    text: bool = False,
):
    """Run a pipeline command from the repository and fail immediately on errors."""
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=True,
        capture_output=capture_output,
        text=text,
    )


def _run_script(script: str, *arguments: str, capture_output: bool = False) -> str:
    """Run one of the repository's existing command-line processing scripts."""
    result = subprocess.run(
        [sys.executable, str(REPOSITORY_ROOT / "scripts" / script), *arguments],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=capture_output,
        text=True,
    )
    return result.stdout.strip() if capture_output else ""


def _runner_temp() -> Path:
    """Return the temporary directory provided by Actions or the local system."""
    return Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())


def _prepare_rmapi() -> tuple[Path, Path]:
    """Build rmapi and create its private runner-local authentication file."""
    runner_temp = _runner_temp()
    source_directory = runner_temp / "rmapi-source"
    executable = runner_temp / "rmapi"
    if executable.is_file():
        print("Using cached rmapi executable.")
    else:
        if source_directory.exists():
            shutil.rmtree(source_directory)
        _run(["git", "init", str(source_directory)])
        _run(["git", "-C", str(source_directory), "remote", "add", "origin", RMAPI_REPOSITORY])
        _run(
            [
                "git",
                "-C",
                str(source_directory),
                "fetch",
                "--depth=1",
                "origin",
                RMAPI_REVISION,
            ]
        )
        _run(
            ["git", "-C", str(source_directory), "checkout", "--detach", "FETCH_HEAD"]
        )
        _run(["go", "build", "-o", str(executable), "."], cwd=source_directory)

    config_file = runner_temp / ".rmapi"
    config_content = os.environ.get("RMAPI_CONFIG_YAML", "")
    if config_content.strip():
        import yaml

        try:
            config = yaml.safe_load(config_content)
        except yaml.YAMLError as error:
            raise WorkflowConfigurationError(
                "RMAPI_CONFIG_YAML must contain valid YAML."
            ) from error
        if not isinstance(config, dict):
            raise WorkflowConfigurationError("RMAPI_CONFIG_YAML must be a YAML mapping.")
        config.pop("usertoken", None)
        device_token = os.environ.get("RMAPI_DEVICE_TOKEN", "").strip()
        if device_token:
            config["devicetoken"] = device_token
        config_file.write_text(
            yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
        )
    else:
        device_token = os.environ.get("RMAPI_DEVICE_TOKEN", "")
        if not device_token.strip():
            raise WorkflowConfigurationError(
                "Missing rmapi credentials; provide RMAPI_CONFIG_YAML or RMAPI_DEVICE_TOKEN."
            )
        config_file.write_text(f"devicetoken: {device_token}\n", encoding="utf-8")
    config_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return executable, config_file


def _sync_remarkable(executable: Path, config_file: Path) -> bool:
    """Download reMarkable data to a staging directory and refresh its archive safely."""
    runner_temp = _runner_temp()
    download_directory = Path(
        tempfile.mkdtemp(prefix="raw-remarkable-", dir=runner_temp)
    )
    environment = os.environ.copy()
    environment["RMAPI_CONFIG"] = str(config_file)
    try:
        _run(
            [
                str(executable),
                "-ni",
                "mget",
                "-o",
                str(download_directory),
                "-i",
                "/",
            ],
            env=environment,
        )
        archive_root = REPOSITORY_ROOT / "Raw"
        archive_root.mkdir(parents=True, exist_ok=True)
        destination = archive_root / "reMarkable"
        previous = archive_root / ".reMarkable-previous"
        if previous.exists():
            shutil.rmtree(previous)
        if destination.exists():
            destination.rename(previous)
        try:
            shutil.move(str(download_directory), str(destination))
        except OSError:
            if previous.exists() and not destination.exists():
                previous.rename(destination)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    finally:
        if download_directory.exists():
            shutil.rmtree(download_directory)

    changed = (
        _run_script(
            "remarkable_source_hash.py",
            "Raw/reMarkable",
            "Raw/.remarkable-source-state.json",
            capture_output=True,
        )
        == "true"
    )
    print(f"reMarkable source changed: {str(changed).lower()}")
    return changed


def sync_sources() -> None:
    """Restore prior outputs and download the configured sources for this run."""
    _run_script("publish_outputs.py", "--restore")
    environment = os.environ
    remarkable_changed = False
    google_drive_changed = False
    if environment.get("REMARKABLE_ENABLED", "false").casefold() == "true":
        executable, config_file = _prepare_rmapi()
        remarkable_changed = _sync_remarkable(executable, config_file)
    if environment.get("GOOGLE_DRIVE_ENABLED", "false").casefold() == "true":
        output = _run_script("sync_google_drive.py", capture_output=True)
        output_lines = output.splitlines()
        change_marker = next(
            (
                line
                for line in output_lines
                if line.startswith("GOOGLE_DRIVE_SOURCE_CHANGED=")
            ),
            None,
        )
        google_drive_changed = (
            change_marker.split("=", 1)[1].casefold() == "true"
            if change_marker is not None
            else True
        )
        for line in output_lines:
            if not line.startswith("GOOGLE_DRIVE_SOURCE_CHANGED="):
                print(line)
    print(f"Google Drive source changed: {str(google_drive_changed).lower()}")
    _write_github_environment(
        {
            "REMARKABLE_SOURCE_CHANGED": remarkable_changed,
            "GOOGLE_DRIVE_SOURCE_CHANGED": google_drive_changed,
        }
    )


def _reset_directory(directory: Path) -> None:
    """Replace a generated directory with an empty one before rendering fresh data."""
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)


def _render_preferred_pdfs(plugin_directory: Path) -> None:
    """Run the configured high-quality reMarkable PDF renderer."""
    _run(
        [
            "git",
            "clone",
            "--depth=1",
            "--branch",
            REMARKABLE_PLUGIN_REVISION,
            REMARKABLE_PLUGIN_REPOSITORY,
            str(plugin_directory),
        ]
    )
    _run(["npm", "--prefix", str(plugin_directory), "install", "--no-audit", "--no-fund"])

    token_file = Path.home() / ".remarkable-sync" / "token.json"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(os.environ["REMARKABLE_TOKEN_JSON"], encoding="utf-8")
    token_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
    _run(
        [
            str(plugin_directory / "node_modules" / ".bin" / "tsx"),
            str(plugin_directory / "run-sync.ts"),
        ]
    )


def _render_remarks(input_directory: Path, output_directory: Path) -> None:
    """Build and run the open-source Remarks renderer for reMarkable exports."""
    _run_script(
        "prepare_remarkable.py", "Raw/reMarkable", str(input_directory)
    )
    output_directory.mkdir(parents=True, exist_ok=True)
    if not any(path.is_file() for path in input_directory.rglob("*")):
        print("No unpacked reMarkable files to process.")
        return
    if not any(input_directory.glob("*.metadata")):
        raise RuntimeError(
            "Prepared reMarkable input has no root-level .metadata files. "
            "Remarks requires the raw Xochitl file layout; verify that the "
            "downloaded .rmdoc archives contain their document metadata."
        )

    document_input_root = Path(
        tempfile.mkdtemp(prefix="remarks-documents-", dir=_runner_temp())
    )
    document_directories = split_remarkable_documents(
        input_directory, document_input_root
    )

    remarks_source = _runner_temp() / "remarks-source"
    if remarks_source.exists():
        shutil.rmtree(remarks_source)
    _run(
        [
            "git",
            "clone",
            "--filter=blob:none",
            REMARKS_REPOSITORY,
            str(remarks_source),
        ]
    )
    _run(
        ["git", "-C", str(remarks_source), "checkout", REMARKS_REVISION]
    )
    _run(
        [
            "nix",
            "build",
            "--override-input",
            "nixpkgs",
            f"github:NixOS/nixpkgs/{REMARKS_NIXPKGS_REVISION}",
            ".#dockerBin",
        ],
        cwd=remarks_source,
    )
    load_result = _run(
        ["docker", "load", "--input", str(remarks_source / "result")],
        capture_output=True,
        text=True,
    )
    image = next(
        (
            line.removeprefix("Loaded image: ")
            for line in load_result.stdout.splitlines()
            if line.startswith("Loaded image: remarks-bin:")
        ),
        None,
    )
    if image is None:
        raise RuntimeError("Docker did not report loading the expected Remarks image.")
    print(f"Loaded Remarks Docker image {image}.")
    for document_directory in document_directories:
        _run(
            [
                "docker",
                "run",
                "--rm",
                "--volume",
                f"{document_directory}:/in",
                "--volume",
                f"{output_directory}:/out",
                image,
                "/in",
                "/out",
            ]
        )


def process_and_publish() -> None:
    """Render changed reMarkable documents, transcribe eligible PDFs, then publish outputs."""
    environment = os.environ
    remarkable_changed = (
        environment.get("REMARKABLE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    remarkable_enabled = environment.get("REMARKABLE_ENABLED", "false").casefold() == "true"
    google_drive_enabled = (
        environment.get("GOOGLE_DRIVE_ENABLED", "false").casefold() == "true"
    )
    google_drive_changed = (
        environment.get("GOOGLE_DRIVE_SOURCE_CHANGED", "false").casefold() == "true"
    )
    force_publish = (
        environment.get("FORCE_OUTPUT_PUBLISH", "false").casefold() == "true"
    )
    if not remarkable_changed and not google_drive_changed:
        print("No source changes detected; skipping transcription and processing.")
        if force_publish:
            print("Publishing all output folders as requested by the manual run.")
            _run_script("publish_outputs.py")
        else:
            print("Skipping output publication because nothing changed.")
        return

    runner_temp = _runner_temp()
    remarks_input = runner_temp / "remarks-input"
    remarks_output = runner_temp / "remarks-output"

    if remarkable_enabled and remarkable_changed:
        _reset_directory(REPOSITORY_ROOT / "reMarkable")
        _reset_directory(remarks_input)
        _reset_directory(remarks_output)
        if environment.get("REMARKABLE_TOKEN_JSON", "").strip():
            _render_preferred_pdfs(runner_temp / "remarkable-plugin")
        _render_remarks(remarks_input, remarks_output)
        _run_script(
            "publish_remarkable_pdfs.py", str(remarks_output), "reMarkable"
        )
    else:
        remarks_output.mkdir(parents=True, exist_ok=True)

    transcription_arguments = [
        "--remarkable-dir",
        "reMarkable",
        "--remarks-dir",
        str(remarks_output),
        "--output-dir",
        "Markdown",
    ]
    if not remarkable_enabled or not remarkable_changed:
        transcription_arguments.append("--skip-remarkable")
    if not google_drive_enabled or not google_drive_changed:
        transcription_arguments.append("--skip-google-drive")
    _run_script("transcribe_pdfs.py", *transcription_arguments)

    if remarkable_enabled and remarkable_changed:
        _run_script(
            "remarkable_source_hash.py",
            "Raw/reMarkable",
            "Raw/.remarkable-source-state.json",
            "--update",
        )
    if force_publish:
        _run_script("publish_outputs.py")
        return

    publish_directories: list[str] = []
    if remarkable_enabled and remarkable_changed:
        publish_directories.extend(("Raw", "reMarkable"))
    if google_drive_enabled and google_drive_changed:
        google_drive_output_dir = (
            Path(environment.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive")
            .as_posix()
        )
        publish_directories.append(google_drive_output_dir)
    publish_directories.append("Markdown")
    publish_arguments = [
        value
        for directory in publish_directories
        for value in ("--only", directory)
    ]
    _run_script("publish_outputs.py", *publish_arguments)


def main() -> None:
    """Run the requested workflow phase from the Actions runner environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("validate", "sync", "process"))
    args = parser.parse_args()
    try:
        if args.phase == "validate":
            flags = validate_configuration(os.environ)
            _write_github_environment(flags)
            print("Source and output configuration is valid.")
        elif args.phase == "sync":
            sync_sources()
        else:
            process_and_publish()
    except WorkflowConfigurationError as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()