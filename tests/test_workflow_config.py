"""Tests for workflow permissions and external archive publication configuration."""

import unittest
from pathlib import Path

import yaml


class WorkflowConfigurationTests(unittest.TestCase):
    """Verify the workflow keeps note data out of repository commits."""

    def test_workflow_does_not_store_or_commit_processed_data_in_repository(self):
        """Require read-only repository access and configured external sync stages."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")

        self.assertIn("name: writings-sync", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("id-token: write", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("git add", workflow)
        self.assertNotIn("git push", workflow)
        self.assertNotIn("run: |", workflow)
        self.assertIn("scripts/run_pipeline.py validate", workflow)
        self.assertIn("scripts/run_pipeline.py sync", workflow)
        self.assertIn("scripts/run_pipeline.py render", workflow)
        self.assertIn("scripts/run_pipeline.py transcribe", workflow)
        self.assertIn("scripts/run_pipeline.py publish", workflow)
        self.assertNotIn("scripts/run_pipeline.py process", workflow)
        self.assertNotIn("REMARKABLE_TOKEN_JSON", workflow)
        self.assertNotIn("setup-node", workflow)
        self.assertIn("REMARKABLE_DEVICE_MAP", workflow)
        self.assertIn("REMARKABLE_DEFAULT_DEVICE", workflow)
        self.assertIn(
            "GEMINI_MIN_REQUEST_INTERVAL_SECONDS: "
            "${{ vars.GEMINI_MIN_REQUEST_INTERVAL_SECONDS }}",
            workflow,
        )
        self.assertIn("OUTPUT_GITHUB_REPOSITORY", workflow)
        self.assertIn("OUTPUT_GITHUB_TOKEN", workflow)
        self.assertIn("RCLONE_CONFIGURED", workflow)
        self.assertIn("GITHUB_OUTPUT_CONFIGURED", workflow)
        self.assertIn("GOOGLE_DRIVE_FOLDER_ID", workflow)
        self.assertIn("RMAPI_CONFIG_YAML", workflow)
        self.assertIn('cron: "11,41 * * * *"', workflow)
        self.assertIn("timeout-minutes: 25", workflow)
        self.assertIn("group: writings-sync", workflow)

    def test_workflow_file_is_valid_yaml(self):
        """Catch syntax mistakes before GitHub Actions tries to load the workflow."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")

        yaml.safe_load(workflow)

    def test_remarks_image_cache_skips_nix_on_cache_hit_and_saves_after_build(self):
        """Reuse the built renderer image and skip Nix setup when cached."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")

        nix_setup = workflow.index(
            "uses: DeterminateSystems/nix-installer-action@v23"
        )
        cache_setup = workflow.index(
            "uses: DeterminateSystems/magic-nix-cache-action@"
        )
        image_restore = workflow.index("uses: actions/cache/restore@v4")
        image_save = workflow.index("uses: actions/cache/save@v4")
        render_notes = workflow.index("run: python scripts/run_pipeline.py render")
        transcribe_notes = workflow.index(
            "run: python scripts/run_pipeline.py transcribe"
        )
        publish_notes = workflow.index("run: python scripts/run_pipeline.py publish")
        image_restore_step = workflow.split(
            "      - name: Restore Remarks Docker image", maxsplit=1
        )[1].split("      - name:", maxsplit=1)[0]
        nix_setup_step = workflow.split(
            "      - name: Set up Nix for Remarks", maxsplit=1
        )[1].split("      - name:", maxsplit=1)[0]
        nix_cache_step = workflow.split(
            "      - name: Cache Nix build outputs", maxsplit=1
        )[1].split("      - name:", maxsplit=1)[0]

        self.assertLess(image_restore, nix_setup)
        self.assertLess(nix_setup, cache_setup)
        self.assertLess(cache_setup, render_notes)
        self.assertLess(render_notes, image_save)
        self.assertLess(image_save, transcribe_notes)
        self.assertLess(transcribe_notes, publish_notes)
        self.assertEqual(
            workflow.count("${{ runner.temp }}/remarks-image.tar"), 2
        )
        stable_cache_key = (
            "remarks-image-${{ runner.os }}-${{ runner.arch }}-"
            "2b0caff897bb0d6dda57f6dc1b0e2fb08f73f051-"
            "78cc855faf4382e44b781c23bf9f456b924ef0e2-fontconfig-v1"
        )
        self.assertEqual(workflow.count(stable_cache_key), 2)
        self.assertNotIn("hashFiles('scripts/run_pipeline.py')", workflow)
        self.assertIn(
            "if: always() && env.REMARKS_IMAGE_CACHE_READY == 'true' && "
            "steps.remarks-image-cache.outputs.cache-hit != 'true'",
            workflow,
        )
        self.assertIn("if: env.REMARKABLE_RENDER_REQUIRED == 'true'", image_restore_step)
        self.assertIn("uses: actions/cache/restore@v4", image_restore_step)
        self.assertIn("continue-on-error: true", image_restore_step)
        self.assertIn(
            "steps.remarks-image-cache.outputs.cache-hit != 'true'",
            nix_setup_step,
        )
        self.assertIn(
            "steps.remarks-image-cache.outputs.cache-hit != 'true'",
            nix_cache_step,
        )

    def test_rmapi_binary_is_cached_and_go_is_only_installed_on_cache_miss(self):
        """Reuse rmapi across scheduled runs instead of compiling it every time."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")

        rmapi_cache = workflow.index("id: rmapi-cache")
        go_setup = workflow.index("name: Set up Go for rmapi")
        source_sync = workflow.index("run: python scripts/run_pipeline.py sync")

        self.assertLess(rmapi_cache, go_setup)
        self.assertLess(go_setup, source_sync)
        self.assertIn("path: ${{ runner.temp }}/rmapi", workflow)
        self.assertIn("steps.rmapi-cache.outputs.cache-hit != 'true'", workflow)
        self.assertIn("FORCE_OUTPUT_PUBLISH", workflow)

    def test_scheduled_github_noop_skips_rclone_install(self):
        """Avoid apt package setup unless cloud bootstrap or publication needs it."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")
        install_steps = [
            step
            for step in workflow.split("      - name: ")[1:]
            if step.startswith("Install rclone")
        ]

        self.assertEqual(len(install_steps), 2)
        self.assertIn("github.event_name == 'workflow_dispatch'", install_steps[0])
        self.assertIn("GITHUB_OUTPUT_CONFIGURED != 'true'", install_steps[0])
        self.assertIn("github.event_name != 'workflow_dispatch'", install_steps[1])
        self.assertIn("REMARKABLE_SOURCE_CHANGED == 'true'", install_steps[1])
        self.assertIn("GOOGLE_DRIVE_SOURCE_CHANGED == 'true'", install_steps[1])

    def test_render_stage_has_credentials_to_publish_its_checkpoint(self):
        """Keep the early render checkpoint connected to configured output targets."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")
        render_step = workflow.split(
            "      - name: Render changed reMarkable documents", maxsplit=1
        )[1].split("      - name:", maxsplit=1)[0]

        for secret in (
            "RCLONE_CONFIG_CONTENT",
            "OUTPUT_GOOGLE_DRIVE_REMOTE",
            "OUTPUT_ONEDRIVE_REMOTE",
            "OUTPUT_GITHUB_REPOSITORY",
            "OUTPUT_GITHUB_TOKEN",
        ):
            self.assertIn(f"{secret}: ${{{{ secrets.{secret} }}}}", render_step)

    def test_transcription_stage_has_credentials_to_checkpoint_partial_gemini_output(self):
        """Keep failure recovery connected to the primary GitHub archive."""
        workflow = (
            Path(__file__).parents[1]
            / ".github"
            / "workflows"
            / "writings-sync.yml"
        ).read_text(encoding="utf-8")
        transcription_step = workflow.split(
            "      - name: Transcribe changed documents with Gemini", maxsplit=1
        )[1].split("      - name:", maxsplit=1)[0]

        for secret in ("OUTPUT_GITHUB_REPOSITORY", "OUTPUT_GITHUB_TOKEN"):
            self.assertIn(f"{secret}: ${{{{ secrets.{secret} }}}}", transcription_step)


if __name__ == "__main__":
    unittest.main()
