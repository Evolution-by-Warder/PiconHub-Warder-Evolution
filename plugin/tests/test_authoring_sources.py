"""Historical working tools must not confuse sparse fixtures with a source collection."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from warder_authoring_sources import resolve_source_root


class AuthoringSourceTests(unittest.TestCase):
    def test_explicit_source_overrides_environment(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "private" / "main"
            (source / "picons" / "13.0e").mkdir(parents=True)
            with patch.dict(os.environ, {"WARDER_PICON_SOURCE_ROOT": str(Path(work) / "wrong")}):
                self.assertEqual(resolve_source_root(work, source), source.resolve())

    def test_falls_back_to_workspace_when_it_has_sources(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "picons" / "13.0e").mkdir(parents=True)
            with patch.dict(os.environ, clear=True):
                self.assertEqual(resolve_source_root(root), root.resolve())

    def test_rejects_partial_and_missing_sources(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "picons" / "DAB").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "private checkout"):
                resolve_source_root(root, root)
            (root / "picons" / "13.0e").mkdir()
            with self.assertRaisesRegex(ValueError, "private checkout"):
                resolve_source_root(root, root, default_minimum=8)
