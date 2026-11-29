"""Tests for workflow configuration validation and phase flags."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_pipeline import (
    RMAPI_REVISION,
    REMARKS_REVISION,
    REMARKS_NIXPKGS_REVISION,
    WorkflowConfigurationError,
    _prepare_rmapi,
    _render_remarks,
    process_and_publish,
    sync_sources,
    validate_configuration,
)


class PipelineConfigurationTests(unittest.TestCase):
    """Check valid source/output combinations and reject incomplete settings."""

    def test_remarks_revision_uses_the_latest_upstream_commit(self):
        """Pin the latest reviewed Remarks commit with current-format support."""
        self.assertEqual(
            REMARKS_REVISION,
            "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051",
        )

    def test_remarks_runs_the_image_tag_reported_by_docker_load(self):
        """Use Nix's generated local image tag instead of assuming latest exists."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.rmdoc").touch()
            (input_directory / "note.metadata").touch()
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
            nix_build = next(
                call
                for call in run_command.call_args_list
                if call.args[0][:2] == ["nix", "build"]
            )
            self.assertEqual(docker_run[-3], loaded_image)
            self.assertTrue(docker_load.kwargs["capture_output"])
            self.assertTrue(docker_load.kwargs["text"])
            self.assertEqual(
                nix_build.args[0],
                [
                    "nix",
                    "build",
                    "--override-input",
                    "nixpkgs",
                    f"github:NixOS/nixpkgs/{REMARKS_NIXPKGS_REVISION}",
                    ".#dockerBin",
                ],
            )

    def test_remarks_runs_each_document_with_an_isolated_input_root(self):
        """Prevent Remarks from indexing one document against another's pages."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            for document_id in ("first", "second"):
                (input_directory / f"{document_id}.metadata").write_text(
                    "{}", encoding="utf-8"
                )
                (input_directory / f"{document_id}.content").write_text(
                    "{}", encoding="utf-8"
                )
                page_directory = input_directory / document_id
                page_directory.mkdir()
                (page_directory / "page.rm").write_text(
                    "page data", encoding="utf-8"
                )
            output_directory = runner_temp / "remarks-output"

            def run(command, **kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout="Loaded image: remarks-bin:current\n",
                        stderr="",
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._run", side_effect=run) as run_command,
            ):
                _render_remarks(input_directory, output_directory)

            docker_runs = [
                call.args[0]
                for call in run_command.call_args_list
                if call.args[0][:2] == ["docker", "run"]
            ]
            self.assertEqual(len(docker_runs), 2)
            isolated_document_ids = set()
            for command in docker_runs:
                input_mount = command[command.index("--volume") + 1].removesuffix(":/in")
                document_input = Path(input_mount)
                metadata_files = list(document_input.glob("*.metadata"))
                self.assertEqual(len(metadata_files), 1)
                document_id = metadata_files[0].stem
                self.assertTrue((document_input / document_id / "page.rm").is_file())
                isolated_document_ids.add(document_id)
            self.assertEqual(isolated_document_ids, {"first", "second"})

    def test_remarks_rejects_input_without_root_level_metadata(self):
        """Fail before building Remarks if prepared files are not Xochitl-like."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.rmdoc").touch()

            with (
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._run") as run_command,
                self.assertRaisesRegex(RuntimeError, "root-level \\.metadata"),
            ):
                _render_remarks(input_directory, runner_temp / "remarks-output")

            run_command.assert_not_called()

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

    def test_rmapi_reuses_a_cached_executable(self):
        """Avoid rebuilding the pinned rmapi binary when Actions restored its cache."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            executable = runner_temp / "rmapi"
            executable.write_bytes(b"cached executable")
            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline._run") as run,
                patch.dict("os.environ", {"RMAPI_CONFIG_YAML": "config: value"}),
            ):
                actual_executable, _config_file = _prepare_rmapi()

            self.assertEqual(actual_executable, executable)
            self.assertEqual(executable.read_bytes(), b"cached executable")
            run.assert_not_called()

    def test_process_skips_transcription_and_publication_when_no_source_changed(self):
        """Avoid all processing and output sync work on an unchanged scheduled run."""
        with (
            patch.dict(
                "os.environ",
                {
                    "REMARKABLE_ENABLED": "true",
                    "REMARKABLE_SOURCE_CHANGED": "false",
                    "GOOGLE_DRIVE_ENABLED": "true",
                    "GOOGLE_DRIVE_SOURCE_CHANGED": "false",
                    "FORCE_OUTPUT_PUBLISH": "false",
                },
                clear=True,
            ),
            patch("scripts.run_pipeline._run_script") as run_script,
        ):
            process_and_publish()

        run_script.assert_not_called()

    def test_processes_only_changed_sources_and_publishes_their_outputs(self):
        """Leave unchanged Google Drive outputs alone when only reMarkable changed."""
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.dict(
                    "os.environ",
                    {
                        "RUNNER_TEMP": temporary,
                        "REMARKABLE_ENABLED": "true",
                        "REMARKABLE_SOURCE_CHANGED": "true",
                        "GOOGLE_DRIVE_ENABLED": "true",
                        "GOOGLE_DRIVE_SOURCE_CHANGED": "false",
                        "FORCE_OUTPUT_PUBLISH": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline._reset_directory"),
                patch("scripts.run_pipeline._render_remarks"),
                patch("scripts.run_pipeline._run_script") as run_script,
            ):
                process_and_publish()

            calls = [call.args for call in run_script.call_args_list]
            transcription = next(call for call in calls if call[0] == "transcribe_pdfs.py")
            publication = next(call for call in calls if call[0] == "publish_outputs.py")

        self.assertIn("--skip-google-drive", transcription)
        self.assertNotIn("--skip-remarkable", transcription)
        self.assertEqual(
            publication,
            ("publish_outputs.py", "--only", "Raw", "--only", "reMarkable", "--only", "Markdown"),
        )

    def test_google_drive_change_skips_remarkable_and_limits_publication(self):
        """Process Drive PDFs alone and publish only their archive and Markdown."""
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.dict(
                    "os.environ",
                    {
                        "RUNNER_TEMP": temporary,
                        "REMARKABLE_ENABLED": "true",
                        "REMARKABLE_SOURCE_CHANGED": "false",
                        "GOOGLE_DRIVE_ENABLED": "true",
                        "GOOGLE_DRIVE_SOURCE_CHANGED": "true",
                        "GOOGLE_DRIVE_OUTPUT_DIR": "Boox",
                        "FORCE_OUTPUT_PUBLISH": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline._render_remarks") as render_remarks,
                patch("scripts.run_pipeline._run_script") as run_script,
            ):
                process_and_publish()

            calls = [call.args for call in run_script.call_args_list]
            transcription = next(call for call in calls if call[0] == "transcribe_pdfs.py")
            publication = next(call for call in calls if call[0] == "publish_outputs.py")

        render_remarks.assert_not_called()
        self.assertIn("--skip-remarkable", transcription)
        self.assertNotIn("--skip-google-drive", transcription)
        self.assertEqual(
            publication,
            ("publish_outputs.py", "--only", "Boox", "--only", "Markdown"),
        )

    def test_manual_run_can_publish_all_outputs_without_source_changes(self):
        """Allow manual runs to seed a newly configured output destination."""
        with (
            patch.dict(
                "os.environ",
                {
                    "REMARKABLE_ENABLED": "true",
                    "REMARKABLE_SOURCE_CHANGED": "false",
                    "GOOGLE_DRIVE_ENABLED": "false",
                    "GOOGLE_DRIVE_SOURCE_CHANGED": "false",
                    "FORCE_OUTPUT_PUBLISH": "true",
                },
                clear=True,
            ),
            patch("scripts.run_pipeline._run_script") as run_script,
        ):
            process_and_publish()

        self.assertEqual(run_script.call_args_list[0].args, ("publish_outputs.py",))
        self.assertEqual(len(run_script.call_args_list), 1)

    def test_sync_records_google_drive_change_status_for_the_process_phase(self):
        """Pass the Drive synchronization result to the later processing step."""
        with (
            patch.dict(
                "os.environ",
                {
                    "REMARKABLE_ENABLED": "false",
                    "GOOGLE_DRIVE_ENABLED": "true",
                },
                clear=True,
            ),
            patch(
                "scripts.run_pipeline._run_script",
                side_effect=[
                    "",
                    "Synced 2 latest Google Drive PDF(s).\n"
                    "GOOGLE_DRIVE_SOURCE_CHANGED=true",
                ],
            ) as run_script,
            patch("scripts.run_pipeline._write_github_environment") as write_environment,
        ):
            sync_sources()

        self.assertEqual(run_script.call_args_list[0].args, ("publish_outputs.py", "--restore"))
        self.assertEqual(run_script.call_args_list[1].args, ("sync_google_drive.py",))
        self.assertTrue(run_script.call_args_list[1].kwargs["capture_output"])
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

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