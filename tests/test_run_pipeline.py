"""Tests for workflow configuration validation, incremental rendering, and phases."""

import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts.integrations.remarkable import render_incremental
from scripts.run_pipeline import (
    REMARKABLE_RENDER_VERSION,
    REMARKABLE_RENDER_VERSION_KEY,
    REMARKS_NIXPKGS_REVISION,
    REMARKS_REVISION,
    RMAPI_REVISION,
    WorkflowConfigurationError,
    _configure_remarks_fontconfig,
    _prepare_rmapi,
    _remarkable_device_settings,
    _render_remarks,
    _sync_remarkable,
    process_and_publish,
    render_changed_sources,
    sync_sources,
    transcribe_changed_sources,
    validate_configuration,
)


class PipelineConfigurationTests(unittest.TestCase):
    """Check valid source/output combinations, incremental rendering, and phase routing."""

    def test_remarks_revision_uses_the_latest_upstream_commit(self):
        """Pin the latest reviewed Remarks commit with current-format support."""
        self.assertEqual(
            REMARKS_REVISION,
            "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051",
        )

    def test_remarks_runs_the_image_tag_reported_by_docker_load_in_single_batch(self):
        """Use Nix's generated local image tag and batch manifest in one container."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.metadata").write_text("{}", encoding="utf-8")
            output_directory = runner_temp / "remarks-output"
            loaded_image = "remarks-bin:jia2b0c8dl2jlvi5q85yw84a0"
            captured_jobs = []

            def run(command, **kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout=f"Loaded image: {loaded_image}\n", stderr=""
                    )
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout='["/nix/store/test-remarks-env/bin/remarks"]',
                        stderr="",
                    )
                if command[:2] == ["docker", "run"]:
                    in_mount = next(
                        value.removesuffix(":/in:ro")
                        for value in command
                        if value.endswith(":/in:ro")
                    )
                    captured_jobs.extend(
                        json.loads((Path(in_mount) / "batch.json").read_text(encoding="utf-8"))
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
                patch("scripts.run_pipeline._configure_remarks_fontconfig"),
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
            self.assertEqual(
                docker_run[image_index + 1 :],
                ["/remarks_renderer.py", "--batch", "/in/batch.json"],
            )
            self.assertEqual(
                captured_jobs,
                [
                    {
                        "input_dir": "/in/note",
                        "output_dir": "/out/Work/Projects",
                        "device": "PAPER_PRO",
                    }
                ],
            )
            self.assertEqual(
                docker_run[docker_run.index("--entrypoint") + 1],
                "/nix/store/test-remarks-env/bin/python",
            )
            self.assertIn("XDG_CACHE_HOME=/tmp/.cache", docker_run)
            self.assertIn(str(runner_temp / "remarks-image.tar"), docker_save.args[0])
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
            (input_directory / "note.metadata").write_text("{}", encoding="utf-8")
            output_directory = runner_temp / "remarks-output"
            image_archive = runner_temp / "remarks-image.tar"
            image_archive.write_bytes(b"cached docker image")
            cached_image = "remarks-bin:cached"

            def run(command, **_kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout=f"Loaded image: {cached_image}\n", stderr=""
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

    def test_remarks_stages_multiple_documents_isolated_inside_one_container_run(self):
        """Stage each document in its own directory while invoking Docker only once."""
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
                (page_directory / "page.rm").write_text("page data", encoding="utf-8")
            output_directory = runner_temp / "remarks-output"
            observed_isolated = {}
            observed_jobs = []

            def run(command, **_kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout="Loaded image: remarks-bin:current\n", stderr=""
                    )
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        stdout='["/nix/store/test-remarks-env/bin/remarks"]',
                        stderr="",
                    )
                if command[:2] == ["docker", "run"]:
                    in_mount = Path(
                        next(
                            value.removesuffix(":/in:ro")
                            for value in command
                            if value.endswith(":/in:ro")
                        )
                    )
                    observed_jobs.extend(
                        json.loads((in_mount / "batch.json").read_text(encoding="utf-8"))
                    )
                    for sub in ("first", "second"):
                        doc_dir = in_mount / sub
                        observed_isolated[sub] = (
                            [p.stem for p in doc_dir.glob("*.metadata")],
                            (doc_dir / sub / "page.rm").is_file(),
                        )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch("scripts.run_pipeline._runner_temp", return_value=runner_temp),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
                patch("scripts.run_pipeline._configure_remarks_fontconfig"),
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
            self.assertEqual(len(docker_runs), 1)
            self.assertEqual(observed_isolated["first"], (["first"], True))
            self.assertEqual(observed_isolated["second"], (["second"], True))
            self.assertEqual(
                {job["device"] for job in observed_jobs},
                {"PAPER_PRO_MOVE", "PAPER_PURE"},
            )

    def test_incremental_render_skips_unchanged_archives_and_cleans_moved_duplicates(self):
        """Render only changed .rmdoc files and replace old paths when a note moves."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runner_temp = root / "temp"
            runner_temp.mkdir()
            (runner_temp / "remarks-image.tar").write_bytes(b"cached")
            raw_rm = root / "Raw" / "reMarkable"

            def write_rmdoc(rel_path: str, doc_id: str, title: str, modified: int, body: str):
                archive = raw_rm / rel_path
                archive.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(
                        f"{doc_id}.metadata",
                        json.dumps({"lastModified": str(modified), "visibleName": title}),
                    )
                    zf.writestr(f"{doc_id}/p1.rm", body)

            write_rmdoc("Inbox/First.rmdoc", "doc-a", "First", 100, "v1")
            write_rmdoc("Work/Second.rmdoc", "doc-b", "Second", 100, "v1")

            batch_history = []

            def run(command, **_kwargs):
                if command[:2] == ["docker", "load"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout="Loaded image: remarks-bin:cached\n", stderr=""
                    )
                if command[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout='["/nix/bin/remarks"]', stderr=""
                    )
                if command[:2] == ["docker", "run"]:
                    in_mount = Path(
                        next(v.removesuffix(":/in:ro") for v in command if v.endswith(":/in:ro"))
                    )
                    out_mount = Path(
                        next(v.removesuffix(":/out") for v in command if v.endswith(":/out"))
                    )
                    jobs = json.loads((in_mount / "batch.json").read_text(encoding="utf-8"))
                    batch_history.append(jobs)
                    for job in jobs:
                        doc_id = job["input_dir"].removeprefix("/in/")
                        meta = json.loads(
                            (in_mount / doc_id / f"{doc_id}.metadata").read_text(encoding="utf-8")
                        )
                        rel_out = job["output_dir"].removeprefix("/out/")
                        target_dir = out_mount / rel_out
                        target_dir.mkdir(parents=True, exist_ok=True)
                        (target_dir / f"{meta['visibleName']} _remarks.pdf").write_bytes(
                            b"rendered pdf"
                        )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            # Run 1: both documents rendered in one container
            rendered_1 = render_incremental(root, runner_temp, {}, 2, run)
            self.assertEqual(rendered_1, 2)
            self.assertEqual(len(batch_history), 1)
            self.assertEqual(len(batch_history[0]), 2)
            self.assertTrue((root / "reMarkable" / "Inbox" / "First.pdf").is_file())
            self.assertTrue((root / "reMarkable" / "Work" / "Second.pdf").is_file())

            # Run 2: nothing changed -> zero Docker runs!
            rendered_2 = render_incremental(root, runner_temp, {}, 2, run)
            self.assertEqual(rendered_2, 0)
            self.assertEqual(len(batch_history), 1)

            # Run 3: doc-a is moved & renamed to Projects/Renamed.rmdoc (Inbox/First.rmdoc kept in Raw)
            write_rmdoc("Projects/Renamed.rmdoc", "doc-a", "Renamed", 200, "v2")
            rendered_3 = render_incremental(root, runner_temp, {}, 2, run)
            self.assertEqual(rendered_3, 1)
            self.assertEqual(len(batch_history), 2)
            # Only doc-a was staged and rendered; doc-b was reused!
            self.assertEqual([j["input_dir"] for j in batch_history[1]], ["/in/doc-a"])
            self.assertFalse((root / "reMarkable" / "Inbox" / "First.pdf").exists())
            self.assertTrue((root / "reMarkable" / "Projects" / "Renamed.pdf").is_file())
            self.assertTrue((root / "reMarkable" / "Work" / "Second.pdf").is_file())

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
        self.assertIn("FONTCONFIG_FILE=${remarksFontconfig}", configured_flake)
        self.assertEqual(configured_flake.count("FONTCONFIG_FILE="), 1)

    def test_remarks_rejects_input_without_root_level_metadata(self):
        """Fail before building Remarks if prepared files are not Xochitl-like."""
        with tempfile.TemporaryDirectory() as temporary:
            runner_temp = Path(temporary)
            input_directory = runner_temp / "remarks-input"
            input_directory.mkdir()
            (input_directory / "note.rmdoc").touch()

            with (
                patch("scripts.run_pipeline.REPOSITORY_ROOT", runner_temp),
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
            patch("scripts.run_pipeline._render_remarkable_incremental") as render_rm,
            patch("scripts.run_pipeline._transcribe_sources") as transcribe,
            patch("scripts.run_pipeline._publish_archive") as publish,
        ):
            process_and_publish()

        render_rm.assert_not_called()
        transcribe.assert_not_called()
        publish.assert_not_called()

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
                patch("scripts.run_pipeline._render_remarkable_incremental") as render_rm,
                patch("scripts.run_pipeline._transcribe_sources") as transcribe,
                patch("scripts.run_pipeline._publish_archive") as publish,
            ):
                process_and_publish()

        render_rm.assert_called_once()
        transcribe.assert_called_once_with(
            include_remarkable=True, include_google_drive=False
        )
        self.assertEqual(
            publish.call_args_list[0].kwargs["only"],
            (Path("reMarkable"), Path("Markdown")),
        )
        self.assertEqual(
            publish.call_args_list[-1].kwargs["only"],
            (Path("Raw"), Path("reMarkable"), Path("Markdown")),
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
                patch("scripts.run_pipeline._render_remarkable_incremental") as render_rm,
                patch("scripts.run_pipeline._transcribe_sources") as transcribe,
                patch("scripts.run_pipeline._publish_archive") as publish,
            ):
                process_and_publish()

        render_rm.assert_not_called()
        transcribe.assert_called_once_with(
            include_remarkable=False, include_google_drive=True
        )
        publish.assert_called_once()
        self.assertEqual(
            publish.call_args.kwargs["only"],
            (Path("Boox"), Path("Markdown")),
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
            patch("scripts.run_pipeline._publish_archive") as publish,
        ):
            process_and_publish()

        publish.assert_called_once()
        self.assertNotIn("only", publish.call_args.kwargs)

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
                patch("scripts.run_pipeline._restore_archive") as restore,
                patch("scripts.run_pipeline._sync_google_drive", return_value=True),
                patch("scripts.run_pipeline._publish_archive") as publish,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            restore.assert_called_once()
            publish.assert_called_once()
            self.assertEqual(
                publish.call_args.kwargs,
                {"only": (Path("GoogleDrive"), Path("Markdown")), "github_only": True},
            )
            state = json.loads(
                (root / "Markdown" / ".transcription-state.json").read_text(
                    encoding="utf-8"
                )
            )
            sync_log = (root / "Markdown" / ".sync.log").read_text(encoding="utf-8")

        self.assertEqual(state["_pending_sources"], ["Google Drive"])
        self.assertIn("Sync started:", sync_log)
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_sync_triggers_retroactive_markdown_upgrade_when_format_version_changes(self):
        """Re-run transcription offline when MARKDOWN_FORMAT_VERSION increases."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            markdown = root / "Markdown"
            markdown.mkdir()
            (markdown / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "_rendered_sources": ["reMarkable"],
                        REMARKABLE_RENDER_VERSION_KEY: REMARKABLE_RENDER_VERSION,
                        "Google Drive/Note.pdf": {"note_hash": "old", "complete": True},
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "true",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._restore_archive"),
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), Path("config")),
                ),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._sync_google_drive", return_value=False),
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": True,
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
                patch("scripts.run_pipeline._restore_archive"),
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), Path("config")),
                ),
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
                        "OUTPUT_GITHUB_REPOSITORY": "private-owner/private-writings",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._render_remarkable_incremental") as render_rm,
                patch("scripts.run_pipeline._publish_archive") as publish,
            ):
                render_changed_sources()
                render_rm.assert_called_once()
                publish.assert_called_once()
                self.assertEqual(
                    publish.call_args.kwargs,
                    {"only": (Path("reMarkable"), Path("Markdown")), "github_only": True},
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
            patch(
                "scripts.run_pipeline._transcribe_sources",
                side_effect=RuntimeError("Gemini failure"),
            ),
            patch("scripts.run_pipeline._publish_checkpoint") as publish_checkpoint,
            self.assertRaises(RuntimeError),
        ):
            transcribe_changed_sources()

        publish_checkpoint.assert_called_once_with("Markdown")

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
                patch("scripts.run_pipeline._restore_archive") as restore,
                patch("scripts.run_pipeline._sync_google_drive", return_value=False),
                patch("scripts.run_pipeline._publish_archive") as publish,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        restore.assert_called_once()
        publish.assert_not_called()
        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_sync_triggers_retroactive_markdown_upgrade_when_format_version_changes(self):
        """Re-run transcription offline when MARKDOWN_FORMAT_VERSION increases."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            markdown = root / "Markdown"
            markdown.mkdir()
            (markdown / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "_rendered_sources": ["reMarkable"],
                        REMARKABLE_RENDER_VERSION_KEY: REMARKABLE_RENDER_VERSION,
                        "Google Drive/Note.pdf": {"note_hash": "old", "complete": True},
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "true",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._restore_archive"),
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), Path("config")),
                ),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._sync_google_drive", return_value=False),
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": True,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_sync_detects_untranscribed_google_drive_pdfs_without_new_downloads(self):
        """Ensure existing Google Drive PDFs missing from state still trigger transcription."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            drive_dir = root / "GoogleDrive"
            drive_dir.mkdir()
            (drive_dir / "BooxNote.pdf").write_bytes(b"pdf")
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
                patch("scripts.run_pipeline._restore_archive"),
                patch("scripts.run_pipeline._sync_google_drive", return_value=False),
                patch("scripts.run_pipeline._publish_archive"),
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": False,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_sync_triggers_retroactive_markdown_upgrade_when_format_version_changes(self):
        """Re-run transcription offline when MARKDOWN_FORMAT_VERSION increases."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            markdown = root / "Markdown"
            markdown.mkdir()
            (markdown / ".transcription-state.json").write_text(
                json.dumps(
                    {
                        "_rendered_sources": ["reMarkable"],
                        REMARKABLE_RENDER_VERSION_KEY: REMARKABLE_RENDER_VERSION,
                        "Google Drive/Note.pdf": {"note_hash": "old", "complete": True},
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "REMARKABLE_ENABLED": "true",
                        "GOOGLE_DRIVE_ENABLED": "true",
                    },
                    clear=True,
                ),
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._restore_archive"),
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), Path("config")),
                ),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._sync_google_drive", return_value=False),
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

        write_environment.assert_called_once_with(
            {
                "REMARKABLE_SOURCE_CHANGED": True,
                "REMARKABLE_RENDER_REQUIRED": False,
                "GOOGLE_DRIVE_SOURCE_CHANGED": True,
            }
        )

    def test_new_remarkable_snapshot_is_checkpointed_and_requires_rendering(self):
        """Publish source data and invalidate render marker as soon as raw data changes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw_rm = root / "Raw" / "reMarkable"
            raw_rm.mkdir(parents=True)
            (raw_rm / "note.rmdoc").write_bytes(b"archive")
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
                patch("scripts.run_pipeline._restore_archive"),
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), root / "config"),
                ),
                patch("scripts.run_pipeline._sync_remarkable", return_value=True),
                patch("scripts.run_pipeline._publish_archive") as publish,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            self.assertTrue((root / "Raw" / ".remarkable-source-state.json").is_file())
            publish.assert_called_once()
            self.assertEqual(
                publish.call_args.kwargs,
                {"only": (Path("Raw"), Path("Markdown")), "github_only": False},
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
        """Resume Gemini with persisted PDFs instead of invoking the render stage."""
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
                patch("scripts.run_pipeline._restore_archive") as restore,
                patch(
                    "scripts.run_pipeline._prepare_rmapi",
                    return_value=(Path("rmapi"), root / "config"),
                ),
                patch("scripts.run_pipeline._sync_remarkable", return_value=False),
                patch("scripts.run_pipeline._publish_archive") as publish,
                patch("scripts.run_pipeline._write_github_environment") as write_environment,
            ):
                sync_sources()

            restore.assert_called_once()
            publish.assert_not_called()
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
                patch("scripts.run_pipeline._render_remarkable_incremental") as render_rm,
            ):
                render_changed_sources()
            render_rm.assert_not_called()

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
            from scripts.remarkable_source_hash import save_source_fingerprint

            save_source_fingerprint(
                destination, root / "Raw" / ".remarkable-source-state.json"
            )
            config_file = root / "rmapi-config"
            config_file.write_text("device token", encoding="utf-8")

            with (
                patch("scripts.run_pipeline.REPOSITORY_ROOT", root),
                patch("scripts.run_pipeline._run") as run_rmapi,
            ):
                changed = _sync_remarkable(Path("rmapi"), config_file)
                self.assertTrue(existing_document.is_file())

        self.assertFalse(changed)
        command = run_rmapi.call_args.args[0]
        self.assertIn("-ni", command)
        self.assertIn("-i", command)
        self.assertEqual(command[command.index("-o") + 1], str(destination))
        self.assertEqual(run_rmapi.call_args.kwargs["env"]["RMAPI_CONFIG"], str(config_file))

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
                self.assertRaises(subprocess.CalledProcessError),
            ):
                _sync_remarkable(Path("rmapi"), root / "rmapi-config")

            self.assertTrue(existing_document.is_file())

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
