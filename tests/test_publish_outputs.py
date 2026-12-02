"""Tests for restoring and publishing archive folders to configured destinations."""

import base64
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.integrations.rclone import _copy
from scripts.publish_outputs import publish_outputs, restore_outputs


class FakeRcloneProcess:
    """Provide deterministic output for a mocked rclone child process."""

    def __init__(self, output: str = "", return_code: int = 0):
        self.stdout = io.StringIO(output)
        self.return_code = return_code

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def wait(self):
        return self.return_code


class OutputPublishingTests(unittest.TestCase):
    """Verify output configuration and cloud/GitHub transfer behavior."""

    @patch("scripts.integrations.rclone.subprocess.run")
    @patch("scripts.integrations.rclone.subprocess.Popen")
    def test_rclone_copy_streams_progress_while_running(self, popen, run):
        """Show rclone transfer output as it arrives instead of after completion."""

        popen.return_value = FakeRcloneProcess("Transferred: 1 MiB / 1 MiB\n")
        output = io.StringIO()

        with redirect_stdout(output):
            _copy(["rclone", "copy", "source", "remote"], {})

        self.assertIn("Transferred: 1 MiB / 1 MiB", output.getvalue())
        self.assertIn("--stats-one-line", popen.call_args.args[0])
        self.assertIn("--tpslimit", popen.call_args.args[0])
        self.assertNotIn("--progress", popen.call_args.args[0])
        self.assertFalse(popen.call_args.kwargs["stdout"] is None)
        run.assert_not_called()

    @patch("scripts.integrations.rclone.subprocess.run")
    @patch("scripts.integrations.rclone.subprocess.Popen")
    def test_rclone_copy_obscures_paths_in_error_logs(self, popen, run):
        """Obscure personal note/folder paths if rclone emits an ERROR line."""
        popen.return_value = FakeRcloneProcess(
            "<3>ERROR : reMarkable/2. Libraries/Blog: rateLimitExceeded\n"
        )
        output = io.StringIO()

        with redirect_stdout(output):
            _copy(["rclone", "copy", "source", "remote"], {})

        logged = output.getvalue()
        self.assertNotIn("Blog", logged)
        self.assertNotIn("reMarkable/2. Libraries", logged)
        self.assertIn("<3>ERROR : [", logged)
        self.assertIn("rateLimitExceeded", logged)
        run.assert_not_called()

    def test_publishes_all_output_directories_to_each_configured_remote(self):
        """Publish each existing output folder to both configured remotes."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            for directory in ("Raw", "reMarkable", "Markdown", "GoogleDrive"):
                (source_root / directory).mkdir()

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch("scripts.integrations.rclone.subprocess.Popen") as popen,
            ):
                popen.side_effect = lambda *_args, **_kwargs: FakeRcloneProcess()
                count = publish_outputs(
                    source_root,
                    "gdrive:My writings",
                    "onedrive:Documents/My writings",
                    "[gdrive]\ntype = drive\n[onedrive]\ntype = onedrive\n",
                )

        self.assertEqual(count, 8)
        commands = [call.args[0] for call in popen.call_args_list]
        destinations = [command[3] for command in commands]
        self.assertEqual(
            destinations,
            [
                "gdrive:My writings/Raw",
                "gdrive:My writings/reMarkable",
                "gdrive:My writings/Markdown",
                "gdrive:My writings/GoogleDrive",
                "onedrive:Documents/My writings/Raw",
                "onedrive:Documents/My writings/reMarkable",
                "onedrive:Documents/My writings/Markdown",
                "onedrive:Documents/My writings/GoogleDrive",
            ],
        )
        self.assertTrue(
            all(command[1] == "copy" for command in commands)
        )
        self.assertTrue(
            all("--delete" not in command for command in commands)
        )
        self.assertTrue(
            all("--stats-one-line" in command for command in commands)
        )
        self.assertTrue(
            all("--progress" not in command for command in commands)
        )

    def test_skips_output_directories_that_do_not_exist(self):
        """Avoid invoking rclone for configured output folders absent locally."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Raw").mkdir()
            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch("scripts.integrations.rclone.subprocess.Popen") as popen,
            ):
                popen.side_effect = lambda *_args, **_kwargs: FakeRcloneProcess()
                count = publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                )

        self.assertEqual(count, 1)
        popen.assert_called_once()

    def test_publishes_google_drive_archive_to_custom_folder(self):
        """Publish the Google Drive archive under its configured folder name."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Boox").mkdir()
            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch("scripts.integrations.rclone.subprocess.Popen") as popen,
            ):
                popen.side_effect = lambda *_args, **_kwargs: FakeRcloneProcess()
                count = publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    google_drive_output_dir=Path("Boox"),
                )

        self.assertEqual(count, 1)
        self.assertEqual(popen.call_args.args[0][3], "gdrive:Writings/Boox")

    def test_publishes_only_requested_managed_output_directories(self):
        """Avoid syncing unrelated managed folders after a source-specific update."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            for directory in ("Raw", "reMarkable", "Markdown", "Boox"):
                (source_root / directory).mkdir()

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch("scripts.integrations.rclone.subprocess.Popen") as popen,
            ):
                popen.side_effect = lambda *_args, **_kwargs: FakeRcloneProcess()
                count = publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    google_drive_output_dir=Path("Boox"),
                    only=(Path("Markdown"), Path("Boox")),
                )

        self.assertEqual(count, 2)
        self.assertEqual(
            [call.args[0][3] for call in popen.call_args_list],
            ["gdrive:Writings/Markdown", "gdrive:Writings/Boox"],
        )

    def test_rejects_unmanaged_folder_in_publication_selection(self):
        """Prevent a caller from publishing arbitrary directories by name."""
        with (
            patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
            self.assertRaisesRegex(RuntimeError, "Unknown managed output folder"),
        ):
            publish_outputs(
                Path("."),
                "gdrive:Writings",
                "",
                "[gdrive]\ntype = drive\n",
                only=(Path("unrelated"),),
            )

    def test_requires_an_output_destination(self):
        """Reject publishing when neither supported output remote is configured."""
        with self.assertRaisesRegex(RuntimeError, "OUTPUT_GOOGLE_DRIVE_REMOTE"):
            publish_outputs(Path("."), "", "", "")

    def test_requires_rclone_config_when_destination_is_configured(self):
        """Reject configured destinations when rclone credentials are missing."""
        with self.assertRaisesRegex(RuntimeError, "RCLONE_CONFIG_CONTENT"):
            publish_outputs(Path("."), "gdrive:Writings", "", "")

    def test_missing_remote_section_fails_before_github_or_cloud_publish(self):
        """Reject a stale shared config before starting any destination copies."""
        with (
            patch(
                "scripts.publish_outputs.shutil.which",
                side_effect=lambda name: name,
            ),
            patch("scripts.publish_outputs._publish_github_outputs") as publish_github,
            self.assertRaisesRegex(
                RuntimeError,
                "missing the rclone remote section required by OneDrive.*shared rclone config",
            ),
        ):
            publish_outputs(
                Path("."),
                "gdrive:Writings",
                "onedrive:Documents/Writings",
                "[gdrive]\ntype = drive\n",
                github_repository="owner/archive",
                github_token="token",
            )

        publish_github.assert_not_called()

    def test_explains_google_service_account_storage_quota_failure(self):
        """Explain how to fix Drive uploads rejected for lacking service-account quota."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Raw").mkdir()
            error = subprocess.CalledProcessError(
                1,
                ["rclone", "copy"],
                stderr=(
                    "googleapi: Error 403: Service Accounts do not have storage quota, "
                    "storageQuotaExceeded"
                ),
            )
            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch(
                    "scripts.integrations.rclone.subprocess.Popen",
                    return_value=FakeRcloneProcess(error.stderr, error.returncode),
                ),
                self.assertRaisesRegex(RuntimeError, "Google OAuth.*Shared Drive"),
            ):
                publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                )

    def test_publishes_changes_to_private_github_repository(self):
        """Commit managed output folders while retaining unrelated repository files."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Raw").mkdir()
            (source_root / "Raw" / "latest.pdf").write_text("source", encoding="utf-8")
            (source_root / "Markdown").mkdir()
            (source_root / "Markdown" / "new.md").write_text("new", encoding="utf-8")
            repository_snapshot = {}
            repository_paths = []

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    repository_paths.append(repository_path)
                    (repository_path / "README.md").write_text("keep", encoding="utf-8")
                    (repository_path / "Markdown").mkdir()
                    (repository_path / "Markdown" / "old.md").write_text(
                        "retain", encoding="utf-8"
                    )
                if "push" in command:
                    repository_path = repository_paths[0]
                    repository_snapshot["readme"] = (repository_path / "README.md").read_text(
                        encoding="utf-8"
                    )
                    repository_snapshot["old_note_exists"] = (
                        repository_path / "Markdown" / "old.md"
                    ).exists()
                    repository_snapshot["new_note"] = (
                        repository_path / "Markdown" / "new.md"
                    ).read_text(encoding="utf-8")
                    repository_snapshot["source_pdf"] = (
                        repository_path / "Raw" / "latest.pdf"
                    ).read_text(encoding="utf-8")
                if "diff" in command:
                    return subprocess.CompletedProcess(command, 1)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git) as run,
            ):
                count = publish_outputs(
                    source_root,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )

        self.assertEqual(count, 2)
        self.assertEqual(repository_snapshot["readme"], "keep")
        self.assertFalse(repository_snapshot["old_note_exists"])
        self.assertEqual(repository_snapshot["new_note"], "new")
        self.assertEqual(repository_snapshot["source_pdf"], "source")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(any("commit" in command for command in commands))
        self.assertTrue(any("push" in command for command in commands))
        self.assertTrue(
            any("add" in command and "--all" in command for command in commands)
        )
        self.assertNotIn("secret-token", " ".join(" ".join(command) for command in commands))
        expected_header = "AUTHORIZATION: basic " + base64.b64encode(
            b"x-access-token:secret-token"
        ).decode("ascii")
        self.assertTrue(
            all(call.kwargs["env"]["GIT_CONFIG_VALUE_0"] == expected_header for call in run.call_args_list)
        )

    def test_github_only_checkpoint_skips_configured_cloud_destinations(self):
        """Make the GitHub archive usable before any secondary cloud upload."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Raw").mkdir()
            (source_root / "Raw" / "latest.rmdoc").write_text(
                "source", encoding="utf-8"
            )
            published_snapshot = {}
            repository_paths = []

            def run_git(command, **kwargs):
                if command[0] == "rclone":
                    self.fail("GitHub checkpoints must not attempt cloud uploads")
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    repository_paths.append(repository_path)
                if "push" in command:
                    published_snapshot["source"] = (
                        repository_paths[0] / "Raw" / "latest.rmdoc"
                    ).read_text(encoding="utf-8")
                if "diff" in command:
                    return subprocess.CompletedProcess(command, 1)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git) as run,
            ):
                count = publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "rclone config is intentionally unused",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                    only=(Path("Raw"),),
                    github_only=True,
                )

        self.assertEqual(count, 1)
        self.assertEqual(published_snapshot["source"], "source")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(any("push" in command for command in commands))
        self.assertFalse(any(command[0] == "rclone" for command in commands))

    def test_github_publish_finishes_before_a_cloud_upload_failure(self):
        """Preserve a source checkpoint on GitHub if a secondary upload is rejected."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Raw").mkdir()
            (source_root / "Raw" / "latest.rmdoc").write_text(
                "source", encoding="utf-8"
            )
            repository_paths = []
            events = []

            def run(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    repository_paths.append(repository_path)
                if "push" in command:
                    events.append("github")
                    self.assertEqual(
                        (repository_paths[0] / "Raw" / "latest.rmdoc").read_text(
                            encoding="utf-8"
                        ),
                        "source",
                    )
                if "diff" in command:
                    return subprocess.CompletedProcess(command, 1)
                return subprocess.CompletedProcess(command, 0)

            def run_rclone(_command, **_kwargs):
                events.append("cloud")
                return FakeRcloneProcess(
                    "Google Drive storageQuotaExceeded: no service-account quota\n",
                    1,
                )

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run),
                patch(
                    "scripts.integrations.rclone.subprocess.Popen",
                    side_effect=run_rclone,
                ),
                self.assertRaisesRegex(RuntimeError, "Google OAuth.*Shared Drive"),
            ):
                publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                    only=(Path("Raw"),),
                )

        self.assertEqual(events, ["github", "cloud"])

    def test_restore_prefers_github_and_uses_cloud_only_for_missing_folders(self):
        """Keep GitHub checkpoint data authoritative while bootstrapping missing folders."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            cloud_copies = []

            def run(command, **kwargs):
                if command[0] == "git" and command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    (repository_path / "Raw").mkdir()
                    (repository_path / "Raw" / "github-source.rmdoc").write_text(
                        "primary", encoding="utf-8"
                    )
                if command[0] == "rclone" and command[1] == "copy":
                    cloud_copies.append(command[2])
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run),
            ):
                restore_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )

            self.assertEqual(
                (source_root / "Raw" / "github-source.rmdoc").read_text(
                    encoding="utf-8"
                ),
                "primary",
            )
            self.assertNotIn("gdrive:Writings/Raw", cloud_copies)
            self.assertIn("gdrive:Writings/Markdown", cloud_copies)

    def test_cloud_restore_failure_does_not_block_github_backed_run(self):
        """Treat cloud restore as optional when GitHub is the primary archive."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            cloud_copies = []

            def run(command, **kwargs):
                if command[0] == "git" and command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    (repository_path / "Raw").mkdir()
                    (repository_path / "Raw" / "github-source.rmdoc").write_text(
                        "primary", encoding="utf-8"
                    )
                if command[0] == "rclone" and command[1] == "copy":
                    cloud_copies.append(command[2])
                    raise subprocess.CalledProcessError(1, command)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run),
            ):
                count = restore_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )

            self.assertEqual(count, 1)
            self.assertEqual(
                (source_root / "Raw" / "github-source.rmdoc").read_text(
                    encoding="utf-8"
                ),
                "primary",
            )
            self.assertEqual(len(cloud_copies), 3)

    def test_does_not_commit_unchanged_github_archive(self):
        """Avoid commits and pushes when the managed files are already current."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Markdown").mkdir()
            (source_root / "Markdown" / "note.md").write_text("same", encoding="utf-8")

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    repository_path.mkdir()
                    (repository_path / "Markdown").mkdir()
                    (repository_path / "Markdown" / "note.md").write_text(
                        "same", encoding="utf-8"
                    )
                if "diff" in command:
                    return subprocess.CompletedProcess(command, 0)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git) as run,
            ):
                count = publish_outputs(
                    source_root,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(count, 1)
        self.assertFalse(any("commit" in command or "push" in command for command in commands))

    def test_restores_from_github_when_it_is_the_only_destination(self):
        """Restore archive state from the private repository without requiring rclone."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    (repository_path / "Raw").mkdir(parents=True)
                    (repository_path / "Raw" / "note.pdf").write_text(
                        "source", encoding="utf-8"
                    )
                    (repository_path / "Markdown").mkdir()
                    (repository_path / "Markdown" / "note.md").write_text(
                        "transcribed", encoding="utf-8"
                    )
                return subprocess.CompletedProcess(command, 0)

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git),
            ):
                count = restore_outputs(
                    source_root,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )

            self.assertEqual((source_root / "Raw" / "note.pdf").read_text(encoding="utf-8"), "source")
            self.assertEqual(
                (source_root / "Markdown" / "note.md").read_text(encoding="utf-8"),
                "transcribed",
            )

        self.assertEqual(count, 2)

    def test_complete_github_restore_does_not_require_rclone(self):
        """Skip cloud tooling when GitHub already has every managed folder."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    for directory in ("Raw", "reMarkable", "Markdown", "GoogleDrive"):
                        (repository_path / directory).mkdir(parents=True)
                return subprocess.CompletedProcess(command, 0)

            def find_program(name):
                return "git" if name == "git" else None

            with (
                patch("scripts.publish_outputs.shutil.which", side_effect=find_program),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git),
            ):
                count = restore_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )
                self.assertTrue((source_root / "Raw").is_dir())
                self.assertTrue((source_root / "Markdown").is_dir())

        self.assertEqual(count, 4)

    def test_missing_github_folders_do_not_block_without_rclone(self):
        """Keep the primary GitHub-backed run going when optional cloud restore is unavailable."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    repository_path = Path(command[-1])
                    (repository_path / "Raw").mkdir(parents=True)
                return subprocess.CompletedProcess(command, 0)

            def find_program(name):
                return "git" if name == "git" else None

            with (
                patch("scripts.publish_outputs.shutil.which", side_effect=find_program),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git),
            ):
                count = restore_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )
                self.assertTrue((source_root / "Raw").is_dir())

        self.assertEqual(count, 1)

    def test_requires_both_github_repository_and_token(self):
        """Reject incomplete GitHub output credentials."""
        with self.assertRaisesRegex(RuntimeError, "OUTPUT_GITHUB_REPOSITORY and OUTPUT_GITHUB_TOKEN"):
            publish_outputs(
                Path("."), "", "", "", github_repository="private-owner/private-writings"
            )

    def test_rejects_non_repository_github_target(self):
        """Require GitHub output to be specified as owner/repository, not a URL."""
        with patch("scripts.publish_outputs.shutil.which", return_value="git"):
            with self.assertRaisesRegex(RuntimeError, "owner/repository"):
                publish_outputs(
                    Path("."),
                    "",
                    "",
                    "",
                    github_repository="https://github.com/private-owner/private-writings",
                    github_token="secret-token",
                )

    def test_restores_prior_state_from_first_configured_output(self):
        """Restore all archive folders from the first configured remote only."""
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("scripts.publish_outputs.shutil.which", return_value="rclone"),
                patch("scripts.publish_outputs.subprocess.run") as run,
            ):
                count = restore_outputs(
                    Path(temporary),
                    "gdrive:Primary",
                    "onedrive:Secondary",
                    "[gdrive]\ntype = drive\n[onedrive]\ntype = onedrive\n",
                )

        self.assertEqual(count, 4)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(len(commands), 8)
        self.assertEqual(commands[0], ["rclone", "mkdir", "gdrive:Primary/Raw"])
        self.assertEqual(commands[1][:3], ["rclone", "copy", "gdrive:Primary/Raw"])
        self.assertEqual(commands[6], ["rclone", "mkdir", "gdrive:Primary/GoogleDrive"])
        self.assertTrue(all(call.kwargs["check"] for call in run.call_args_list))

    def test_reuses_runner_temp_github_checkout_across_restore_and_checkpoints(self):
        """Clone the GitHub archive once per runner job and reuse it for checkpoints."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            runner_temp = root / "runner_temp"
            runner_temp.mkdir()
            clone_calls = []

            def run_git(command, **kwargs):
                if command[1:3] == ["clone", "--depth=1"]:
                    clone_calls.append(command)
                    repo_path = Path(command[-1])
                    (repo_path / ".git").mkdir(parents=True)
                    (repo_path / "Raw").mkdir()
                    (repo_path / "Raw" / "note.rmdoc").write_bytes(b"initial")
                if "diff" in command:
                    return subprocess.CompletedProcess(command, 1)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch.dict("os.environ", {"RUNNER_TEMP": str(runner_temp)}),
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs.subprocess.run", side_effect=run_git),
            ):
                restore_outputs(
                    workspace,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                )
                (workspace / "Markdown").mkdir()
                (workspace / "Markdown" / "note.md").write_text("v1", encoding="utf-8")
                publish_outputs(
                    workspace,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                    only=(Path("Markdown"),),
                    github_only=True,
                )
                (workspace / "Markdown" / "note.md").write_text("v2", encoding="utf-8")
                publish_outputs(
                    workspace,
                    "",
                    "",
                    "",
                    github_repository="private-owner/private-writings",
                    github_token="secret-token",
                    only=(Path("Markdown"),),
                )

            self.assertEqual(len(clone_calls), 1)

    def test_excludes_internal_dot_files_from_cloud_when_github_is_configured(self):
        """Keep .remarkable-typed-text and state JSON out of Google Drive / OneDrive."""
        with tempfile.TemporaryDirectory() as temporary:
            source_root = Path(temporary)
            (source_root / "Markdown").mkdir()
            (source_root / "Markdown" / "note.md").write_text("hi", encoding="utf-8")

            with (
                patch("scripts.publish_outputs.shutil.which", return_value="git"),
                patch("scripts.publish_outputs._publish_github_outputs", return_value=1),
                patch(
                    "scripts.publish_outputs._cloud_changed_files",
                    return_value=(None, ""),
                ),
                patch("scripts.integrations.rclone.subprocess.Popen") as popen,
            ):
                popen.side_effect = lambda *_args, **_kwargs: FakeRcloneProcess()
                publish_outputs(
                    source_root,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="owner/archive",
                    github_token="token",
                )

        rclone_cmd = popen.call_args.args[0]
        self.assertIn("--exclude", rclone_cmd)
        self.assertIn(".*", rclone_cmd)
        self.assertIn(".*/**", rclone_cmd)

    @patch("scripts.integrations.rclone.time.sleep")
    @patch("scripts.integrations.rclone.subprocess.Popen")
    def test_rclone_copy_retries_transient_rate_limit(self, popen, sleep):
        """Retry rclone copy when Google Drive returns a transient rateLimitExceeded."""
        popen.side_effect = [
            FakeRcloneProcess(
                "Failed to create file system: googleapi: Error 403: rateLimitExceeded\n",
                return_code=1,
            ),
            FakeRcloneProcess("Transferred: 1 / 1\n", return_code=0),
        ]

        _copy(["rclone", "copy", "source", "remote"], {})

        self.assertEqual(popen.call_count, 2)
        sleep.assert_called_once_with(15)

    def test_incremental_cloud_publish_uses_files_from_on_subsequent_runs(self):
        """Upload only changed files via --files-from after the initial cloud sync."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remote_repo = root / "remote.git"
            subprocess.run(["git", "init", "--bare", str(remote_repo)], check=True)
            seed = root / "seed"
            subprocess.run(["git", "clone", str(remote_repo), str(seed)], check=True)
            (seed / "README.md").write_text("seed\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(seed), "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init"],
                check=True,
            )
            subprocess.run(["git", "-C", str(seed), "push", "origin", "HEAD:main"], check=True)

            workspace = root / "workspace"
            (workspace / "Markdown").mkdir(parents=True)
            (workspace / "Markdown" / "a.md").write_text("alpha", encoding="utf-8")
            (workspace / "Markdown" / "b.md").write_text("beta", encoding="utf-8")

            captured_lists: list[str] = []

            def fake_copy(cmd, _env):
                if "--files-from" in cmd:
                    idx = cmd.index("--files-from") + 1
                    captured_lists.append(Path(cmd[idx]).read_text(encoding="utf-8"))

            with (
                patch(
                    "scripts.publish_outputs._clone_github_repository",
                    side_effect=lambda _repo, dest, _env: subprocess.run(
                        ["git", "clone", str(remote_repo), str(dest)],
                        check=True,
                    ),
                ),
                patch.dict("os.environ", {"RUNNER_TEMP": str(root / "runner-temp")}, clear=False),
                patch("scripts.integrations.rclone._copy", side_effect=fake_copy) as copy_mock,
            ):
                publish_outputs(
                    workspace,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="owner/archive",
                    github_token="token",
                )
                first_call_count = copy_mock.call_count
                self.assertEqual(captured_lists, [])
                self.assertTrue((workspace / "Markdown" / ".cloud-sync-state.json").is_file())

                (workspace / "Markdown" / "b.md").write_text("beta-updated", encoding="utf-8")
                (workspace / "Markdown" / ".sync.log").write_text("internal log", encoding="utf-8")
                publish_outputs(
                    workspace,
                    "gdrive:Writings",
                    "",
                    "[gdrive]\ntype = drive\n",
                    github_repository="owner/archive",
                    github_token="token",
                )

            self.assertEqual(copy_mock.call_count, first_call_count + 1)
            self.assertEqual(len(captured_lists), 1)
            self.assertEqual(captured_lists[0].strip(), "Markdown/b.md")


if __name__ == "__main__":
    unittest.main()