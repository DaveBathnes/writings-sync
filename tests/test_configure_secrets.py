"""Tests for the interactive Actions-secret setup helper."""

import subprocess
import unittest
from unittest.mock import patch

from scripts.configure_secrets import (
    MANAGED_SECRETS,
    SetupError,
    _ask_rclone_destination,
    _existing_github_secrets,
    _rclone_config_for_remotes,
    apply_secrets,
)


class ConfigureSecretsTests(unittest.TestCase):
    """Ensure the wizard passes credential values safely and scopes cleanup."""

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