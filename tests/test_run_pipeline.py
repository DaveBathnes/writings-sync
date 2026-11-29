"""Tests for workflow configuration validation and phase flags."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_pipeline import (
    RMAPI_REVISION,
    REMARKS_REVISION,
    WorkflowConfigurationError,
    _prepare_rmapi,
    _render_remarks,
    validate_configuration,
)


class PipelineConfigurationTests(unittest.TestCase):
    """Check valid source/output combinations and reject incomplete settings."""

    def test_remarks_revision_uses_glibc_compatible_dependencies(self):
        """Keep the renderer on the last revision with GLIBC-compatible wheels."""
        self.assertEqual(
            REMARKS_REVISION,
            "35c477eca23e0b22646778a7fbaccaa954fa5677",
        )

    def test_remarks_runs_the_image_tag_reported_by_docker_load(self):
        """Use Nix's generated local image tag instead of assuming latest exists."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.rmdoc").touch()
            output_directory = runner_temp / "remarks-output"
            loaded_image = "remarks-bin:jia2b0c8dl2jlvi5q85yw84a0"

            def run(command, **kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout=f"Loaded image: {loaded_image}\n",
                        stderr="",
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._run", side_effect=run) as run_command,
            ):
                _render_remarks(input_directory, output_directory)

            docker_run = next(
                call.args[0]
                for call in run_command.call_args_list
                if call.args[0][:2] == ["docker", "run"]
            )
            docker_load = next(
                call
                for call in run_command.call_args_list
                if call.args[0][:2] == ["docker", "load"]
            )
            self.assertEqual(docker_run[-3], loaded_image)
            self.assertTrue(docker_load.kwargs["capture_output"])
            self.assertTrue(docker_load.kwargs["text"])

    def test_rmapi_build_fetches_the_pinned_source_revision(self):
        """Keep the cloud-download tool reproducible across workflow runs."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run") as run,
                patch.dict("os.environ", {"RMAPI_CONFIG_YAML": "config: value"}),
            ):
                executable, config_file = _prepare_rmapi()

            source_directory = runner_temp / "rmapi-source"
            commands = [call.args[0] for call in run.call_args_list]
            self.assertIn(
                [
                    "git",
                    "-C",
                    str(source_directory),
                    "fetch",
                    "--depth=1",
                    "origin",
                    RMAPI_REVISION,
                ],
                commands,
            )
            self.assertIn(
                [
                    "git",
                    "-C",
                    str(source_directory),
                    "checkout",
                    "--detach",
                    "FETCH_HEAD",
                ],
                commands,
            )
            self.assertEqual(executable, runner_temp / "rmapi")
            self.assertEqual(config_file.read_text(encoding="utf-8"), "config: value\n")

    def test_rmapi_does_not_reuse_a_short_lived_user_token(self):
        """Let each fresh runner obtain a new user token from the device token."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run"),
                patch.dict(
                    "os.environ",
                    {
                        "RMAPI_DEVICE_TOKEN": "persistent-device-token",
                        "RMAPI_USER_TOKEN": "expired-session-token",
                    },
                    clear=True,
                ),
            ):
                _executable, config_file = _prepare_rmapi()

            self.assertEqual(
                config_file.read_text(encoding="utf-8"),
                "devicetoken: persistent-device-token\n",
            )

    def test_rmapi_config_drops_a_cached_short_lived_user_token(self):
        """Renew session credentials even when an existing config contains one."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run"),
                patch.dict(
                    "os.environ",
                    {
                        "RMAPI_CONFIG_YAML": (
                            "devicetoken: persistent-device-token\n"
                            "usertoken: expired-session-token\n"
                        )
                    },
                    clear=True,
                ),
            ):
                _executable, config_file = _prepare_rmapi()

            config = config_file.read_text(encoding="utf-8")
            self.assertEqual(config, "devicetoken: persistent-device-token\n")
            self.assertNotIn("expired-session-token", config)

    def test_google_drive_and_rclone_output_enable_expected_phases(self):
        """Recognize a Drive source and cloud output without enabling reMarkable work."""
        flags = validate_configuration(
            {
                "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "service-account-json",
                "GOOGLE_DRIVE_FOLDER_ID": "folder-id",
                "OUTPUT_GOOGLE_DRIVE_REMOTE": "gdrive:Writings",
                "RCLONE_CONFIG_CONTENT": "[gdrive]\ntype = drive",
            }
        )

        self.assertTrue(flags["GOOGLE_DRIVE_ENABLED"])
        self.assertFalse(flags["REMARKABLE_ENABLED"])
        self.assertTrue(flags["RCLONE_CONFIGURED"])
        self.assertFalse(flags["REMARKABLE_TOKEN_CONFIGURED"])
        self.assertFalse(flags["REMARKABLE_SOURCE_CHANGED"])

    def test_remarkable_and_github_output_do_not_require_rclone(self):
        """Allow a reMarkable-only source with the private GitHub destination."""
        flags = validate_configuration(
            {
                "RMAPI_DEVICE_TOKEN": "device-token",
                "OUTPUT_GITHUB_REPOSITORY": "owner/archive",
                "OUTPUT_GITHUB_TOKEN": "github-token",
                "REMARKABLE_TOKEN_JSON": "plugin-token-json",
            }
        )

        self.assertFalse(flags["GOOGLE_DRIVE_ENABLED"])
        self.assertTrue(flags["REMARKABLE_ENABLED"])
        self.assertFalse(flags["RCLONE_CONFIGURED"])
        self.assertTrue(flags["REMARKABLE_TOKEN_CONFIGURED"])

    def test_google_drive_source_requires_both_credentials(self):
        """Reject partially configured Google Drive source credentials."""
        with self.assertRaisesRegex(WorkflowConfigurationError, "Configure both"):
            validate_configuration(
                {
                    "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "service-account-json",
                    "OUTPUT_GITHUB_REPOSITORY": "owner/archive",
                    "OUTPUT_GITHUB_TOKEN": "github-token",
                }
            )

    def test_google_drive_source_rejects_dot_as_folder_id(self):
        """Fail validation before syncing when the configured Drive ID is a placeholder."""
        with self.assertRaisesRegex(WorkflowConfigurationError, "GOOGLE_DRIVE_FOLDER_ID"):
            validate_configuration(
                {
                    "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "service-account-json",
                    "GOOGLE_DRIVE_FOLDER_ID": ".",
                    "OUTPUT_GITHUB_REPOSITORY": "owner/archive",
                    "OUTPUT_GITHUB_TOKEN": "github-token",
                }
            )

    def test_remarkable_user_token_alone_is_not_a_valid_source(self):
        """Require either a complete rmapi config or its device token."""
        with self.assertRaisesRegex(WorkflowConfigurationError, "RMAPI_CONFIG_YAML"):
            validate_configuration(
                {
                    "RMAPI_USER_TOKEN": "user-token",
                    "OUTPUT_GITHUB_REPOSITORY": "owner/archive",
                    "OUTPUT_GITHUB_TOKEN": "github-token",
                }
            )

    def test_output_is_required_and_github_credentials_must_be_paired(self):
        """Reject missing destinations and incomplete GitHub output credentials."""
        source = {
            "RMAPI_CONFIG_YAML": "rmapi-config",
        }
        with self.assertRaisesRegex(WorkflowConfigurationError, "at least one output"):
            validate_configuration(source)

        source.update({"OUTPUT_GITHUB_REPOSITORY": "owner/archive"})
        with self.assertRaisesRegex(WorkflowConfigurationError, "both OUTPUT_GITHUB"):
            validate_configuration(source)

    def test_rclone_destination_requires_its_configuration(self):
        """Ensure cloud outputs cannot proceed without the matching rclone config."""
        with self.assertRaisesRegex(WorkflowConfigurationError, "RCLONE_CONFIG_CONTENT"):
            validate_configuration(
                {
                    "RMAPI_CONFIG_YAML": "rmapi-config",
                    "OUTPUT_ONEDRIVE_REMOTE": "onedrive:Writings",
                }
            )


if __name__ == "__main__":
    unittest.main()