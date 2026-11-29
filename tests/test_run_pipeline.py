"""Tests for workflow configuration validation and phase flags."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_pipeline import (
    RMAPI_REVISION,
    REMARKS_REVISION,
    REMARKS_NIXPKGS_REVISION,
    REMARKABLE_RENDER_VERSION,
    REMARKABLE_RENDER_VERSION_KEY,
    WorkflowConfigurationError,
    _configure_remarks_fontconfig,
    _prepare_rmapi,
    _render_remarks,
    _remarkable_device_settings,
    _sync_remarkable,
    process_and_publish,
    render_changed_sources,
    sync_sources,
    transcribe_changed_sources,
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
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout='["/nix/store/test-remarks-env/bin/remarks"]',
                        stderr="",
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
                patch("scripts.run_pipeline._configure_remarks_fontconfig"),
                patch("scripts.run_pipeline._run_script"),
                patch(
                    "scripts.integrations.remarkable.remarkable_document_paths",
                    return_value={"note": Path("Work/Projects/Note")},
                ),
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
            docker_save = next(
                call
                for call in run_command.call_args_list
                if call.args[0][:2] == ["docker", "save"]
            )
            nix_build = next(
                call
                for call in run_command.call_args_list
                if call.args[0][:2] == ["nix", "build"]
            )
            image_index = docker_run.index(loaded_image)
            output_volume = f"{output_directory}:/out"
            output_volume_index = docker_run.index(output_volume)
            self.assertEqual(docker_run[output_volume_index - 1], "--volume")
            self.assertLess(output_volume_index, image_index)
            self.assertEqual(docker_run[image_index + 1 :], [
                "/remarks_renderer.py",
                "/in",
                "/out/Work/Projects",
                "PAPER_PRO",
            ])
            self.assertEqual(
                docker_run[docker_run.index("--entrypoint") + 1],
                "/nix/store/test-remarks-env/bin/python",
            )
            self.assertIn("XDG_CACHE_HOME=/tmp/.cache", docker_run)
            self.assertTrue(docker_load.kwargs["capture_output"])
            self.assertTrue(docker_load.kwargs["text"])
            self.assertEqual(docker_save.args[0][0:2], ["docker", "save"])
            self.assertIn(str(runner_temp / "remarks-image.tar"), docker_save.args[0])
            self.assertIn(loaded_image, docker_save.args[0])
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

    def test_cached_remarks_image_skips_clone_and_nix_build(self):
        """Use the restored image archive instead of rebuilding Remarks."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.rmdoc").touch()
            (input_directory / "note.metadata").touch()
            output_directory = runner_temp / "remarks-output"
            image_archive = runner_temp / "remarks-image.tar"
            image_archive.write_bytes(b"cached docker image")
            cached_image = "remarks-bin:cached"

            def run(command, **kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout=f"Loaded image: {cached_image}\n",
                        stderr="",
                    )
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout='["/nix/store/test-remarks-env/bin/remarks"]',
                        stderr="",
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
                patch("scripts.run_pipeline._configure_remarks_fontconfig") as configure,
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._run", side_effect=run) as run_command,
            ):
                _render_remarks(input_directory, output_directory)

            commands = [call.args[0] for call in run_command.call_args_list]
            self.assertTrue(any(command[:2] == ["docker", "run"] for command in commands))
            self.assertFalse(any(command[0] == "nix" for command in commands))
            self.assertFalse(any(command[:2] == ["git", "clone"] for command in commands))
            self.assertEqual(
                next(command for command in commands if command[:2] == ["docker", "load"]),
                ["docker", "load", "--input", str(image_archive)],
            )
            configure.assert_not_called()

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
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout='["/nix/store/test-remarks-env/bin/remarks"]',
                        stderr="",
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
                patch("scripts.run_pipeline._configure_remarks_fontconfig"),
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._run", side_effect=run) as run_command,
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_DEVICE_MAP": json.dumps(
                            {"first": "Paper Pro Move", "second": "Paper Pure"}
                        )
                    },
                ),
            ):
                _render_remarks(input_directory, output_directory)

            docker_runs = [
                call.args[0]
                for call in run_command.call_args_list
                if call.args[0][:2] == ["docker", "run"]
            ]
            self.assertEqual(len(docker_runs), 2)
            isolated_document_ids = set()
            selected_devices = set()
            for command in docker_runs:
                input_mount = next(
                    value.removesuffix(":/in")
                    for value in command
                    if value.endswith(":/in")
                )
                document_input = Path(input_mount)
                metadata_files = list(document_input.glob("*.metadata"))
                self.assertEqual(len(metadata_files), 1)
                document_id = metadata_files[0].stem
                self.assertTrue((document_input / document_id / "page.rm").is_file())
                isolated_document_ids.add(document_id)
                selected_devices.add(command[-1])
            self.assertEqual(isolated_document_ids, {"first", "second"})
            self.assertEqual(selected_devices, {"PAPER_PRO_MOVE", "PAPER_PURE"})

    def test_device_settings_accept_document_overrides_and_validate_profiles(self):
        """Use explicit profiles for mixed-device accounts without guessing IDs."""
        empty_default, empty_mapping = _remarkable_device_settings(
            {"REMARKABLE_DEFAULT_DEVICE": "", "REMARKABLE_DEVICE_MAP": ""}
        )
        default, mapping = _remarkable_device_settings(
            {
                "REMARKABLE_DEFAULT_DEVICE": "Paper Pro",
                "REMARKABLE_DEVICE_MAP": '{"move-id": "Paper Pro Move", '
                '"pure-id": "Paper Pure"}',
            }
        )

        self.assertEqual(empty_default, "PAPER_PRO")
        self.assertEqual(empty_mapping, {})
        self.assertEqual(default, "PAPER_PRO")
        self.assertEqual(
            mapping,
            {"move-id": "PAPER_PRO_MOVE", "pure-id": "PAPER_PURE"},
        )
        with self.assertRaisesRegex(WorkflowConfigurationError, "JSON object"):
            _remarkable_device_settings({"REMARKABLE_DEVICE_MAP": "not-json"})
        with self.assertRaisesRegex(WorkflowConfigurationError, "Unsupported reMarkable"):
            _remarkable_device_settings(
                {"REMARKABLE_DEFAULT_DEVICE": "unknown tablet"}
            )

    def test_remarks_build_uses_bundled_fontconfig_with_a_writable_cache(self):
        """Avoid missing system fontconfig and let fontconfig cache its bundled fonts."""
        with tempfile.TemporaryDirectory() as temporary:
            source_directory = Path(temporary)
            flake = source_directory / "flake.nix"
            flake.write_text(
                '''        dockerBinary = pkgs.dockerTools.buildImage {
          name = "remarks-bin";
          config = {
            Entrypoint = [ "${remarksBin}/bin/remarks" ];
          };
        };
''',
                encoding="utf-8",
            )

            _configure_remarks_fontconfig(source_directory)
            configured_flake = flake.read_text(encoding="utf-8")
            _configure_remarks_fontconfig(source_directory)

        self.assertIn("pkgs.makeFontsConf", configured_flake)
        self.assertIn(
            "${pythonSet.rmc}/${python.sitePackages}/rmc/assets/fonts",
            configured_flake,
        )
        self.assertIn('FONTCONFIG_FILE=${remarksFontconfig}', configured_flake)
        self.assertEqual(configured_flake.count("FONTCONFIG_FILE="), 1)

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
            root = Path(temporary)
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
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._reset_directory"),
                patch("scripts.run_pipeline._render_remarks"),
                patch("scripts.run_pipeline._run_script") as run_script,
            ):
                process_and_publish()

            calls = [call.args for call in run_script.call_args_list]
            transcription = next(call for call in calls if call[0] == "transcribe_pdfs.py")
            publications = [call for call in calls if call[0] == "publish_outputs.py"]

        self.assertIn("--skip-google-drive", transcription)
        self.assertNotIn("--skip-remarkable", transcription)
        self.assertEqual(
            publications[0],
            ("publish_outputs.py", "--only", "reMarkable", "--only", "Markdown"),
        )
        self.assertEqual(
            publications[-1],
            (
                "publish_outputs.py",
                "--only",
                "Raw",
                "--only",
                "reMarkable",
                "--only",
                "Markdown",
            ),
        )

    def test_google_drive_change_skips_remarkable_and_limits_publication(self):
        """Process Drive PDFs alone after sync has already saved their source archive."""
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
            (
                "publish_outputs.py",
                "--only",
                "Boox",
                "--only",
                "Markdown",
            ),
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
        """Persist newly downloaded source data before expensive processing starts."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "false",
                        "GOOGLE_DRIVE_ENABLED": "true",
                        "OUTPUT_GITHUB_REPOSITORY": "private-owner/private-writings",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch(
                    "scripts.run_pipeline._run_script",
                    side_effect=[
                        "",
                        "Synced 2 latest Google Drive PDF(s).\n"
                        "GOOGLE_DRIVE_SOURCE_CHANGED=true",
                        "",
                    ],
                ) as run_script,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            self.assertEqual(
                run_script.call_args_list[0].args,
                ("publish_outputs.py", "--restore"),
            )
            self.assertEqual(run_script.call_args_list[1].args, ("sync_google_drive.py",))
            self.assertTrue(run_script.call_args_list[1].kwargs["capture_output"])
            self.assertEqual(
                run_script.call_args_list[2].args,
                (
                    "publish_outputs.py",
                    "--only",
                    "GoogleDrive",
                    "--only",
                    "Markdown",
                    "--github-only",
                ),
            )
            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(state["_pending_sources"], ["Google Drive"])
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_sync_rebuilds_an_old_render_version_without_source_changes(self):
        """Refresh rendered output once when the rendering/Markdown format changes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            markdown = root / "Markdown"
            markdown.mkdir()
            (markdown / ".transcription-state.json").write_text(
                json.dumps({"_rendered_sources": ["reMarkable"]}),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._run_script"),
                patch("scripts.run_pipeline._prepare_rmapi", return_value=(Path("rmapi"), Path("config"))),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": True,
                "REMARKABLE_RENDER_REQUIRED": True,
                "GOOGLE_DRIVE_SOURCE_CHANGED": False,
            }
        )

    def test_render_publishes_checkpoint_to_configured_github_output(self):
        """Save reMarkable PDFs and the render marker before the Gemini stage."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.dict(
                    "os.environ",
                    {
                        "RUNNER_TEMP": temporary,
                        "REMARKABLE_ENABLED": "true",
                        "REMARKABLE_SOURCE_CHANGED": "true",
                        "REMARKABLE_RENDER_REQUIRED": "true",
                        "REMARKABLE_TOKEN_JSON": "obsolete-plugin-token",
                        "OUTPUT_GITHUB_REPOSITORY": "private-owner/private-writings",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._reset_directory"),
                patch("scripts.run_pipeline._render_remarks") as render_remarks,
                patch("scripts.run_pipeline._run_script") as run_script,
            ):
                render_changed_sources()
                render_remarks.assert_called_once()
                self.assertEqual(
                    run_script.call_args_list[-1].args,
                    (
                        "publish_outputs.py",
                        "--only",
                        "reMarkable",
                        "--only",
                        "Markdown",
                        "--github-only",
                    ),
                )
                state = json.loads(
                    (root / "Markdown" / ".transcription-state.json").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertIn("reMarkable", state["_rendered_sources"])
                self.assertEqual(
                    state[REMARKABLE_RENDER_VERSION_KEY], REMARKABLE_RENDER_VERSION
                )

    def test_transcription_failure_checkpoints_markdown_to_github(self):
        """Publish saved Gemini page progress before propagating a failed stage."""
        def run_script(script, *_arguments, **_kwargs):
            if script == "transcribe_pdfs.py":
                raise subprocess.CalledProcessError(1, [script])
            return ""

        with (
            patch.dict(
                "os.environ",
                {
                    "RUNNER_TEMP": tempfile.gettempdir(),
                    "REMARKABLE_ENABLED": "true",
                    "REMARKABLE_SOURCE_CHANGED": "true",
                    "GOOGLE_DRIVE_ENABLED": "false",
                    "GOOGLE_DRIVE_SOURCE_CHANGED": "false",
                    "OUTPUT_GITHUB_REPOSITORY": "private-owner/private-writings",
                },
                clear=True,
            ),
            patch("scripts.run_pipeline._run_script", side_effect=run_script),
            patch("scripts.run_pipeline._publish_checkpoint") as publish_checkpoint,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            transcribe_changed_sources()

        publish_checkpoint.assert_called_once_with("--only", "Markdown")

    def test_sync_retries_a_persisted_pending_source_even_when_unchanged(self):
        """Do not lose work after source snapshots were published but Gemini failed."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_directory = root / "Markdown"
            state_directory.mkdir()
            (state_directory / ".transcription-state.json").write_text(
                json.dumps({"_pending_sources": ["Google Drive"]}),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "false",
                        "GOOGLE_DRIVE_ENABLED": "true",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch(
                    "scripts.run_pipeline._run_script",
                    side_effect=[
                        "",
                        "Synced 2 latest Google Drive PDF(s).\n"
                        "GOOGLE_DRIVE_SOURCE_CHANGED=false",
                    ],
                ) as run_script,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        self.assertEqual(len(run_script.call_args_list), 2)
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_new_remarkable_snapshot_is_checkpointed_and_requires_rendering(self):
        """Publish source data and invalidate any old PDFs as soon as raw data changes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_directory = root / "Markdown"
            state_directory.mkdir()
            (state_directory / ".transcription-state.json").write_text(
                json.dumps({"_rendered_sources": ["reMarkable"]}),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._prepare_rmapi", return_value=("rmapi", root / "config")),
                patch("scripts.run_pipeline._sync_remarkable", return_value=True),
                patch("scripts.run_pipeline._run_script", side_effect=["", "", ""]) as run_script,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            self.assertEqual(
                run_script.call_args_list[1].args,
                (
                    "remarkable_source_hash.py",
                    "Raw/reMarkable",
                    "Raw/.remarkable-source-state.json",
                    "--update",
                ),
            )
            self.assertEqual(
                run_script.call_args_list[2].args,
                ("publish_outputs.py", "--only", "Raw", "--only", "Markdown"),
            )
            state = json.loads(
                (state_directory / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["_pending_sources"], ["reMarkable"])
            self.assertNotIn("_rendered_sources", state)
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": True,
                "REMARKABLE_RENDER_REQUIRED": True,
                "GOOGLE_DRIVE_SOURCE_CHANGED": False,
            }
        )

    def test_pending_remarkable_transcription_reuses_published_render(self):
        """Resume Gemini with persisted PDFs instead of rebuilding the Remarks image."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_directory = root / "Markdown"
            state_directory.mkdir()
            (state_directory / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "_pending_sources": ["reMarkable"],
                        "_rendered_sources": ["reMarkable"],
                        REMARKABLE_RENDER_VERSION_KEY: REMARKABLE_RENDER_VERSION,
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._prepare_rmapi", return_value=("rmapi", root / "config")),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._run_script", return_value="") as run_script,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            self.assertEqual(len(run_script.call_args_list), 1)
            self.assertEqual(run_script.call_args.args, ("publish_outputs.py", "--restore"))
            write_environment.assert_called_once_with(
                {
                    "REMARKABLE_SOURCE_CHANGED": True,
                    "REMARKABLE_RENDER_REQUIRED": False,
                    "GOOGLE_DRIVE_SOURCE_CHANGED": False,
                }
            )

            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "REMARKABLE_SOURCE_CHANGED": "true",
                        "REMARKABLE_RENDER_REQUIRED": "false",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline._run_script") as render_commands,
            ):
                render_changed_sources()
            render_commands.assert_not_called()

    def test_successful_render_is_published_before_gemini(self):
        """Persist rendered PDFs and their marker before a later Gemini-stage failure."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "REMARKABLE_SOURCE_CHANGED": "true",
                        "REMARKABLE_RENDER_REQUIRED": "true",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._runner_temp", return_value=root / "temp"),
                patch("scripts.run_pipeline._render_remarks") as render_remarks,
                patch("scripts.run_pipeline._run_script") as run_script,
            ):
                render_changed_sources()

            render_remarks.assert_called_once()
            self.assertEqual(
                run_script.call_args_list[-1].args,
                ("publish_outputs.py", "--only", "reMarkable", "--only", "Markdown"),
            )
            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["_rendered_sources"], ["reMarkable"])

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

    def test_remarkable_sync_reuses_restored_files_for_incremental_mget(self):
        """Give rmapi its prior snapshot so mget -i can skip unchanged exports."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "Raw" / "reMarkable"
            destination.mkdir(parents=True)
            existing_document = destination / "existing.rmdoc"
            existing_document.write_bytes(b"previously restored export")
            config_file = root / "rmapi-config"
            config_file.write_text("device token", encoding="utf-8")

            with (
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._run") as run_rmapi,
                patch("scripts.run_pipeline._run_script", return_value="false") as hash_source,
            ):
                changed = _sync_remarkable(Path("rmapi"), config_file)
                self.assertTrue(existing_document.is_file())

        self.assertFalse(changed)
        command = run_rmapi.call_args.args[0]
        self.assertIn("-ni", command)
        self.assertIn("-i", command)
        self.assertEqual(command[command.index("-o") + 1], str(destination))
        self.assertEqual(run_rmapi.call_args.kwargs["env"]["RMAPI_CONFIG"], str(config_file))
        hash_source.assert_called_once_with(
            "remarkable_source_hash.py",
            "Raw/reMarkable",
            "Raw/.remarkable-source-state.json",
            capture_output=True,
        )

    def test_failed_incremental_remarkable_sync_keeps_snapshot_for_retry(self):
        """Keep the old and any completed downloads in place when mget fails."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "Raw" / "reMarkable"
            destination.mkdir(parents=True)
            existing_document = destination / "existing.rmdoc"
            existing_document.write_bytes(b"previously restored export")
            failure = subprocess.CalledProcessError(1, ["rmapi", "mget"])

            with (
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._run", side_effect=failure),
                patch("scripts.run_pipeline._run_script") as hash_source,
                self.assertRaises(subprocess.CalledProcessError),
            ):
                _sync_remarkable(Path("rmapi"), root / "rmapi-config")
                self.assertTrue(existing_document.is_file())

        hash_source.assert_not_called()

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
        self.assertFalse(flags["GITHUB_OUTPUT_CONFIGURED"])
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
        self.assertTrue(flags["GITHUB_OUTPUT_CONFIGURED"])
        self.assertNotIn("REMARKABLE_TOKEN_CONFIGURED", flags)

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