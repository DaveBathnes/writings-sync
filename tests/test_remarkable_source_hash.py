"""Tests for change detection in the reMarkable raw source archive."""

import tempfile
import unittest
from pathlib import Path

from scripts.remarkable_source_hash import (
    save_source_fingerprint,
    source_has_changed,
)


class RemarkableSourceHashTests(unittest.TestCase):
    """Verify source fingerprints remain stable and detect content updates."""

    def test_fingerprint_detects_changes_after_successful_processing(self):
        """Report unchanged after saving state, then detect modified source bytes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Raw" / "reMarkable"
            source.mkdir(parents=True)
            source_file = source / "notebook.rm"
            source_file.write_bytes(b"first version")
            state = root / "Raw" / ".remarkable-source-state.json"

            self.assertTrue(source_has_changed(source, state))
            save_source_fingerprint(source, state)
            self.assertFalse(source_has_changed(source, state))

            source_file.write_bytes(b"updated version")
            self.assertTrue(source_has_changed(source, state))


if __name__ == "__main__":
    unittest.main()