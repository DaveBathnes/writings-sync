"""Guide users through setup and configure this repository's Actions secrets."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from typing import Any


MANAGED_SECRETS = frozenset(
    {
        "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON",
        "GOOGLE_DRIVE_FOLDER_ID",
        "GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS",
        "GOOGLE_DRIVE_OUTPUT_DIR",
        "RMAPI_CONFIG_YAML",
        "RMAPI_DEVICE_TOKEN",
        "RMAPI_USER_TOKEN",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "RCLONE_CONFIG_CONTENT",
        "OUTPUT_GOOGLE_DRIVE_REMOTE",
        "OUTPUT_ONEDRIVE_REMOTE",
        "OUTPUT_GITHUB_REPOSITORY",
        "OUTPUT_GITHUB_TOKEN",
    }
)
GOOGLE_DRIVE_OUTPUT_REMOTE = "writings-sync-output"
ONEDRIVE_OUTPUT_REMOTE = "onedrive"


class SetupError(RuntimeError):
    """Describe a setup problem in a way that is safe to show in the terminal."""


def _run_captured(command: list[str]) -> str:
    """Run a command quietly and return its stdout, hiding credential-bearing input."""
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as error:
        raise SetupError(f"Required command was not found: {command[0]}") from error
    except subprocess.CalledProcessError as error:
        details = error.stderr.strip() or error.stdout.strip()
        message = f"Command failed: {command[0]}"
        if details:
            message += f" ({details})"
        raise SetupError(message) from error
    return result.stdout.strip()


def _open_page(label: str, url: str, no_browser: bool) -> None:
    """Open a provider page or print its address when browser launch is disabled."""
    print(f"\n{label}: {url}")
    if not no_browser:
        webbrowser.open(url)


def _read_secret_file(label: str) -> str:
    """Read a non-empty UTF-8 credential file without displaying its contents."""
    while True:
        entered_path = input(f"Path to {label} (the contents will not be shown): ").strip()
        path_text = entered_path.strip('"').strip("'")
        if not path_text:
            print("A file path is required.")
            continue
        path = Path(path_text).expanduser()
        try:
            contents = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            print(f"Could not read that file: {error}")
            continue
        if not contents.strip():
            print("That file is empty. Choose the credential file, not a folder.")
            continue
        return contents


def _google_drive_folder_id(folder_url: str) -> str:
    """Extract a folder ID from a Google Drive folder URL or accept a raw folder ID."""
    text = folder_url.strip()
    match = re.fullmatch(
        r"https?://drive\.google\.com/(?:drive/(?:u/\d+/)?folders|folders)/"
        r"([A-Za-z0-9_-]+)/?(?:[?#].*)?",
        text,
    )
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", text):
        return text
    raise SetupError(
        "That is not a Google Drive folder URL. Open the source folder in Drive "
        "and paste its browser URL (for example, "
        "https://drive.google.com/drive/folders/1AbC...). Do not enter the "
        "folder name, such as 'onyx'."
    )


def _required_hidden_value(label: str) -> str:
    """Prompt for a required token without echoing it to the terminal."""
    while True:
        value = getpass.getpass(f"{label} (input hidden): ").strip()
        if value:
            return value
        print("A value is required.")


def _yes_no(question: str, default: bool = True) -> bool:
    """Ask a yes/no question and use the given answer when input is blank."""
    choice_text = "Y/n" if default else "y/N"
    while True:
        response = input(f"{question} [{choice_text}]: ").strip().casefold()
        if not response:
            return default
        if response in {"y", "yes"}:
            return True
        if response in {"n", "no"}:
            return False
        print("Enter y or n.")


def _select_options(question: str, options: dict[str, str]) -> set[str]:
    """Read comma-separated menu keys and return their canonical option values."""
    print(f"\n{question}:")
    for key, label in options.items():
        print(f"  [{key}] {label}")
    keys_hint = "/".join(options)
    while True:
        answer = input(f"Enter choices separated by commas ({keys_hint}): ").strip().casefold()
        selected = {part.strip() for part in answer.split(",") if part.strip()}
        if selected and selected <= options.keys():
            return {options[key] for key in selected}
        print("Choose one or more valid options separated by commas.")


def _refresh_windows_path() -> None:
    """Add current machine and user PATH values to this process on Windows."""
    if sys.platform != "win32":
        return

    import winreg

    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    known_entries = {os.path.normcase(entry) for entry in path_entries if entry}
    registry_paths = (
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    )
    for hive, subkey in registry_paths:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                registry_path, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        for entry in os.path.expandvars(registry_path).split(os.pathsep):
            entry = entry.strip().strip('"')
            normalized = os.path.normcase(entry)
            if entry and normalized not in known_entries:
                path_entries.append(entry)
                known_entries.add(normalized)
    os.environ["PATH"] = os.pathsep.join(path_entries)


def _ensure_github_cli() -> None:
    """Verify GitHub CLI access and use its browser-based login when needed."""
    if not shutil.which("gh"):
        _refresh_windows_path()
    if not shutil.which("gh"):
        raise SetupError(
            "Install GitHub CLI first (https://cli.github.com/), then run this script again."
        )
    status = subprocess.run(
        ["gh", "auth", "status", "--hostname", "github.com"],
        capture_output=True,
        text=True,
    )
    if status.returncode == 0:
        return
    print("GitHub CLI is not logged in. Starting its browser-based login.")
    try:
        subprocess.run(
            [
                "gh",
                "auth",
                "login",
                "--web",
                "--git-protocol",
                "https",
                "--hostname",
                "github.com",
            ],
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise SetupError("GitHub CLI login did not complete successfully.") from error


def _processor_repository() -> str:
    """Find the current GitHub repository selected by the local checkout."""
    repository = _run_captured(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"]
    )
    if "/" not in repository:
        raise SetupError(
            "Run this script from a clone of your processor fork, with that fork as its "
            "GitHub repository."
        )
    print(f"\nActions secrets will be changed in: {repository}")
    if not _yes_no(f"Update secrets in {repository}?", default=True):
        raise SetupError("Repository confirmation cancelled; no secrets were changed.")
    return repository


def _find_local_service_account_files() -> list[tuple[Path, str]]:
    """Return local JSON files that look like Google service-account keys."""
    found: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for directory in (Path.cwd(), Path.home() / "Downloads"):
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.glob("*.json")):
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if (
                isinstance(data, dict)
                and data.get("type") == "service_account"
                and isinstance(data.get("client_email"), str)
                and data.get("client_email")
            ):
                found.append((candidate, data["client_email"]))
    return found


def _configure_google_drive(secrets: dict[str, str], no_browser: bool) -> None:
    """Guide creation of a read-only Drive source and collect its credentials."""
    service_account_json = ""
    local_keys = _find_local_service_account_files()
    if local_keys:
        key_path, client_email = local_keys[0]
        if _yes_no(
            f"Found service-account key {key_path.name} ({client_email}). Use it?",
            default=True,
        ):
            service_account_json = key_path.read_text(encoding="utf-8")

    if not service_account_json:
        if not _yes_no(
            "Do you already have a Google service-account JSON key file?",
            default=True,
        ):
            _open_page(
                "Create or select a Google Cloud project",
                "https://console.cloud.google.com/projectcreate",
                no_browser,
            )
            input("Create/select the project, then press Enter to continue.")
            _open_page(
                "Enable the Google Drive API for that project",
                "https://console.cloud.google.com/apis/library/drive.googleapis.com",
                no_browser,
            )
            input("Enable the API, then press Enter to continue.")
            _open_page(
                "Create a service account and JSON key",
                "https://console.cloud.google.com/iam-admin/serviceaccounts",
                no_browser,
            )
            input("Create the service account, download its JSON key, then press Enter.")

        service_account_json = _read_secret_file(
            "the downloaded service-account JSON key"
        )
    try:
        service_account: Any = json.loads(service_account_json)
    except json.JSONDecodeError as error:
        raise SetupError("The selected service-account file is not valid JSON.") from error
    if (
        not isinstance(service_account, dict)
        or service_account.get("type") != "service_account"
        or not service_account.get("client_email")
    ):
        raise SetupError("The selected JSON does not look like a Google service-account key.")

    print(
        "\nShare the source folder with this service-account email as Viewer:\n"
        f"{service_account['client_email']}"
    )
    input("After sharing the folder, press Enter to continue.")
    print(
        "Open the source folder in Google Drive and copy its URL from your browser. "
        "Paste the whole URL below; the wizard will extract its ID. The folder's "
        "display name (for example, 'onyx') is not its ID."
    )
    folder_url = input("Google Drive source folder URL: ").strip()
    folder_id = _google_drive_folder_id(folder_url)
    levels = (
        input("Leading device-folder levels to ignore when matching copies [1]: ").strip()
        or "1"
    )
    if not levels.isdecimal():
        raise SetupError("Device-folder levels must be a non-negative whole number.")
    output_dir = input("Google Drive archive folder name [GoogleDrive]: ").strip()
    directory = Path(output_dir)
    managed_directories = (Path("Raw"), Path("reMarkable"), Path("Markdown"))
    if output_dir and (
        directory.is_absolute()
        or directory == Path(".")
        or ".." in directory.parts
        or any(
            directory == managed
            or directory in managed.parents
            or managed in directory.parents
            for managed in managed_directories
        )
    ):
        raise SetupError("Choose a safe relative archive folder name, such as Boox.")

    secrets["GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON"] = service_account_json
    secrets["GOOGLE_DRIVE_FOLDER_ID"] = folder_id
    secrets["GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS"] = levels
    if output_dir and output_dir != "GoogleDrive":
        secrets["GOOGLE_DRIVE_OUTPUT_DIR"] = output_dir


def _register_remarkable_device(code: str) -> str:
    """Exchange a reMarkable one-time code for a device token."""
    device_description = {
        "win32": "desktop-windows",
        "darwin": "desktop-macos",
    }.get(sys.platform, "desktop-linux")
    request = urllib.request.Request(
        "https://webapp-prod.cloud.remarkable.engineering/token/json/2/device/new",
        data=json.dumps(
            {
                "code": code,
                "deviceDesc": device_description,
                "deviceID": str(uuid.uuid4()),
            }
        ).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            device_token = response.read().decode("utf-8").strip()
    except urllib.error.HTTPError as error:
        raise SetupError(
            "reMarkable rejected the one-time code "
            f"(HTTP {error.code}); generate a fresh code and try again."
        ) from error
    except (urllib.error.URLError, TimeoutError, UnicodeError) as error:
        raise SetupError("Could not obtain a reMarkable device token.") from error
    if not device_token:
        raise SetupError("reMarkable returned an empty device token.")
    return device_token


def _configure_remarkable(
    secrets: dict[str, str], no_browser: bool, existing: set[str] | None = None
) -> None:
    """Reuse existing reMarkable credentials or collect new ones when requested."""
    existing = existing or set()
    if "RMAPI_DEVICE_TOKEN" in existing:
        print(
            "An existing reMarkable device token is saved in GitHub Actions. "
            "Reusing it avoids registering another device integration."
        )
        register_device = not _yes_no(
            "Reuse the existing reMarkable device token?", default=True
        )
    else:
        register_device = True

    if register_device:
        _open_page(
            "Get a reMarkable one-time device code",
            "https://my.remarkable.com/device/browser/connect",
            no_browser,
        )
        print("The one-time code is exchanged securely and is not saved in this checkout.")
        device_code = _required_hidden_value("reMarkable one-time device code")
        secrets["RMAPI_DEVICE_TOKEN"] = _register_remarkable_device(device_code)

def _configure_gemini(
    secrets: dict[str, str], no_browser: bool, existing: set[str] | None = None
) -> None:
    """Reuse an existing Gemini API key or collect a replacement."""
    if existing and "GEMINI_API_KEY" in existing and _yes_no(
        "Reuse the existing Gemini API key?", default=True
    ):
        return
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key and _yes_no(
        "Use GEMINI_API_KEY from your current environment?", default=True
    ):
        secrets["GEMINI_API_KEY"] = env_key
        return
    _open_page("Create a Gemini API key", "https://aistudio.google.com/apikey", no_browser)
    secrets["GEMINI_API_KEY"] = _required_hidden_value("Gemini API key")


def _rclone_configuration(
    config_path: Path | None = None, initial_config_content: str | None = None
) -> tuple[set[str], str]:
    """Read an existing rclone config or run setup, without displaying credentials."""
    if not shutil.which("rclone"):
        raise SetupError(
            "Install rclone first (https://rclone.org/install/), then rerun the wizard."
        )
    if config_path is not None and initial_config_content is not None:
        raise SetupError("Use either a supplied rclone config or a temporary starting config.")
    provided_config = config_path is not None
    if provided_config:
        config_path = config_path.expanduser()
        print("\nUsing the supplied rclone configuration file.")
        try:
            content = config_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise SetupError(
                "Could not read the supplied rclone configuration file."
            ) from error
        if not content.strip():
            raise SetupError("The supplied rclone configuration file is empty.")
        remotes = _run_captured(
            ["rclone", "--config", str(config_path), "listremotes"]
        ).splitlines()
        if not remotes:
            raise SetupError("The supplied rclone configuration has no remotes.")
        print(f"Configured rclone remotes: {', '.join(remotes)}")
    elif initial_config_content is not None:
        with tempfile.TemporaryDirectory(prefix="writings-sync-rclone-") as temporary:
            config_path = Path(temporary) / "rclone.conf"
            config_path.write_text(initial_config_content, encoding="utf-8")
            print(
                "Google Drive OAuth is ready in a temporary rclone config. Add or sign in "
                "to the OneDrive remote in the rclone menu; the original config is untouched."
            )
            input("Press Enter when you are ready to configure the additional remote.")
            try:
                subprocess.run(
                    ["rclone", "--config", str(config_path), "config"], check=True
                )
            except (FileNotFoundError, subprocess.CalledProcessError) as error:
                raise SetupError(
                    "rclone configuration did not complete successfully."
                ) from error
            remotes = _run_captured(
                ["rclone", "--config", str(config_path), "listremotes"]
            ).splitlines()
            if not remotes:
                raise SetupError("rclone has no remotes configured.")
            print(f"Configured rclone remotes: {', '.join(remotes)}")
            try:
                content = config_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                raise SetupError(
                    "Could not read the temporary rclone configuration file."
                ) from error
            if not content.strip():
                raise SetupError("The rclone configuration file is empty.")
    else:
        print(
            "\nPrepare before rclone config starts. If you already have an output remote, "
            "you can reuse it; otherwise rclone will guide you through creating one.\n\n"
            "Google Drive — choose one sign-in method:\n"
            "  OAuth (usually simplest): use browser sign-in and leave "
            "service_account_file blank. Choose the full-access drive scope so the workflow "
            "can write files.\n"
            "  Service account: use only for a Google Workspace Shared Drive or with "
            "domain-wide delegation. Service accounts have no storage quota for ordinary "
            "My Drive uploads; sharing a My Drive folder as Editor does not fix that.\n\n"
            "OneDrive: choose OneDrive as the storage type and follow its sign-in prompts.\n\n"
            "When creating a remote, choose New remote, give it a name (for example, "
            "gdrive), select the storage type, and follow the prompts. You can stop here "
            "with Ctrl+C if you need to prepare credentials or share a folder first."
        )
        input("Press Enter when you are ready to configure rclone.")
        try:
            subprocess.run(["rclone", "config"], check=True)
        except (FileNotFoundError, subprocess.CalledProcessError) as error:
            raise SetupError("rclone configuration did not complete successfully.") from error
        remotes = _run_captured(["rclone", "listremotes"]).splitlines()
        if not remotes:
            raise SetupError("rclone has no remotes configured.")
        print(f"Configured rclone remotes: {', '.join(remotes)}")
        config_output = _run_captured(["rclone", "config", "file"])
        config_path_text = config_output.splitlines()[-1].strip().strip('"')
        path_prefix = "Configuration file is stored at:"
        if config_path_text.startswith(path_prefix):
            config_path_text = config_path_text[len(path_prefix) :].strip()
        config_path = Path(config_path_text)
        try:
            content = config_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise SetupError(
                "Could not read the rclone configuration file reported by rclone."
            ) from error
        if not content.strip():
            raise SetupError("The rclone configuration file is empty.")
    return set(remotes), content


def _rclone_config_for_remotes(config_content: str, remote_names: set[str]) -> str:
    """Keep only selected remote sections before storing config in GitHub Actions."""
    section_pattern = re.compile(r"^\s*\[([^\]]+)\]\s*(?:[#;].*)?(?:\r?\n)?$")
    selected_lines: list[str] = []
    current_remote = ""
    found_remotes: set[str] = set()
    for line in config_content.splitlines(keepends=True):
        section = section_pattern.match(line)
        if section:
            current_remote = section.group(1).strip()
            if current_remote in remote_names:
                found_remotes.add(current_remote)
        if current_remote in remote_names:
            selected_lines.append(line)
    missing_remotes = remote_names - found_remotes
    if missing_remotes:
        raise SetupError(
            "Could not find selected rclone remote section(s): "
            f"{', '.join(sorted(missing_remotes))}"
        )
    selected_config = "".join(selected_lines).strip()
    if not selected_config:
        raise SetupError("The selected rclone remotes have no configuration sections.")
    return _inline_rclone_service_account_files(selected_config) + "\n"


def _inline_rclone_service_account_files(config_content: str) -> str:
    """Embed service-account credentials so remotes do not depend on local file paths."""
    config_lines: list[str] = []
    for line in config_content.splitlines(keepends=True):
        line_content = line.rstrip("\r\n")
        line_ending = line[len(line_content) :]
        option = re.match(
            r"^([ \t]*)service_account_file\s*=\s*(.*?)\s*$",
            line_content,
            re.IGNORECASE,
        )
        if not option or not option.group(2).strip():
            config_lines.append(line)
            continue

        path_text = option.group(2).strip().strip("\"'")
        credential_path = Path(os.path.expandvars(path_text)).expanduser()
        try:
            credential_content = credential_path.read_text(encoding="utf-8")
            credentials = json.loads(credential_content)
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise SetupError(
                "Could not read valid service-account credentials for a selected "
                "rclone remote. Check that its service_account_file setting points "
                "to an existing downloaded JSON key, then rerun the setup wizard."
            ) from error
        if not isinstance(credentials, dict):
            raise SetupError(
                "The service-account credentials for a selected rclone remote "
                "must contain a JSON object."
            )

        inline_credentials = json.dumps(
            credentials, separators=(",", ":"), ensure_ascii=False
        )
        config_lines.append(
            f"{option.group(1)}"
            f"service_account_credentials = {inline_credentials}{line_ending}"
        )
    return "".join(config_lines)


def _ask_rclone_destination(label: str, remotes: set[str]) -> str:
    """Prompt for a remote path and ensure it uses a configured rclone remote."""
    while True:
        destination = input(
            f"{label} destination (for example gdrive:My writings or "
            "onedrive:Documents/My writings): "
        ).strip()
        remote_name = destination.partition(":")[0] + ":"
        if destination and remote_name in remotes:
            return destination
        print(
            "Enter a path beginning with one of these configured remotes: "
            f"{', '.join(sorted(remotes))}"
        )


def _oauth_rclone_configuration(
    provider_label: str,
    remote_name: str,
    backend: str,
    create_args: tuple[str, ...] = (),
    initial_config_content: str = "",
    notice: str = "",
) -> str:
    """Create a temporary rclone remote using browser-based OAuth sign-in."""
    if not shutil.which("rclone"):
        raise SetupError(
            "rclone is not installed. Install it once from https://rclone.org/install/ "
            "and rerun this command; you will not need to configure rclone yourself."
        )

    if notice:
        print(notice)
    with tempfile.TemporaryDirectory(prefix="writings-sync-rclone-") as temporary:
        config_path = Path(temporary) / "rclone.conf"
        if initial_config_content:
            config_path.write_text(initial_config_content, encoding="utf-8")
        try:
            subprocess.run(
                [
                    "rclone",
                    "--config",
                    str(config_path),
                    "config",
                    "create",
                    remote_name,
                    backend,
                    *create_args,
                    "config_is_local",
                    "true",
                ],
                check=True,
            )
        except FileNotFoundError as error:
            raise SetupError(
                "rclone could not be started. Install it from https://rclone.org/install/ "
                "and rerun this command."
            ) from error
        except subprocess.CalledProcessError as error:
            if _yes_no(
                f"{provider_label} automatic sign-in failed. Open interactive rclone config to finish manually?",
                default=True,
            ):
                try:
                    subprocess.run(
                        ["rclone", "--config", str(config_path), "config"], check=True
                    )
                except (FileNotFoundError, subprocess.CalledProcessError) as manual_error:
                    raise SetupError(
                        f"{provider_label} sign-in did not finish. Rerun this command and complete "
                        "the sign-in and approval in your browser."
                    ) from manual_error
            else:
                raise SetupError(
                    f"{provider_label} sign-in did not finish. Rerun this command and complete the "
                    "sign-in and approval in your browser."
                ) from error

        try:
            config_content = config_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise SetupError(
                f"{provider_label} sign-in finished, but rclone did not save its sign-in details. "
                "Please rerun this command."
            ) from error
        if not config_content.strip():
            raise SetupError(
                f"{provider_label} sign-in finished, but rclone saved an empty configuration. "
                "Please rerun this command."
            )
        return config_content


def _google_drive_oauth_configuration(
    initial_config_content: str = "",
    remote_name: str = GOOGLE_DRIVE_OUTPUT_REMOTE,
) -> str:
    """Create a temporary Google Drive remote using browser-based OAuth sign-in."""
    return _oauth_rclone_configuration(
        "Google",
        remote_name,
        "drive",
        ("scope", "drive"),
        initial_config_content=initial_config_content,
        notice=(
            "A Google sign-in page will open in your browser (or rclone will show a link "
            "to open). Sign in with the account that can edit your output folder. Google "
            "will ask you to let rclone access Drive so the workflow can upload your files; "
            "review that request before approving. Enter your password only on Google's "
            "page; this wizard never asks for or sees it."
        ),
    )


def _onedrive_oauth_configuration(
    initial_config_content: str = "",
    remote_name: str = ONEDRIVE_OUTPUT_REMOTE,
) -> str:
    """Create a temporary OneDrive remote using browser-based OAuth sign-in."""
    return _oauth_rclone_configuration(
        "OneDrive",
        remote_name,
        "onedrive",
        initial_config_content=initial_config_content,
        notice=(
            "A Microsoft sign-in page will open in your browser (or rclone will show a link "
            "to open). Sign in with the OneDrive account for your output folder."
        ),
    )


def _google_drive_output_remote_name(remotes: set[str]) -> str:
    """Choose an OAuth remote name that will not replace an existing remote."""
    remote_name = GOOGLE_DRIVE_OUTPUT_REMOTE
    suffix = 2
    while f"{remote_name}:" in remotes:
        remote_name = f"{GOOGLE_DRIVE_OUTPUT_REMOTE}-{suffix}"
        suffix += 1
    return remote_name


def _strip_remote_prefix(folder: str, remote_name: str) -> str:
    """Strip an accidental '<remote_name>:' prefix from a plain folder prompt."""
    cleaned = folder.strip()
    prefix = f"{remote_name}:"
    if cleaned.casefold().startswith(prefix.casefold()):
        cleaned = cleaned[len(prefix) :]
    return cleaned.strip().strip("/")


def _ask_google_drive_output_destination(
    remote_name: str = GOOGLE_DRIVE_OUTPUT_REMOTE,
) -> str:
    """Ask for an easy-to-understand folder path within the signed-in Drive."""
    folder = _strip_remote_prefix(
        input(
            "Which Google Drive folder should receive the outputs? Enter its name or path "
            "(for example, Writings); leave blank to use My Drive's top level: "
        ),
        remote_name,
    )
    if "\\" in folder or ":" in folder or any(part in {".", ".."} for part in folder.split("/")):
        raise SetupError(
            "Enter a Google Drive folder name or path, such as Writings or Notes/Archive."
        )
    return f"{remote_name}:{folder}"


def _ask_onedrive_output_destination(
    remote_name: str = ONEDRIVE_OUTPUT_REMOTE,
) -> str:
    """Ask for an easy-to-understand folder path within OneDrive."""
    folder = (
        _strip_remote_prefix(
            input(
                "Which OneDrive folder should receive the outputs? [Documents/Writings]: "
            ),
            remote_name,
        )
        or "Documents/Writings"
    )
    if "\\" in folder or ":" in folder or any(part in {".", ".."} for part in folder.split("/")):
        raise SetupError(
            "Enter a OneDrive folder name or path, such as Documents/Writings."
        )
    return f"{remote_name}:{folder}"


def _detect_local_rclone_config() -> tuple[Path, list[str]] | None:
    """Return the user's local rclone config path and remotes if any exist."""
    if not shutil.which("rclone"):
        return None
    try:
        config_output = _run_captured(["rclone", "config", "file"])
        remotes_output = _run_captured(["rclone", "listremotes"])
    except SetupError:
        return None
    remotes = [line.strip() for line in remotes_output.splitlines() if line.strip()]
    if not remotes or not config_output:
        return None
    config_path_text = config_output.splitlines()[-1].strip().strip('"')
    path_prefix = "Configuration file is stored at:"
    if config_path_text.startswith(path_prefix):
        config_path_text = config_path_text[len(path_prefix) :].strip().strip('"')
    config_path = Path(config_path_text)
    if not config_path.is_file():
        return None
    return config_path, remotes


def _configure_outputs(
    secrets: dict[str, str],
    no_browser: bool,
    rclone_config: Path | None = None,
    existing_secrets: set[str] | None = None,
) -> None:
    """Collect the selected cloud and/or private GitHub output destination settings."""
    selected = _select_options(
        "Choose at least one output destination",
        {"g": "Google Drive", "o": "OneDrive", "h": "private GitHub repository"},
    )
    _ensure_existing_cloud_outputs_selected(existing_secrets or set(), selected)
    if "Google Drive" in selected or "OneDrive" in selected:
        local_remotes: set[str] = set()
        if rclone_config is None:
            detected = _detect_local_rclone_config()
            if detected is not None:
                detected_path, detected_remotes = detected
                if _yes_no(
                    f"Found existing local rclone remotes ({', '.join(detected_remotes)}). Reuse them?",
                    default=True,
                ):
                    rclone_config = detected_path
                    local_remotes = set(detected_remotes)

        use_google_oauth = False
        use_onedrive_oauth = False
        if "Google Drive" in selected:
            if selected == {"Google Drive"} and rclone_config is None:
                use_google_oauth = True
            else:
                use_google_oauth = _yes_no(
                    "Set up Google Drive with guided OAuth? Choose No to use the "
                    "provided or standard rclone configuration",
                    default=True,
                )
        if "OneDrive" in selected and rclone_config is None:
            if "Google Drive" not in selected:
                use_onedrive_oauth = True
            else:
                use_onedrive_oauth = _yes_no(
                    "Set up OneDrive with guided OAuth? Choose No to use an existing "
                    "or manual rclone remote",
                    default=True,
                )
        elif "OneDrive" in selected and local_remotes:
            has_onedrive = any("onedrive" in r.casefold() for r in local_remotes)
            if not has_onedrive:
                use_onedrive_oauth = _yes_no(
                    "No OneDrive remote found in local rclone config. Set up OneDrive with guided OAuth?",
                    default=True,
                )

        if use_google_oauth or use_onedrive_oauth:
            remotes: set[str] = set()
            config_content = ""
            if rclone_config is not None:
                remotes, config_content = _rclone_configuration(rclone_config)
            selected_remotes: set[str] = set()
            if use_google_oauth:
                google_remote = _google_drive_output_remote_name(remotes)
                if config_content or google_remote != GOOGLE_DRIVE_OUTPUT_REMOTE:
                    config_content = _google_drive_oauth_configuration(
                        config_content, google_remote
                    )
                else:
                    config_content = _google_drive_oauth_configuration()
                remotes.add(f"{google_remote}:")
                google_destination = (
                    _ask_google_drive_output_destination()
                    if google_remote == GOOGLE_DRIVE_OUTPUT_REMOTE
                    else _ask_google_drive_output_destination(google_remote)
                )
                secrets["OUTPUT_GOOGLE_DRIVE_REMOTE"] = google_destination
                selected_remotes.add(google_remote)
            if use_onedrive_oauth:
                config_content = _onedrive_oauth_configuration(
                    initial_config_content=config_content
                )
                remotes.add(f"{ONEDRIVE_OUTPUT_REMOTE}:")
                secrets["OUTPUT_ONEDRIVE_REMOTE"] = _ask_onedrive_output_destination()
                selected_remotes.add(ONEDRIVE_OUTPUT_REMOTE)
            if "Google Drive" in selected and not use_google_oauth:
                if rclone_config is None and not config_content:
                    remotes, config_content = _rclone_configuration()
                google_drive_remote = _ask_rclone_destination(
                    "Google Drive output", remotes
                )
                secrets["OUTPUT_GOOGLE_DRIVE_REMOTE"] = google_drive_remote
                selected_remotes.add(google_drive_remote.partition(":")[0])
            if "OneDrive" in selected and not use_onedrive_oauth:
                if rclone_config is None:
                    remotes, config_content = _rclone_configuration(
                        initial_config_content=config_content
                    )
                onedrive_remote = _ask_rclone_destination("OneDrive output", remotes)
                secrets["OUTPUT_ONEDRIVE_REMOTE"] = onedrive_remote
                selected_remotes.add(onedrive_remote.partition(":")[0])
        else:
            remotes, config_content = _rclone_configuration(rclone_config)
            selected_remotes = set()
            if "Google Drive" in selected:
                google_drive_remote = _ask_rclone_destination(
                    "Google Drive output", remotes
                )
                secrets["OUTPUT_GOOGLE_DRIVE_REMOTE"] = google_drive_remote
                selected_remotes.add(google_drive_remote.partition(":")[0])
            if "OneDrive" in selected:
                onedrive_remote = _ask_rclone_destination("OneDrive output", remotes)
                secrets["OUTPUT_ONEDRIVE_REMOTE"] = onedrive_remote
                selected_remotes.add(onedrive_remote.partition(":")[0])
        secrets["RCLONE_CONFIG_CONTENT"] = _rclone_config_for_remotes(
            config_content, selected_remotes
        )

    if "private GitHub repository" in selected:
        output_repository = input("Private output repository (owner/repository): ").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", output_repository):
            raise SetupError("Enter the output repository as owner/repository.")
        repo_check = subprocess.run(
            ["gh", "repo", "view", output_repository],
            capture_output=True,
            text=True,
        )
        if repo_check.returncode == 0:
            print(f"Found existing repository {output_repository}; reusing it.")
        elif _yes_no(
            f"{output_repository} does not exist yet. Create it as a private repo now?",
            default=True,
        ):
            _run_captured(
                ["gh", "repo", "create", output_repository, "--private", "--add-readme"]
            )
            print(f"Created private repository {output_repository} with an initial README.")
        else:
            print(
                "Create the private output repository with an initial commit, such as a README, "
                "so the sync can clone it."
            )
            _open_page("Create the private output repository", "https://github.com/new", no_browser)
        _open_page(
            "Create a fine-grained token for that repository",
            "https://github.com/settings/personal-access-tokens/new"
            "?name=writings-sync-output"
            "&description=Read%2Fwrite+access+to+writings-sync+output+repo",
            no_browser,
        )
        print("Limit the token to that one repository and grant Contents: read and write.")
        secrets["OUTPUT_GITHUB_REPOSITORY"] = output_repository
        secrets["OUTPUT_GITHUB_TOKEN"] = _required_hidden_value("Fine-grained GitHub token")


def update_google_drive_output_secrets(
    rclone_config: Path | None = None,
) -> bool:
    """Update only the Google Drive output remote and its rclone configuration."""
    _ensure_github_cli()
    repository = _processor_repository()
    existing = _existing_github_secrets(repository)
    print(
        "Only OUTPUT_GOOGLE_DRIVE_REMOTE and RCLONE_CONFIG_CONTENT will be changed; "
        "source credentials and all other Actions secrets will be left untouched."
    )
    _ensure_existing_cloud_outputs_selected(existing, {"Google Drive"})
    if rclone_config is None:
        config_content = _google_drive_oauth_configuration()
        destination = _ask_google_drive_output_destination()
        remote_name = GOOGLE_DRIVE_OUTPUT_REMOTE
    else:
        remotes, config_content = _rclone_configuration(rclone_config)
        destination = _ask_rclone_destination("Google Drive output", remotes)
        remote_name = destination.partition(":")[0]
    secrets = {
        "OUTPUT_GOOGLE_DRIVE_REMOTE": destination,
        "RCLONE_CONFIG_CONTENT": _rclone_config_for_remotes(
            config_content, {remote_name}
        ),
    }
    return apply_secrets(repository, secrets, existing)


def _ensure_existing_cloud_outputs_selected(
    existing_secrets: set[str], selected: set[str]
) -> None:
    """Prevent replacing the shared rclone config while omitting an existing cloud output."""
    output_secrets = {
        "Google Drive": "OUTPUT_GOOGLE_DRIVE_REMOTE",
        "OneDrive": "OUTPUT_ONEDRIVE_REMOTE",
    }
    omitted = sorted(
        provider
        for provider, secret in output_secrets.items()
        if secret in existing_secrets and provider not in selected
    )
    if omitted and selected.intersection(output_secrets):
        raise SetupError(
            "The existing "
            + " and ".join(omitted)
            + " output shares RCLONE_CONFIG_CONTENT with the destination(s) being "
            "updated. The new config would remove that remote and break its uploads. "
            "Use the full setup, select every configured cloud destination, and provide "
            "a config containing all of their remotes; no secrets have been changed."
        )


def _existing_github_secrets(repository: str) -> set[str]:
    """Return only secret names for the target repository; values are never fetched."""
    output = _run_captured(
        ["gh", "secret", "list", "--repo", repository, "--json", "name", "--jq", ".[].name"]
    )
    return {name.strip() for name in output.splitlines() if name.strip()}


def apply_secrets(repository: str, secrets: dict[str, str], existing: set[str]) -> bool:
    """Preview and update supplied secrets without changing omitted values."""
    unknown = set(secrets) - MANAGED_SECRETS
    if unknown:
        raise SetupError(
            f"Refusing to manage unexpected secret names: {', '.join(sorted(unknown))}"
        )
    updated = sorted(secrets)
    print(f"\nSecrets to set in {repository}: {', '.join(updated) if updated else '(none)'}")
    preserved = sorted((existing & MANAGED_SECRETS) - set(secrets))
    print(
        "Existing managed secrets left unchanged: "
        f"{', '.join(preserved) if preserved else '(none)'}"
    )
    print("Secret values will not be printed or passed as command-line arguments.")
    confirm = input(
        f"Apply these secrets to {repository}? [y/N] (or type APPLY): "
    ).strip().casefold()
    if confirm not in {"y", "yes", "apply"}:
        print("Cancelled; no secrets were changed.")
        return False

    for name, value in secrets.items():
        subprocess.run(
            ["gh", "secret", "set", name, "--repo", repository],
            input=value,
            text=True,
            check=True,
        )
        print(f"Set {name}.")
    return True


def run_setup(
    no_browser: bool = False, rclone_config: Path | None = None
) -> bool:
    """Collect the chosen configuration and apply it to the current processor fork."""
    print(
        "writings-sync setup. This wizard opens provider pages, but you create and authorize "
        "credentials yourself. It does not save credentials in this checkout."
    )
    _ensure_github_cli()
    repository = _processor_repository()
    existing = _existing_github_secrets(repository)
    print("\n[1/4] Note Sources")
    sources = _select_options(
        "Choose at least one tablet/note source",
        {
            "g": "Google Drive PDFs (Onyx Boox / PDF exports)",
            "r": "reMarkable cloud (reMarkable 2 / Paper Pro / Move)",
        },
    )
    secrets: dict[str, str] = {}
    if "Google Drive PDFs (Onyx Boox / PDF exports)" in sources:
        _configure_google_drive(secrets, no_browser)
    if "reMarkable cloud (reMarkable 2 / Paper Pro / Move)" in sources:
        _configure_remarkable(secrets, no_browser, existing)
    print("\n[2/4] Gemini API")
    _configure_gemini(secrets, no_browser, existing)
    print("\n[3/4] Output Destinations")
    _configure_outputs(secrets, no_browser, rclone_config, existing)
    print("\n[4/4] Review & Save")
    return apply_secrets(repository, secrets, existing)


def update_google_drive_folder_secret() -> None:
    """Update only the Google Drive source folder ID Actions secret."""
    _ensure_github_cli()
    repository = _processor_repository()
    print(
        "Only GOOGLE_DRIVE_FOLDER_ID will be changed; all other Actions secrets "
        "will be left untouched."
    )
    folder_url = input("Google Drive source folder URL: ").strip()
    folder_id = _google_drive_folder_id(folder_url)
    subprocess.run(
        ["gh", "secret", "set", "GOOGLE_DRIVE_FOLDER_ID", "--repo", repository],
        input=folder_id,
        text=True,
        check=True,
    )
    print("Updated GOOGLE_DRIVE_FOLDER_ID.")


def main(argv: list[str] | None = None) -> int:
    """Parse command-line options and report setup failures without exposing values."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print provider URLs instead of opening them automatically.",
    )
    parser.add_argument(
        "--rclone-config",
        type=Path,
        metavar="PATH",
        help=(
            "Use an existing rclone config file instead of creating cloud output "
            "connections."
        ),
    )
    update_modes = parser.add_mutually_exclusive_group()
    update_modes.add_argument(
        "--update-google-drive-folder",
        action="store_true",
        help="Update only GOOGLE_DRIVE_FOLDER_ID from a Google Drive folder URL.",
    )
    update_modes.add_argument(
        "--update-google-drive-output",
        action="store_true",
        help="Update Google Drive output using browser sign-in and folder selection.",
    )
    arguments = parser.parse_args(argv)
    try:
        if arguments.update_google_drive_folder:
            update_google_drive_folder_secret()
        elif arguments.update_google_drive_output:
            update_google_drive_output_secrets(arguments.rclone_config)
        else:
            run_setup(
                no_browser=arguments.no_browser,
                rclone_config=arguments.rclone_config,
            )
    except (SetupError, OSError, subprocess.CalledProcessError) as error:
        print(f"Setup stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())