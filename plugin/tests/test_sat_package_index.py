import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "sat_source_watch", Path(__file__).resolve().parents[1] / "tools/sat_source_watch.py"
)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def index(version="2026-12-01"):
    return (
        "Package: sample\nArchitecture: all\nVersion: "+version+
        "\nFilename: sample.ipk\nSize: 1\nMD5Sum: "+("a"*32)+"\n"
    ).encode()


class PackageIndexTest(unittest.TestCase):
    def scan(self, current):
        source = {"id": "test", "kind": "package-index", "repo": "oe-alliance/picons-feed",
                  "branch": "gh-pages", "role": "metadata", "source_group": "picons"}
        old_sha, new_sha = "1" * 40, "2" * 40
        return watch.scan({"sources": [source]}, {"sources": {"test": {"head_sha": old_sha}}},
                          fetch_head=lambda *_: new_sha,
                          fetch_compare=lambda *_: self.fail("Git ancestry required unexpectedly"),
                          fetch_package_index=lambda repo, sha: index() if sha == old_sha else current)

    def test_change_without_common_ancestor(self):
        row = self.scan(index("2026-12-02"))["sources"][0]
        self.assertEqual(row["status"], "CHANGED_REVIEW_REQUIRED")
        self.assertEqual(row["package_changes"][0]["fields"], {"Version": ["2026-12-01", "2026-12-02"]})

    def test_new_git_revision_same_package_content(self):
        self.assertEqual(self.scan(index()+b"\n")["sources"][0]["status"], "UNCHANGED_SKIP")

    def test_partial_content_blocks_advance(self):
        result = self.scan(index()+b"\nPackage: broken")
        self.assertEqual(result["sources"][0]["status"], "SOURCE_ERROR_NO_ADVANCE")
        self.assertFalse(result["safe_to_advance_after_explicit_review"])
