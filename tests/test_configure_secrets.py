"""Tests for the interactive Actions-secret setup helper."""

import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from scripts.configure_secrets import (
    MANAGED_SECRETS,
    SetupError,
    _ask_google_drive_output_destination,
    _ask_rclone_destination,
    _configure_gemini,
    _configure_google_drive,
    _configure_outputs,
    _configure_remarkable,
    _ensure_github_cli,
    _existing_github_secrets,
    _google_drive_oauth_configuration,
    _register_remarkable_device,
    _rclone_configuration,
    _rclone_config_for_remotes,
    apply_secrets,
    main,
    update_google_drive_folder_secret,
    update_google_drive_output_secrets,
)


class ConfigureSecretsTests(unittest.TestCase):
    """Ensure the wizard safely reuses credentials and scopes secret updates."""

    def setUp(self):
        patcher = patch(
            "scripts.configure_secrets._detect_local_rclone_config",
            return_value=None,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("builtins.input", side_effect=["", "", "", "", "onyx", "1", ""])
    @patch("scripts.configure_secrets._read_secret_file")
    @patch("scripts.configure_secrets._open_page")
    def test_google_drive_setup_rejects_folder_name_instead_of_url(
        self, _open_page, read_secret_file, _input
    ):
        """Explain that a folder's display name is not its URL or ID."""
        read_secret_file.return_value = json.dumps(
            {"type": "service_account", "client_email": "reader@example.com"}
        )

        with self.assertRaisesRegex(SetupError, "Do not enter the folder name"):
            _configure_google_drive({}, no_browser=True)

    @patch("scripts.configure_secrets._find_local_service_account_files", return_value=[])
    @patch(
        "builtins.input",
        side_effect=[
            "",
            "",
            "https://drive.google.com/drive/u/0/folders/abc_123?usp=sharing",
            "1",
            "",
        ],
    )
    @patch("scripts.configure_secrets._read_secret_file")
    @patch("scripts.configure_secrets._open_page")
    def test_google_drive_setup_extracts_folder_id_from_url(
        self, _open_page, read_secret_file, _input, _find_keys
    ):
        """Accept the copied folder link and store only its ID for the workflow."""
        read_secret_file.return_value = json.dumps(
            {"type": "service_account", "client_email": "reader@example.com"}
        )
        secrets = {}

        _configure_google_drive(secrets, no_browser=True)

        self.assertEqual(secrets["GOOGLE_DRIVE_FOLDER_ID"], "abc_123")

    @patch("scripts.configure_secrets._find_local_service_account_files")
    @patch(
        "builtins.input",
        side_effect=[
            "",
            "",
            "1AbCdEfGhIjKlMnOpQrStUvWxYz",
            "",
            "",
        ],
    )
    def test_google_drive_setup_uses_detected_key_and_raw_folder_id(
        self, _input, find_keys
    ):
        """Auto-detect local service-account JSON and accept a raw Drive folder ID."""
        with tempfile.TemporaryDirectory() as temporary:
            key_path = Path(temporary) / "drive-key.json"
            key_path.write_text(
                json.dumps(
                    {"type": "service_account", "client_email": "reader@example.com"}
                ),
                encoding="utf-8",
            )
            find_keys.return_value = [(key_path, "reader@example.com")]
            secrets = {}

            _configure_google_drive(secrets, no_browser=True)

        self.assertEqual(
            secrets["GOOGLE_DRIVE_FOLDER_ID"], "1AbCdEfGhIjKlMnOpQrStUvWxYz"
        )
        self.assertEqual(secrets["GOOGLE_DRIVE_DEVICE_FOLDER_LEVELS"], "1")

    @patch("scripts.configure_secrets.urllib.request.urlopen")
    @patch(
        "scripts.configure_secrets.uuid.uuid4",
        return_value=uuid.UUID("12345678-1234-5678-1234-567812345678"),
    )
    def test_remarkable_code_is_exchanged_for_a_device_token(self, _uuid, urlopen):
        """Register a device directly without requiring a local rmapi installation."""
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = b"device-token"

        token = _register_remarkable_device("one-time-code")

        self.assertEqual(token, "device-token")
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://webapp-prod.cloud.remarkable.engineering/token/json/2/device/new",
        )
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {
                "code": "one-time-code",
                "deviceDesc": {
                    "win32": "desktop-windows",
                    "darwin": "desktop-macos",
                }.get(sys.platform, "desktop-linux"),
                "deviceID": "12345678-1234-5678-1234-567812345678",
            },
        )

    @patch("scripts.configure_secrets._open_page")
    @patch(
        "scripts.configure_secrets._register_remarkable_device",
        return_value="device-token",
    )
    @patch(
        "scripts.configure_secrets._required_hidden_value",
        return_value="one-time-code",
    )
    @patch("scripts.configure_secrets._yes_no", return_value=False)
    def test_remarkable_setup_does_not_require_local_rmapi(
        self, _yes_no, hidden_value, register, _open_page
    ):
        """Use the one-time code flow instead of running a local rmapi binary."""
        secrets = {}

        _configure_remarkable(secrets, no_browser=True)

        self.assertEqual(secrets, {"RMAPI_DEVICE_TOKEN": "device-token"})
        hidden_value.assert_called_once_with("reMarkable one-time device code")
        register.assert_called_once_with("one-time-code")
        _open_page.assert_called_once_with(
            "Get a reMarkable one-time device code",
            "https://my.remarkable.com/device/browser/connect",
            True,
        )

    @patch("builtins.print")
    @patch("scripts.configure_secrets._open_page")
    @patch("scripts.configure_secrets._register_remarkable_device")
    @patch("scripts.configure_secrets._yes_no", side_effect=[True, False])
    def test_remarkable_setup_reuses_existing_device_token(
        self, yes_no, register, open_page, _print
    ):
        """Keep the registered device token instead of adding another integration."""
        secrets = {}

        _configure_remarkable(
            secrets,
            no_browser=True,
            existing={"RMAPI_DEVICE_TOKEN", "REMARKABLE_TOKEN_JSON"},
        )

        self.assertEqual(secrets, {})
        register.assert_not_called()
        open_page.assert_not_called()
        yes_no.assert_called_once_with(
            "Reuse the existing reMarkable device token?", default=True
        )
        self.assertNotIn("REMARKABLE_TOKEN_JSON", MANAGED_SECRETS)

    @patch("scripts.configure_secrets._open_page")
    @patch("scripts.configure_secrets._required_hidden_value")
    @patch("scripts.configure_secrets._yes_no", side_effect=[True, False])
    def test_gemini_setup_reuses_existing_api_key(self, yes_no, hidden_value, open_page):
        """Avoid requesting or replacing a key when an existing one is retained."""
        secrets = {}

        _configure_gemini(secrets, no_browser=True, existing={"GEMINI_API_KEY"})

        self.assertEqual(secrets, {})
        yes_no.assert_called_once_with("Reuse the existing Gemini API key?", default=True)
        hidden_value.assert_not_called()
        open_page.assert_not_called()

    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets._refresh_windows_path")
    @patch(
        "scripts.configure_secrets.shutil.which",
        side_effect=[None, r"C:\Program Files\GitHub CLI\gh.exe"],
    )
    def test_rechecks_github_cli_after_refreshing_path(self, which, refresh, run):
        """Find GitHub CLI after refreshing a stale Windows process PATH."""
        run.return_value = subprocess.CompletedProcess(args=[], returncode=0)

        _ensure_github_cli()

        refresh.assert_called_once_with()
        self.assertEqual(which.call_count, 2)
        run.assert_called_once_with(
            ["gh", "auth", "status", "--hostname", "github.com"],
            capture_output=True,
            text=True,
        )

    @patch("scripts.configure_secrets.subprocess.run")
    @patch("builtins.input", return_value="APPLY")
    def test_secret_values_are_updated_without_removing_existing_values(
        self, _input, run
    ):
        """Keep the token out of argv and preserve secrets omitted from this setup."""
        run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        token = "private-value-not-for-argv"
        existing = {"GEMINI_API_KEY", "OUTPUT_GITHUB_TOKEN", "UNRELATED_SECRET"}

        changed = apply_secrets("owner/processor", {"OUTPUT_GITHUB_TOKEN": token}, existing)

        self.assertTrue(changed)
        set_call = run.call_args_list[0]
        self.assertEqual(
            set_call.args[0],
            ["gh", "secret", "set", "OUTPUT_GITHUB_TOKEN", "--repo", "owner/processor"],
        )
        self.assertEqual(set_call.kwargs["input"], token)
        self.assertNotIn(token, " ".join(set_call.args[0]))
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("UNRELATED_SECRET", str(run.call_args_list))

    @patch("builtins.input", return_value="no")
    @patch("scripts.configure_secrets.subprocess.run")
    def test_cancel_does_not_change_secrets(self, run, _input):
        """Leave GitHub unchanged unless the user confirms the complete change plan."""
        changed = apply_secrets("owner/processor", {"GEMINI_API_KEY": "secret"}, set())

        self.assertFalse(changed)
        run.assert_not_called()

    def test_refuses_unmanaged_secret_names(self):
        """Prevent accidental writes outside the explicitly managed secret set."""
        self.assertIn("GEMINI_API_KEY", MANAGED_SECRETS)
        with self.assertRaises(SetupError):
            apply_secrets("owner/processor", {"OTHER_SECRET": "secret"}, set())

    def test_rclone_config_contains_only_selected_remote_sections(self):
        """Keep credentials for unrelated local rclone remotes out of the Actions secret."""
        config = (
            "[personal]\n"
            "type = drive\n"
            "token = personal-token\n\n"
            "[archive]\n"
            "type = onedrive\n"
            "token = archive-token\n"
        )

        selected = _rclone_config_for_remotes(config, {"archive"})

        self.assertIn("[archive]", selected)
        self.assertIn("archive-token", selected)
        self.assertNotIn("[personal]", selected)
        self.assertNotIn("personal-token", selected)

    def test_rclone_config_embeds_selected_service_account_file(self):
        """Make service-account remotes portable to the GitHub Actions runner."""
        credentials = {
            "type": "service_account",
            "private_key": "first line\nsecond line",
        }
        with tempfile.TemporaryDirectory() as temporary:
            credential_path = Path(temporary) / "service-account.json"
            credential_path.write_text(json.dumps(credentials), encoding="utf-8")
            config = (
                "[archive]\n"
                "type = drive\n"
                f"service_account_file = {credential_path}\n\n"
                "[personal]\n"
                "type = drive\n"
                f"service_account_file = {credential_path}.missing\n"
            )

            selected = _rclone_config_for_remotes(config, {"archive"})

        self.assertNotIn("service_account_file", selected)
        self.assertIn(
            "service_account_credentials = "
            + json.dumps(credentials, separators=(",", ":")),
            selected,
        )
        self.assertNotIn("[personal]", selected)

    @patch("builtins.print")
    @patch("builtins.input")
    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets._run_captured")
    def test_rclone_setup_explains_service_account_steps(
        self, run_captured, run, _which, continue_setup, printed
    ):
        """Prepare users for rclone's prompts before launching its configuration."""

        def continue_when_ready(prompt):
            self.assertIn("ready to configure rclone", prompt)
            self.assertFalse(run.called)
            return ""

        continue_setup.side_effect = continue_when_ready
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "rclone.conf"
            config_path.write_text("[archive]\ntype = drive\n", encoding="utf-8")
            run_captured.side_effect = ["archive:\n", str(config_path)]

            _rclone_configuration()

        guidance = " ".join(str(call.args[0]) for call in printed.call_args_list)
        self.assertIn("OAuth (usually simplest)", guidance)
        self.assertIn("leave service_account_file blank", guidance)
        self.assertIn("full-access drive scope", guidance)
        self.assertIn("Google Workspace Shared Drive", guidance)
        self.assertIn("no storage quota", guidance)
        self.assertIn("sharing a My Drive folder as Editor does not fix that", guidance)
        self.assertIn("OneDrive", guidance)
        continue_setup.assert_called_once()
        run.assert_called_once_with(["rclone", "config"], check=True)

    @patch("builtins.print")
    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    def test_google_drive_oauth_setup_creates_temporary_ready_to_use_remote(
        self, _which, run, printed
    ):
        """Prepare OAuth settings without asking users to navigate rclone menus."""
        config_content = (
            "[writings-sync-output]\ntype = drive\nscope = drive\n"
            'token = {"access_token":"access","refresh_token":"refresh"}\n'
        )
        config_paths = []

        def create_remote(command, check):
            self.assertTrue(check)
            config_path = Path(command[command.index("--config") + 1])
            config_paths.append(config_path)
            config_path.write_text(config_content, encoding="utf-8")

        run.side_effect = create_remote

        result = _google_drive_oauth_configuration()

        self.assertEqual(result, config_content)
        self.assertEqual(
            run.call_args.args[0][4:],
            [
                "create",
                "writings-sync-output",
                "drive",
                "scope",
                "drive",
                "config_is_local",
                "true",
            ],
        )
        self.assertFalse(config_paths[0].exists())
        guidance = " ".join(str(call.args[0]) for call in printed.call_args_list)
        self.assertIn("Google sign-in page", guidance)
        self.assertIn("password only on Google's page", guidance)
        self.assertIn("never asks for or sees it", guidance)

    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    def test_google_drive_oauth_adds_remote_to_temporary_copy_of_existing_config(
        self, _which, run
    ):
        """Keep an existing config untouched while adding a uniquely named OAuth remote."""
        initial_config = "[onedrive]\ntype = onedrive\ntoken = keep-this\n"
        generated_config = (
            initial_config
            + "\n[writings-sync-output-2]\ntype = drive\ntoken = oauth-token\n"
        )
        config_paths = []

        def create_remote(command, check):
            self.assertTrue(check)
            config_path = Path(command[command.index("--config") + 1])
            config_paths.append(config_path)
            self.assertEqual(config_path.read_text(encoding="utf-8"), initial_config)
            config_path.write_text(generated_config, encoding="utf-8")

        run.side_effect = create_remote

        result = _google_drive_oauth_configuration(
            initial_config, "writings-sync-output-2"
        )

        self.assertEqual(result, generated_config)
        self.assertTrue(config_paths[0].parent.name.startswith("writings-sync-rclone-"))
        self.assertFalse(config_paths[0].exists())
        self.assertEqual(run.call_args.args[0][5], "writings-sync-output-2")

    @patch("builtins.input", return_value="Writings/Notes")
    def test_google_drive_output_destination_uses_a_plain_folder_path(self, _input):
        """Ask for a simple folder path rather than an rclone remote address."""
        self.assertEqual(
            _ask_google_drive_output_destination(),
            "writings-sync-output:Writings/Notes",
        )

    @patch("builtins.input", return_value="")
    def test_google_drive_output_destination_can_use_drive_root(self, _input):
        """Allow the user to select the signed-in account's Drive root."""
        self.assertEqual(
            _ask_google_drive_output_destination(), "writings-sync-output:"
        )

    @patch("scripts.configure_secrets._rclone_configuration")
    @patch(
        "scripts.configure_secrets._rclone_config_for_remotes",
        return_value="[writings-sync-output]\ntype = drive\n",
    )
    @patch(
        "scripts.configure_secrets._ask_google_drive_output_destination",
        return_value="writings-sync-output:Writings",
    )
    @patch(
        "scripts.configure_secrets._google_drive_oauth_configuration",
        return_value="[writings-sync-output]\ntype = drive\n",
    )
    @patch(
        "scripts.configure_secrets._select_options",
        return_value={"Google Drive"},
    )
    def test_google_drive_only_setup_uses_guided_sign_in(
        self, _select, oauth_configuration, ask_destination, config_for_remotes,
        rclone_configuration,
    ):
        """Keep first-time Google Drive output setup out of rclone's general menu."""
        secrets = {}

        _configure_outputs(secrets, no_browser=False)

        self.assertEqual(
            secrets,
            {
                "OUTPUT_GOOGLE_DRIVE_REMOTE": "writings-sync-output:Writings",
                "RCLONE_CONFIG_CONTENT": "[writings-sync-output]\ntype = drive\n",
            },
        )
        oauth_configuration.assert_called_once_with()
        ask_destination.assert_called_once_with()
        config_for_remotes.assert_called_once_with(
            "[writings-sync-output]\ntype = drive\n", {"writings-sync-output"}
        )
        rclone_configuration.assert_not_called()

    @patch("scripts.configure_secrets._rclone_configuration")
    @patch(
        "scripts.configure_secrets._rclone_config_for_remotes",
        side_effect=lambda content, remotes: content,
    )
    @patch(
        "scripts.configure_secrets._ask_onedrive_output_destination",
        return_value="onedrive:Documents/Writings",
    )
    @patch(
        "scripts.configure_secrets._onedrive_oauth_configuration",
        return_value="[onedrive]\ntype = onedrive\n",
    )
    @patch(
        "scripts.configure_secrets._select_options",
        return_value={"OneDrive"},
    )
    def test_onedrive_only_setup_uses_guided_sign_in(
        self,
        _select,
        oauth_configuration,
        ask_destination,
        config_for_remotes,
        rclone_configuration,
    ):
        """Keep OneDrive output setup out of rclone's interactive text menu."""
        secrets = {}

        _configure_outputs(secrets, no_browser=False)

        self.assertEqual(
            secrets,
            {
                "OUTPUT_ONEDRIVE_REMOTE": "onedrive:Documents/Writings",
                "RCLONE_CONFIG_CONTENT": "[onedrive]\ntype = onedrive\n",
            },
        )
        oauth_configuration.assert_called_once_with(initial_config_content="")
        ask_destination.assert_called_once_with()
        config_for_remotes.assert_called_once_with(
            "[onedrive]\ntype = onedrive\n", {"onedrive"}
        )
        rclone_configuration.assert_not_called()

    @patch("scripts.configure_secrets._rclone_config_for_remotes")
    @patch(
        "scripts.configure_secrets._ask_rclone_destination",
        return_value="onedrive:Documents/Writings",
    )
    @patch(
        "scripts.configure_secrets._ask_google_drive_output_destination",
        return_value="writings-sync-output:Writings",
    )
    @patch("scripts.configure_secrets._rclone_configuration")
    @patch(
        "scripts.configure_secrets._google_drive_oauth_configuration",
        return_value="[writings-sync-output]\ntype = drive\ntoken = oauth-token\n",
    )
    @patch("scripts.configure_secrets._yes_no", side_effect=[True, False])
    @patch(
        "scripts.configure_secrets._select_options",
        return_value={"Google Drive", "OneDrive"},
    )
    def test_mixed_output_setup_offers_oauth_and_keeps_onedrive_remote(
        self,
        _select,
        _yes_no,
        oauth_configuration,
        rclone_configuration,
        ask_google_destination,
        ask_onedrive_destination,
        config_for_remotes,
    ):
        """Allow guided Google OAuth without dropping a selected OneDrive remote."""
        config_content = (
            "[writings-sync-output]\ntype = drive\ntoken = oauth-token\n"
            "\n[onedrive]\ntype = onedrive\ntoken = onedrive-token\n"
        )
        rclone_configuration.return_value = (
            {"writings-sync-output:", "onedrive:"},
            config_content,
        )
        config_for_remotes.return_value = config_content
        secrets = {}

        _configure_outputs(secrets, no_browser=False)

        oauth_configuration.assert_called_once_with()
        rclone_configuration.assert_called_once_with(
            initial_config_content=(
                "[writings-sync-output]\ntype = drive\ntoken = oauth-token\n"
            )
        )
        ask_google_destination.assert_called_once_with()
        ask_onedrive_destination.assert_called_once_with(
            "OneDrive output", {"writings-sync-output:", "onedrive:"}
        )
        config_for_remotes.assert_called_once_with(
            config_content, {"writings-sync-output", "onedrive"}
        )
        self.assertEqual(
            secrets,
            {
                "OUTPUT_GOOGLE_DRIVE_REMOTE": "writings-sync-output:Writings",
                "OUTPUT_ONEDRIVE_REMOTE": "onedrive:Documents/Writings",
                "RCLONE_CONFIG_CONTENT": config_content,
            },
        )

    @patch("scripts.configure_secrets._google_drive_oauth_configuration")
    @patch(
        "scripts.configure_secrets._select_options",
        return_value={"Google Drive"},
    )
    def test_setup_refuses_to_drop_existing_unselected_cloud_remote(
        self, _select, oauth_configuration
    ):
        """Keep a single-provider setup from replacing another output's shared config."""
        with self.assertRaisesRegex(SetupError, "OneDrive.*RCLONE_CONFIG_CONTENT"):
            _configure_outputs(
                {},
                no_browser=False,
                existing_secrets={"OUTPUT_ONEDRIVE_REMOTE"},
            )

        oauth_configuration.assert_not_called()

    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    @patch("scripts.configure_secrets._run_captured", return_value="archive:\n")
    @patch("scripts.configure_secrets.subprocess.run")
    @patch("builtins.input")
    def test_rclone_uses_supplied_config_without_interactive_setup(
        self, user_input, run, run_captured, _which
    ):
        """Use a supplied config for remote discovery without launching the config menu."""
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "rclone.conf"
            config_content = "[archive]\ntype = drive\ntoken = archive-token\n"
            config_path.write_text(config_content, encoding="utf-8")

            remotes, content = _rclone_configuration(config_path)

        self.assertEqual(remotes, {"archive:"})
        self.assertEqual(content, config_content)
        run_captured.assert_called_once_with(
            ["rclone", "--config", str(config_path), "listremotes"]
        )
        run.assert_not_called()
        user_input.assert_not_called()

    @patch("builtins.input", return_value="")
    @patch("scripts.configure_secrets._run_captured")
    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    def test_rclone_additional_remote_uses_temporary_oauth_seed_config(
        self, _which, run, run_captured, user_input
    ):
        """Add an additional remote without modifying the supplied OAuth config text."""
        initial_config = "[writings-sync-output]\ntype = drive\ntoken = oauth-token\n"
        combined_config = initial_config + "\n[onedrive]\ntype = onedrive\n"

        def add_remote(command, check):
            self.assertTrue(check)
            config_path = Path(command[command.index("--config") + 1])
            self.assertEqual(config_path.read_text(encoding="utf-8"), initial_config)
            config_path.write_text(combined_config, encoding="utf-8")

        run.side_effect = add_remote
        run_captured.return_value = "writings-sync-output:\nonedrive:\n"

        remotes, content = _rclone_configuration(initial_config_content=initial_config)

        self.assertEqual(remotes, {"writings-sync-output:", "onedrive:"})
        self.assertEqual(content, combined_config)
        self.assertEqual(run.call_args.args[0][3], "config")
        self.assertEqual(run_captured.call_args.args[0][-1], "listremotes")
        user_input.assert_called_once()

    @patch("scripts.configure_secrets.run_setup")
    def test_main_passes_rclone_config_path(self, run_setup):
        """Expose the existing rclone config path through the setup command line."""
        result = main(["--rclone-config", "rclone.conf", "--no-browser"])

        self.assertEqual(result, 0)
        run_setup.assert_called_once_with(
            no_browser=True, rclone_config=Path("rclone.conf")
        )

    @patch("scripts.configure_secrets.apply_secrets", return_value=True)
    @patch("scripts.configure_secrets._rclone_config_for_remotes")
    @patch(
        "scripts.configure_secrets._ask_google_drive_output_destination",
        return_value="writings-sync-output:My writings",
    )
    @patch(
        "scripts.configure_secrets._google_drive_oauth_configuration",
        return_value=(
            "[writings-sync-output]\ntype = drive\nscope = drive\n"
            "token = oauth-token\n"
        ),
    )
    @patch("scripts.configure_secrets._rclone_configuration")
    @patch(
        "scripts.configure_secrets._existing_github_secrets",
        return_value={"GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON", "GEMINI_API_KEY"},
    )
    @patch("scripts.configure_secrets._processor_repository", return_value="owner/fork")
    @patch("scripts.configure_secrets._ensure_github_cli")
    def test_google_drive_output_update_changes_only_output_remote_and_config(
        self,
        _ensure_github_cli,
        _processor_repository,
        _existing_secrets,
        _rclone_configuration,
        oauth_configuration,
        ask_destination,
        config_for_remotes,
        apply,
    ):
        """Repair the output authentication without regenerating source credentials."""
        config_for_remotes.return_value = (
            "[writings-sync-output]\ntype = drive\nscope = drive\n"
            "token = oauth-token\n"
        )

        changed = update_google_drive_output_secrets()

        self.assertTrue(changed)
        self.assertEqual(
            apply.call_args.args,
            (
                "owner/fork",
                {
                    "OUTPUT_GOOGLE_DRIVE_REMOTE": "writings-sync-output:My writings",
                    "RCLONE_CONFIG_CONTENT": (
                        "[writings-sync-output]\ntype = drive\nscope = drive\n"
                        "token = oauth-token\n"
                    ),
                },
                {"GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON", "GEMINI_API_KEY"},
            ),
        )
        oauth_configuration.assert_called_once_with()
        ask_destination.assert_called_once_with()
        _rclone_configuration.assert_not_called()
        config_for_remotes.assert_called_once_with(
            "[writings-sync-output]\ntype = drive\nscope = drive\n"
            "token = oauth-token\n",
            {"writings-sync-output"},
        )

    @patch("scripts.configure_secrets._google_drive_oauth_configuration")
    @patch(
        "scripts.configure_secrets._existing_github_secrets",
        return_value={"OUTPUT_ONEDRIVE_REMOTE"},
    )
    @patch("scripts.configure_secrets._processor_repository", return_value="owner/fork")
    @patch("scripts.configure_secrets._ensure_github_cli")
    def test_google_drive_repair_refuses_to_remove_existing_onedrive_config(
        self, _ensure_github_cli, _processor_repository, _existing_secrets, oauth
    ):
        """Do not overwrite a shared config when the other cloud output remains active."""
        with self.assertRaisesRegex(SetupError, "OneDrive.*RCLONE_CONFIG_CONTENT"):
            update_google_drive_output_secrets()

        oauth.assert_not_called()

    @patch("scripts.configure_secrets.update_google_drive_output_secrets")
    @patch("scripts.configure_secrets.run_setup")
    def test_main_runs_output_only_update_and_forwards_config(
        self, run_setup, update_output
    ):
        """Expose the narrow Drive output repair without running full setup."""
        result = main(
            [
                "--update-google-drive-output",
                "--rclone-config",
                "oauth-rclone.conf",
            ]
        )

        self.assertEqual(result, 0)
        update_output.assert_called_once_with(Path("oauth-rclone.conf"))
        run_setup.assert_not_called()

    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets._processor_repository", return_value="owner/fork")
    @patch("scripts.configure_secrets._ensure_github_cli")
    @patch(
        "builtins.input",
        return_value="https://drive.google.com/drive/folders/folder_123?usp=sharing",
    )
    def test_folder_secret_update_changes_only_folder_id(
        self, _input, _ensure_github_cli, _processor_repository, run
    ):
        """Update the folder ID from a link without changing other Actions secrets."""
        update_google_drive_folder_secret()

        run.assert_called_once_with(
            [
                "gh",
                "secret",
                "set",
                "GOOGLE_DRIVE_FOLDER_ID",
                "--repo",
                "owner/fork",
            ],
            input="folder_123",
            text=True,
            check=True,
        )

    @patch("scripts.configure_secrets.subprocess.run")
    @patch("scripts.configure_secrets._processor_repository", return_value="owner/fork")
    @patch("scripts.configure_secrets._ensure_github_cli")
    @patch("builtins.input", return_value="onyx")
    def test_folder_secret_update_rejects_folder_name_without_writing(
        self, _input, _ensure_github_cli, _processor_repository, run
    ):
        """Require a Drive folder URL and do not write a display name as its ID."""
        with self.assertRaisesRegex(SetupError, "Do not enter the folder name"):
            update_google_drive_folder_secret()

        run.assert_not_called()

    @patch("scripts.configure_secrets.update_google_drive_folder_secret")
    @patch("scripts.configure_secrets.run_setup")
    def test_main_runs_folder_only_update_mode(self, run_setup, update_folder):
        """Expose the narrow folder-ID update without invoking the full wizard."""
        result = main(["--update-google-drive-folder"])

        self.assertEqual(result, 0)
        update_folder.assert_called_once_with()
        run_setup.assert_not_called()

    @patch("scripts.configure_secrets.shutil.which", return_value="rclone")
    @patch("scripts.configure_secrets._run_captured")
    def test_rclone_rejects_missing_supplied_config_before_running_rclone(
        self, run_captured, _which
    ):
        """Fail clearly for a missing path without allowing rclone to create a config."""
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "missing-rclone.conf"

            with self.assertRaisesRegex(SetupError, "supplied rclone configuration"):
                _rclone_configuration(config_path)

        run_captured.assert_not_called()

    def test_rclone_config_rejects_missing_selected_remote(self):
        """Prevent incomplete config uploads when an output remote is not present."""
        with self.assertRaises(SetupError):
            _rclone_config_for_remotes("[known]\ntype = drive\n", {"missing"})

    @patch("builtins.input", return_value="onedrive:Documents/My writings")
    def test_rclone_destination_keeps_nested_path_and_spaces(self, _input):
        """Accept nested cloud folders without changing their path or spaces."""
        destination = _ask_rclone_destination("OneDrive output", {"onedrive:"})

        self.assertEqual(destination, "onedrive:Documents/My writings")

    @patch("scripts.configure_secrets.subprocess.run")
    def test_existing_secret_lookup_fetches_names_only(self, run):
        """List names for safe credential reuse without reading secret values."""
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="GEMINI_API_KEY\nOTHER_SECRET\n", stderr=""
        )

        names = _existing_github_secrets("owner/processor")

        self.assertEqual(names, {"GEMINI_API_KEY", "OTHER_SECRET"})
        self.assertEqual(
            run.call_args.args[0],
            [
                "gh",
                "secret",
                "list",
                "--repo",
                "owner/processor",
                "--json",
                "name",
                "--jq",
                ".[].name",
            ],
        )


    @patch("builtins.input", return_value="writings-sync-output:My writings")
    def test_google_drive_output_destination_strips_accidental_remote_prefix(self, _input):
        """Avoid doubling the remote prefix if the user includes it in the folder prompt."""
        self.assertEqual(
            _ask_google_drive_output_destination(),
            "writings-sync-output:My writings",
        )


if __name__ == "__main__":
    unittest.main()