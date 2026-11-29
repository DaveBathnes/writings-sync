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
    _ask_rclone_destination,
    _configure_remarkable,
    _ensure_github_cli,
    _existing_github_secrets,
    _register_remarkable_device,
    _rclone_configuration,
    _rclone_config_for_remotes,
    apply_secrets,
    main,
)


class ConfigureSecretsTests(unittest.TestCase):
    """Ensure the wizard passes credential values safely and scopes cleanup."""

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
    def test_secret_values_are_sent_on_stdin_and_stale_managed_values_removed(
        self, _input, run
    ):
        """Keep the token out of argv and delete only known unused secrets."""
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
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["gh", "secret", "delete", "GEMINI_API_KEY", "--repo", "owner/processor"],
        )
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
        self.assertIn("download its JSON key", guidance)
        self.assertIn("enter its full path", guidance)
        self.assertIn("reuse the key from the Google Drive source setup", guidance)
        self.assertIn("as Editor", guidance)
        self.assertIn("OneDrive", guidance)
        continue_setup.assert_called_once()
        run.assert_called_once_with(["rclone", "config"], check=True)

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

    @patch("scripts.configure_secrets.run_setup")
    def test_main_passes_rclone_config_path(self, run_setup):
        """Expose the existing rclone config path through the setup command line."""
        result = main(["--rclone-config", "rclone.conf", "--no-browser"])

        self.assertEqual(result, 0)
        run_setup.assert_called_once_with(
            no_browser=True, rclone_config=Path("rclone.conf")
        )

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
        """List names for cleanup planning without reading secret values."""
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


if __name__ == "__main__":
    unittest.main()