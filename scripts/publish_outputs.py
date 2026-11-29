"""Restore and publish processed notes to configured cloud and GitHub destinations."""

from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


OUTPUT_DIRECTORIES = (Path("Raw"), Path("reMarkable"), Path("Markdown"))


def _output_directories(google_drive_output_dir: Path) -> tuple[Path, ...]:
    """Validate the configurable archive folder and combine it with standard outputs."""
    directory = Path(google_drive_output_dir)
    if (
        not directory.parts
        or directory == Path(".")
        or directory.is_absolute()
        or ".." in directory.parts
        or any(
            directory == output
            or directory in output.parents
            or output in directory.parents
            for output in OUTPUT_DIRECTORIES
        )
    ):
        raise RuntimeError(
            "GOOGLE_DRIVE_OUTPUT_DIR must be a relative folder outside Raw, reMarkable, and Markdown."
        )
    return (*OUTPUT_DIRECTORIES, directory)


def _selected_output_directories(
    output_directories: tuple[Path, ...], only: tuple[Path, ...] | None
) -> tuple[Path, ...]:
    """Restrict publication to known managed output folders when requested."""
    if only is None:
        return output_directories
    requested = set(only)
    unknown = requested.difference(output_directories)
    if unknown:
        raise RuntimeError(
            "Unknown managed output folder(s): "
            + ", ".join(sorted(path.as_posix() for path in unknown))
        )
    return tuple(directory for directory in output_directories if directory in requested)


def _configured_destinations(
    google_drive_remote: str, onedrive_remote: str
) -> list[tuple[str, str]]:
    """Return configured cloud providers and their non-empty rclone remotes."""
    return [
        (name, remote.strip())
        for name, remote in (
            ("Google Drive", google_drive_remote),
            ("OneDrive", onedrive_remote),
        )
        if remote.strip()
    ]


def _validate_github_configuration(repository: str, token: str) -> str:
    """Validate the optional GitHub repository destination and return its name."""
    repository = repository.strip()
    token = token.strip()
    if not repository and not token:
        return ""
    if not repository or not token:
        raise RuntimeError(
            "Set both OUTPUT_GITHUB_REPOSITORY and OUTPUT_GITHUB_TOKEN for GitHub output."
        )
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeError(
            "OUTPUT_GITHUB_REPOSITORY must use the owner/repository format."
        )
    if not shutil.which("git"):
        raise RuntimeError("git is required when a GitHub output repository is configured.")
    return repository


def _validate_outputs(
    destinations: list[tuple[str, str]],
    config_content: str,
    github_repository: str,
    github_token: str,
) -> str:
    """Validate configured destinations and return the optional GitHub repository."""
    github_repository = _validate_github_configuration(
        github_repository, github_token
    )
    if not destinations and not github_repository:
        raise RuntimeError(
            "Set an output destination: OUTPUT_GOOGLE_DRIVE_REMOTE, "
            "OUTPUT_ONEDRIVE_REMOTE, or OUTPUT_GITHUB_REPOSITORY."
        )
    if destinations:
        if not config_content.strip():
            raise RuntimeError(
                "Set RCLONE_CONFIG_CONTENT for configured rclone destinations."
            )
        if not shutil.which("rclone"):
            raise RuntimeError(
                "rclone is required when rclone output destinations are configured."
            )
    return github_repository


def _github_environment(token: str) -> dict[str, str]:
    """Build a Git environment that authenticates without putting the token in argv."""
    environment = os.environ.copy()
    credentials = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode(
        "ascii"
    )
    environment["GIT_CONFIG_COUNT"] = "1"
    environment["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
    environment["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {credentials}"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    return environment


def _clone_github_repository(
    repository: str, destination: Path, environment: dict[str, str]
) -> None:
    """Clone the configured private archive repository into a temporary directory."""
    subprocess.run(
        [
            "git",
            "clone",
            "--depth=1",
            f"https://github.com/{repository}.git",
            str(destination),
        ],
        check=True,
        env=environment,
    )


def _copy_archive_directories(
    source_root: Path,
    destination_root: Path,
    output_directories: tuple[Path, ...],
) -> int:
    """Replace managed output folders in another archive tree with current contents."""
    copied = 0
    for output_directory in output_directories:
        source_path = source_root / output_directory
        if not source_path.is_dir():
            continue
        destination_path = destination_root / output_directory
        if destination_path.is_symlink() or (
            destination_path.exists() and not destination_path.is_dir()
        ):
            raise RuntimeError(f"Managed output path is not a directory: {destination_path}")
        if destination_path.is_dir():
            shutil.rmtree(destination_path)
        shutil.copytree(source_path, destination_path)
        copied += 1
    return copied


def _publish_github_outputs(
    source_root: Path,
    github_repository: str,
    github_token: str,
    output_directories: tuple[Path, ...],
) -> int:
    """Commit the selected managed folders to the private GitHub archive."""
    temporary_directory = tempfile.TemporaryDirectory(prefix="writings-github-")
    repository_path = Path(temporary_directory.name) / "archive"
    environment = _github_environment(github_token.strip())
    try:
        _clone_github_repository(github_repository, repository_path, environment)
        github_copies = _copy_archive_directories(
            source_root, repository_path, output_directories
        )
        if not github_copies:
            return 0

        managed_paths = [
            directory.as_posix()
            for directory in output_directories
            if (source_root / directory).is_dir()
        ]
        subprocess.run(
            [
                "git",
                "-C",
                str(repository_path),
                "add",
                "--all",
                "--",
                *managed_paths,
            ],
            check=True,
            env=environment,
        )
        staged_changes = subprocess.run(
            ["git", "-C", str(repository_path), "diff", "--cached", "--quiet"],
            check=False,
            env=environment,
        )
        if staged_changes.returncode == 1:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repository_path),
                    "config",
                    "user.name",
                    "Writings Processor",
                ],
                check=True,
                env=environment,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repository_path),
                    "config",
                    "user.email",
                    "writings-processor@users.noreply.github.com",
                ],
                check=True,
                env=environment,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repository_path),
                    "commit",
                    "-m",
                    "Update writings archive",
                ],
                check=True,
                env=environment,
            )
            subprocess.run(
                ["git", "-C", str(repository_path), "push"],
                check=True,
                env=environment,
            )
            print(f"Published updates to GitHub ({github_repository}).")
        elif staged_changes.returncode != 0:
            raise subprocess.CalledProcessError(
                staged_changes.returncode,
                ["git", "diff", "--cached", "--quiet"],
            )
        else:
            print(f"No changes to publish to GitHub ({github_repository}).")
        return github_copies
    finally:
        temporary_directory.cleanup()


def _rclone_environment(
    config_content: str,
) -> tuple[tempfile.TemporaryDirectory, dict[str, str]]:
    """Write a temporary private rclone config and return its process environment."""
    temporary_directory = tempfile.TemporaryDirectory(prefix="writings-rclone-")
    config_path = Path(temporary_directory.name) / "rclone.conf"
    config_path.write_text(config_content, encoding="utf-8")
    if os.name != "nt":
        config_path.chmod(0o600)
    environment = os.environ.copy()
    environment["RCLONE_CONFIG"] = str(config_path)
    return temporary_directory, environment


def _copy_with_rclone(command: list[str], environment: dict[str, str]) -> None:
    """Run an rclone copy and explain the Drive service-account quota failure."""
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            env=environment,
        )
    except subprocess.CalledProcessError as error:
        details = "\n".join(
            value for value in (error.stdout, error.stderr) if isinstance(value, str)
        )
        if "storagequotaexceeded" in details.lower():
            raise RuntimeError(
                "Google Drive rejected this upload because the rclone remote is "
                "using a service account without storage quota. For a My Drive "
                "destination, configure rclone with Google OAuth for your own "
                "account (not service_account_file), then update the output "
                "secrets with `py scripts/configure_secrets.py "
                "--update-google-drive-output`. Service-account uploads require "
                "a Shared Drive or Workspace domain-wide delegation; sharing a "
                "My Drive folder as Editor does not provide upload quota."
            ) from error
        if isinstance(error.stdout, str) and error.stdout:
            print(error.stdout, end="")
        if isinstance(error.stderr, str) and error.stderr:
            print(error.stderr, end="", file=sys.stderr)
        raise
    if isinstance(result.stdout, str) and result.stdout:
        print(result.stdout, end="")
    if isinstance(result.stderr, str) and result.stderr:
        print(result.stderr, end="", file=sys.stderr)


def restore_outputs(
    source_root: Path,
    google_drive_remote: str,
    onedrive_remote: str,
    config_content: str,
    google_drive_output_dir: Path = Path("GoogleDrive"),
    github_repository: str = "",
    github_token: str = "",
) -> int:
    """Restore from GitHub first, using a cloud destination to fill missing folders."""
    destinations = _configured_destinations(google_drive_remote, onedrive_remote)
    github_repository = _validate_github_configuration(
        github_repository, github_token
    )
    if not destinations and not github_repository:
        raise RuntimeError(
            "Set an output destination: OUTPUT_GOOGLE_DRIVE_REMOTE, "
            "OUTPUT_ONEDRIVE_REMOTE, or OUTPUT_GITHUB_REPOSITORY."
        )
    output_directories = _output_directories(google_drive_output_dir)
    copied = 0
    github_directories: set[Path] = set()
    if github_repository:
        temporary_directory = tempfile.TemporaryDirectory(prefix="writings-github-")
        repository_path = Path(temporary_directory.name) / "archive"
        environment = _github_environment(github_token.strip())
        try:
            _clone_github_repository(github_repository, repository_path, environment)
            github_directories = {
                directory
                for directory in output_directories
                if (repository_path / directory).is_dir()
            }
            copied = _copy_archive_directories(
                repository_path, source_root, output_directories
            )
            print(f"Restored {copied} output folder(s) from GitHub ({github_repository}).")
        finally:
            temporary_directory.cleanup()

    if not destinations:
        return copied

    missing_directories = [
        directory
        for directory in output_directories
        if directory not in github_directories
    ]
    if not missing_directories:
        return copied

    if github_repository and not shutil.which("rclone"):
        print(
            "Warning: rclone is not installed; cloud restore is skipped because "
            "the GitHub archive is the primary checkpoint. Run the workflow "
            "manually to bootstrap missing folders from cloud storage.",
            file=sys.stderr,
        )
        return copied

    github_repository = _validate_outputs(
        destinations, config_content, github_repository, github_token
    )
    provider, remote = destinations[0]
    temporary_directory, environment = _rclone_environment(config_content)
    try:
        for output_directory in missing_directories:
            remote_path = f"{remote.rstrip('/')}/{output_directory.as_posix()}"
            local_path = source_root / output_directory
            local_path.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ["rclone", "mkdir", remote_path], check=True, env=environment
                )
                subprocess.run(
                    ["rclone", "copy", remote_path, str(local_path)],
                    check=True,
                    env=environment,
                )
            except subprocess.CalledProcessError as error:
                if not github_repository:
                    raise
                print(
                    f"Warning: Could not restore {output_directory}/ from "
                    f"{provider} ({remote}); continuing with GitHub or current "
                    f"workspace data: {error}",
                    file=sys.stderr,
                )
                continue
            print(f"Restored {output_directory}/ from {provider} ({remote}).")
            copied += 1
    finally:
        temporary_directory.cleanup()
    return copied


def publish_outputs(
    source_root: Path,
    google_drive_remote: str,
    onedrive_remote: str,
    config_content: str,
    google_drive_output_dir: Path = Path("GoogleDrive"),
    github_repository: str = "",
    github_token: str = "",
    only: tuple[Path, ...] | None = None,
    github_only: bool = False,
) -> int:
    """Publish outputs, prioritizing GitHub and optionally skipping cloud destinations."""
    destinations = _configured_destinations(google_drive_remote, onedrive_remote)
    if github_only and not github_repository.strip():
        raise RuntimeError(
            "GitHub-only publishing requires OUTPUT_GITHUB_REPOSITORY and "
            "OUTPUT_GITHUB_TOKEN."
        )
    if github_only:
        destinations = []
    github_repository = _validate_outputs(
        destinations, config_content, github_repository, github_token
    )
    output_directories = _selected_output_directories(
        _output_directories(google_drive_output_dir), only
    )

    copied = 0
    if github_repository:
        copied += _publish_github_outputs(
            source_root,
            github_repository,
            github_token,
            output_directories,
        )

    if destinations:
        temporary_directory, environment = _rclone_environment(config_content)
        try:
            for provider, remote in destinations:
                for output_directory in output_directories:
                    source_path = source_root / output_directory
                    if not source_path.is_dir():
                        continue
                    destination = f"{remote.rstrip('/')}/{output_directory.as_posix()}"
                    _copy_with_rclone(
                        [
                            "rclone",
                            "copy",
                            str(source_path),
                            destination,
                            "--create-empty-src-dirs",
                        ],
                        environment,
                    )
                    print(f"Published {output_directory}/ to {provider} ({remote}).")
                    copied += 1
        finally:
            temporary_directory.cleanup()
    return copied


def main() -> None:
    """Restore or publish configured archive directories based on CLI options."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--only", action="append", type=Path)
    parser.add_argument("--github-only", action="store_true")
    args = parser.parse_args()
    try:
        arguments = (
            Path.cwd(),
            os.environ.get("OUTPUT_GOOGLE_DRIVE_REMOTE", ""),
            os.environ.get("OUTPUT_ONEDRIVE_REMOTE", ""),
            os.environ.get("RCLONE_CONFIG_CONTENT", ""),
            Path(os.environ.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"),
            os.environ.get("OUTPUT_GITHUB_REPOSITORY", ""),
            os.environ.get("OUTPUT_GITHUB_TOKEN", ""),
        )
        if args.restore:
            count = restore_outputs(*arguments)
        else:
            selected = tuple(args.only) if args.only is not None else None
            count = publish_outputs(
                *arguments, only=selected, github_only=args.github_only
            )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    action = "Restored" if args.restore else "Published"
    print(f"{action} {count} output copy operation(s).")


if __name__ == "__main__":
    main()