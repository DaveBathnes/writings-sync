"""rclone operations for Google Drive and OneDrive output destinations."""

from __future__ import annotations

import configparser
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from ..common import obscure_name
except ImportError:
    from common import obscure_name


Destination = tuple[str, str]
_RCLONE_LOG_PATH_PATTERN = re.compile(
    r"^((?:<\d+>)?(?:ERROR|WARNING|NOTICE)\s*:\s*)(.+?)(:\s+.+)$"
)


def validate_destinations(destinations: list[Destination], config_content: str) -> None:
    """Ensure every configured cloud output has a matching rclone section."""
    config = configparser.RawConfigParser(interpolation=None, strict=False)
    try:
        config.read_string(config_content)
    except configparser.Error as error:
        raise RuntimeError(
            "RCLONE_CONFIG_CONTENT is not a valid rclone configuration."
        ) from error

    missing = [
        (provider, remote.partition(":")[0])
        for provider, remote in destinations
        if remote.partition(":")[0] not in config.sections()
    ]
    if missing:
        details = ", ".join(
            f"{provider} ({remote})" for provider, remote in missing
        )
        raise RuntimeError(
            "RCLONE_CONFIG_CONTENT is missing the rclone remote section required by "
            f"{details}. Each configured output destination must have a matching "
            "section in the shared rclone config. This can happen when a one-provider "
            "repair replaces the config while another cloud output remains configured; "
            "update the config to include every configured cloud remote, or remove an "
            "unused output destination secret."
        )


def create_environment(config_content: str) -> tuple[tempfile.TemporaryDirectory, dict[str, str]]:
    """Write a temporary private rclone config and return its process environment."""
    temporary_directory = tempfile.TemporaryDirectory(prefix="writings-rclone-")
    config_path = Path(temporary_directory.name) / "rclone.conf"
    config_path.write_text(config_content, encoding="utf-8")
    if os.name != "nt":
        config_path.chmod(0o600)
    environment = os.environ.copy()
    environment["RCLONE_CONFIG"] = str(config_path)
    return temporary_directory, environment


def _sanitize_rclone_line(line: str) -> str:
    """Obscure file/folder paths in rclone error or warning log lines."""
    stripped = line.rstrip("\r\n")
    ending = line[len(stripped) :]
    match = _RCLONE_LOG_PATH_PATTERN.match(stripped)
    if not match:
        return line
    prefix, target, suffix = match.groups()
    return f"{prefix}[{obscure_name(target.strip())}]{suffix}{ending}"


def _copy(command: list[str], environment: dict[str, str]) -> None:
    """Run an rclone copy with rate-limit pacing and sanitized log output."""
    command = [
        *command,
        "--stats=30s",
        "--stats-one-line",
        "--fast-list",
        "--no-update-modtime",
        "--tpslimit",
        "12",
        "--tpslimit-burst",
        "12",
        "--checkers",
        "6",
        "--transfers",
        "4",
        "--retries",
        "3",
        "--low-level-retries",
        "5",
        "--contimeout",
        "30s",
        "--timeout",
        "2m",
    ]
    output: list[str] = []
    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=environment,
    ) as process:
        if process.stdout is not None:
            for line in process.stdout:
                print(_sanitize_rclone_line(line), end="", flush=True)
                output.append(line)
        return_code = process.wait()

    if return_code:
        error = subprocess.CalledProcessError(
            return_code, command, output="".join(output)
        )
        details = error.stdout if isinstance(error.stdout, str) else ""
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
        raise error


def restore_outputs(
    destinations: list[Destination],
    source_root: Path,
    missing_directories: list[Path],
    config_content: str,
    github_is_configured: bool,
) -> int:
    """Restore missing local output folders from the first configured cloud remote."""
    if not destinations or not missing_directories:
        return 0
    provider, remote = destinations[0]
    temporary_directory, environment = create_environment(config_content)
    restored = 0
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
                if not github_is_configured:
                    raise
                print(
                    f"Warning: Could not restore {output_directory}/ from "
                    f"{provider} ({remote}); continuing with GitHub or current "
                    f"workspace data: {error}",
                    file=sys.stderr,
                )
                continue
            print(f"Restored {output_directory}/ from {provider} ({remote}).")
            restored += 1
    finally:
        temporary_directory.cleanup()
    return restored


def publish_outputs(
    destinations: list[Destination],
    source_root: Path,
    output_directories: tuple[Path, ...],
    config_content: str,
    exclude_internal_state: bool = False,
) -> int:
    """Copy managed folders to each configured rclone-backed cloud destination."""
    if not destinations:
        return 0
    temporary_directory, environment = create_environment(config_content)
    copied = 0
    extra_flags = (
        ["--exclude", ".*", "--exclude", ".*/**"]
        if exclude_internal_state
        else []
    )
    try:
        for provider, remote in destinations:
            for output_directory in output_directories:
                source_path = source_root / output_directory
                if not source_path.is_dir():
                    continue
                destination = f"{remote.rstrip('/')}/{output_directory.as_posix()}"
                started = time.monotonic()
                _copy(
                    [
                        "rclone",
                        "copy",
                        str(source_path),
                        destination,
                        "--create-empty-src-dirs",
                        *extra_flags,
                    ],
                    environment,
                )
                elapsed = time.monotonic() - started
                print(
                    f"Published {output_directory}/ to {provider} ({remote}) "
                    f"in {elapsed:.1f}s."
                )
                copied += 1
    finally:
        temporary_directory.cleanup()
    return copied