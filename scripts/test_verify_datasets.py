import hashlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError


spec = importlib.util.spec_from_file_location(
    "verify_datasets", Path(__file__).with_name("verify-datasets.py")
)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


class VerifyDatasetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.sources = root / "sources"
        self.sources.mkdir()
        self.destination = root / "downloaded"
        self.query = self.sources / "players.sql"
        self.original = f"SELECT * FROM read_parquet('{verify.CDN}players.parquet') WHERE game_id = 7"
        self.query.write_text(self.original)
        self.payload = {
            "dataset_freshness": {
                "version": 1,
                "files": {"players.parquet": hashlib.sha256(b"fresh").hexdigest()},
            }
        }

    def test_verifies_bytes_then_rewrites_source_for_local_build(self):
        with patch.object(verify, "urlopen", side_effect=[io.BytesIO(b"stale"), io.BytesIO(b"fresh")]), \
             patch.object(verify.time, "sleep") as sleep:
            verify.verify_sources(self.payload, self.sources, self.destination)
        sleep.assert_called_once_with(15)
        self.assertEqual((self.destination / "players.parquet").read_bytes(), b"fresh")
        self.assertEqual(
            self.query.read_text(),
            f"SELECT * FROM read_parquet('{self.destination / 'players.parquet'}') WHERE game_id = 7"
        )

    def test_all_required_files_must_match_before_rewriting(self):
        second = self.sources / "teams.sql"
        second.write_text(f"SELECT * FROM read_parquet('{verify.CDN}teams.parquet')")
        self.payload["dataset_freshness"]["files"]["teams.parquet"] = hashlib.sha256(b"team").hexdigest()
        with patch.object(verify, "urlopen", side_effect=[
                io.BytesIO(b"fresh"), io.BytesIO(b"stale")
             ]), patch.object(verify.time, "monotonic", side_effect=[0, 0, 0, 0, 0, 600]):
            with self.assertRaisesRegex(TimeoutError, "teams.parquet"):
                verify.verify_sources(self.payload, self.sources, self.destination)
        self.assertEqual(self.query.read_text(), self.original)
        self.assertIn(verify.CDN, second.read_text())

    def test_missing_dataset_and_invalid_hash_fail_closed(self):
        self.payload["dataset_freshness"]["files"] = {}
        with self.assertRaisesRegex(ValueError, "no files"):
            verify.verify_sources(self.payload, self.sources, self.destination)
        self.payload["dataset_freshness"]["files"] = {"other.parquet": "a" * 64}
        with self.assertRaisesRegex(ValueError, "Missing generated datasets"):
            verify.verify_sources(self.payload, self.sources, self.destination)
        self.payload["dataset_freshness"]["files"] = {"players.parquet": "invalid"}
        with self.assertRaisesRegex(ValueError, "Invalid dataset hash"):
            verify.verify_sources(self.payload, self.sources, self.destination)

    def test_authentication_errors_are_not_retried(self):
        error = HTTPError(verify.CDN, 403, "Forbidden", {}, None)
        with patch.object(verify, "urlopen", side_effect=error), \
             patch.object(verify.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                verify.verify_sources(self.payload, self.sources, self.destination)
        sleep.assert_not_called()

    def test_legacy_dispatch_does_not_change_sources(self):
        with patch.object(verify, "urlopen") as request:
            verify.verify_sources({}, self.sources, self.destination)
        request.assert_not_called()
        self.assertEqual(self.query.read_text(), self.original)


if __name__ == "__main__":
    unittest.main()
