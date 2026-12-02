"""Restore and publish processed notes to configured cloud and GitHub destinations."""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator

if __package__:
    from .common import read_json_dict, write_json_atomic
    from .integrations.rclone import (
        publish_outputs as publish_rclone_outputs,
        restore_outputs as restore_rclone_outputs,
        validate_destinations as validate_rclone_destinations,
    )
else:
    from common import read_json_dict, write_json_atomic
    from integrations.rclone import (
        publish_outputs as publish_rclone_outputs,
        restore_outputs as restore_rclone_outputs,
        validate_destinations as validate_rclone_destinations,
    )


OUTPUT_DIRECTORIES = (Path("Raw"), Path("reMarkable"), Path("Markdown"))
CLOUD_SYNC_STATE_PATH = Path("Markdown") / ".cloud-sync-state.json"
SMALL_FILE_COMPARE_BYTES = 65_536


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
    """Clone the configured private archive repository into destination."""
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


@contextmanager
def _github_working_tree(
    repository: str, environment: dict[str, str]
) -> Iterator[Path]:
    """Reuse a runner-local Git checkout across pipeline stages when RUNNER_TEMP is set."""
    runner_temp = os.environ.get("RUNNER_TEMP", "").strip()
    if runner_temp:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "__", repository)
        cache_path = Path(runner_temp) / "writings-github-cache" / slug
        if not (cache_path / ".git").exists():
            if cache_path.exists():
                shutil.rmtree(cache_path)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            _clone_github_repository(repository, cache_path, environment)
        yield cache_path
        return

    with tempfile.TemporaryDirectory(prefix="writings-github-") as temporary:
        repository_path = Path(temporary) / "archive"
        _clone_github_repository(repository, repository_path, environment)
        yield repository_path


def _files_match(source_file: Path, destination_file: Path) -> bool:
    """Quickly test whether an existing destination file already matches source_file."""
    try:
        src_stat = source_file.stat()
        dst_stat = destination_file.stat()
    except OSError:
        return False
    if src_stat.st_size != dst_stat.st_size:
        return False
    if src_stat.st_mtime_ns != dst_stat.st_mtime_ns:
        return False
    if src_stat.st_size <= SMALL_FILE_COMPARE_BYTES:
        try:
            return source_file.read_bytes() == destination_file.read_bytes()
        except OSError:
            return False
    return True


def _sync_directory(source_dir: Path, destination_dir: Path) -> None:
    """Incrementally mirror source_dir into destination_dir without rewriting unchanged files."""
    if destination_dir.is_symlink() or (
        destination_dir.exists() and not destination_dir.is_dir()
    ):
        raise RuntimeError(f"Managed output path is not a directory: {destination_dir}")
    destination_dir.mkdir(parents=True, exist_ok=True)

    source_entries = {entry.name: entry for entry in source_dir.iterdir()}
    for existing in list(destination_dir.iterdir()):
        src_match = source_entries.get(existing.name)
        if src_match is None:
            if existing.is_dir() and not existing.is_symlink():
                shutil.rmtree(existing)
            else:
                existing.unlink()
        elif existing.is_dir() and not existing.is_symlink() and not src_match.is_dir():
            shutil.rmtree(existing)
        elif (not existing.is_dir() or existing.is_symlink()) and src_match.is_dir():
            existing.unlink()

    for name, src_entry in sorted(source_entries.items()):
        if src_entry.is_symlink():
            continue
        dst_entry = destination_dir / name
        if src_entry.is_dir():
            _sync_directory(src_entry, dst_entry)
        elif src_entry.is_file() and not _files_match(src_entry, dst_entry):
            shutil.copy2(src_entry, dst_entry)


def _copy_archive_directories(
    source_root: Path,
    destination_root: Path,
    output_directories: tuple[Path, ...],
) -> int:
    """Sync managed output folders from source_root into destination_root."""
    copied = 0
    for output_directory in output_directories:
        source_path = source_root / output_directory
        if not source_path.is_dir():
            continue
        destination_path = destination_root / output_directory
        _sync_directory(source_path, destination_path)
        copied += 1
    return copied


def _publish_github_outputs(
    source_root: Path,
    github_repository: str,
    github_token: str,
    output_directories: tuple[Path, ...],
) -> int:
    """Commit the selected managed folders to the private GitHub archive."""
    environment = _github_environment(github_token.strip())
    with _github_working_tree(github_repository, environment) as repository_path:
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
                    "--quiet",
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
        environment = _github_environment(github_token.strip())
        with _github_working_tree(github_repository, environment) as repository_path:
            github_directories = {
                directory
                for directory in output_directories
                if (repository_path / directory).is_dir()
            }
            copied = _copy_archive_directories(
                repository_path, source_root, output_directories
            )
            print(f"Restored {copied} output folder(s) from GitHub ({github_repository}).")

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
    validate_rclone_destinations(destinations, config_content)
    return copied + restore_rclone_outputs(
        destinations,
        source_root,
        missing_directories,
        config_content,
        github_is_configured=bool(github_repository),
    )


def _github_head_commit(repository_path: Path, environment: dict[str, str]) -> str:
    """Return the current 40-char HEAD SHA of repository_path, or empty string."""
    result = subprocess.run(
        ["git", "-C", str(repository_path), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    if result.returncode != 0 or not isinstance(result.stdout, str):
        return ""
    sha = result.stdout.strip()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else ""


def _cloud_changed_files(
    source_root: Path,
    github_repository: str,
    github_token: str,
    output_directories: tuple[Path, ...],
) -> tuple[list[Path] | None, str]:
    """Return changed non-dot files since the last cloud sync, or None for full sync."""
    state = read_json_dict(source_root / CLOUD_SYNC_STATE_PATH)
    last_commit = state.get("github_commit", "")
    if not isinstance(last_commit, str):
        last_commit = ""
    environment = _github_environment(github_token.strip())
    with _github_working_tree(github_repository, environment) as repository_path:
        head_commit = _github_head_commit(repository_path, environment)
        if (
            not head_commit
            or not last_commit
            or os.environ.get("FORCE_OUTPUT_PUBLISH", "").casefold() == "true"
        ):
            return None, head_commit
        if last_commit == head_commit:
            return [], head_commit
        managed_paths = [
            directory.as_posix()
            for directory in output_directories
            if (source_root / directory).is_dir()
        ]
        if not managed_paths:
            return [], head_commit
        diff_command = [
            "git",
            "-C",
            str(repository_path),
            "diff",
            "--name-only",
            "--diff-filter=ACMRT",
            last_commit,
            head_commit,
            "--",
            *managed_paths,
        ]
        diff = subprocess.run(
            diff_command,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        if diff.returncode != 0:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repository_path),
                    "fetch",
                    "--depth=1",
                    "origin",
                    last_commit,
                ],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )
            diff = subprocess.run(
                diff_command,
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )
        if diff.returncode != 0 or not isinstance(diff.stdout, str):
            return None, head_commit
        changed: list[Path] = []
        for line in diff.stdout.splitlines():
            rel = line.strip()
            if not rel:
                continue
            rel_path = Path(rel)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            if (source_root / rel_path).is_file():
                changed.append(rel_path)
        return changed, head_commit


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
    if destinations:
        validate_rclone_destinations(destinations, config_content)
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
        changed_files: list[Path] | None = None
        head_commit = ""
        if github_repository:
            changed_files, head_commit = _cloud_changed_files(
                source_root,
                github_repository,
                github_token,
                output_directories,
            )
        copied += publish_rclone_outputs(
            destinations,
            source_root,
            output_directories,
            config_content,
            exclude_internal_state=bool(github_repository),
            changed_files=changed_files,
        )
        if github_repository and head_commit:
            write_json_atomic(
                source_root / CLOUD_SYNC_STATE_PATH,
                {"github_commit": head_commit},
            )
            _publish_github_outputs(
                source_root,
                github_repository,
                github_token,
                (Path("Markdown"),),
            )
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
