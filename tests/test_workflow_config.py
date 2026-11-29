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
        self.assertIn("scripts/run_pipeline.py process", workflow)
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
        process_notes = workflow.index("run: python scripts/run_pipeline.py process")

        self.assertLess(nix_setup, cache_setup)
        self.assertLess(cache_setup, process_notes)
        self.assertIn(
            "if: env.REMARKABLE_SOURCE_CHANGED == 'true'\n"
            "        uses: DeterminateSystems/magic-nix-cache-action@",
            workflow,
        )


if __name__ == "__main__":
    unittest.main()