"""Tests for workflow permissions and external archive publication configuration."""

import unittest
from pathlib import Path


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
        self.assertIn("GOOGLE_DRIVE_FOLDER_ID", workflow)
        self.assertIn("RMAPI_CONFIG_YAML", workflow)
        self.assertIn('cron: "*/30 * * * *"', workflow)
        self.assertIn("group: writings-sync", workflow)

    def test_nix_build_cache_runs_after_nix_setup_for_changed_remarkable_sources(self):
        """Reuse renderer build outputs across changed-note workflow runs."""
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
        render_notes = workflow.index("run: python scripts/run_pipeline.py render")
        transcribe_notes = workflow.index(
            "run: python scripts/run_pipeline.py transcribe"
        )
        publish_notes = workflow.index("run: python scripts/run_pipeline.py publish")

        self.assertLess(nix_setup, cache_setup)
        self.assertLess(cache_setup, render_notes)
        self.assertLess(render_notes, transcribe_notes)
        self.assertLess(transcribe_notes, publish_notes)
        self.assertIn(
            "if: env.REMARKABLE_RENDER_REQUIRED == 'true'\n"
            "        uses: DeterminateSystems/magic-nix-cache-action@",
            workflow,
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