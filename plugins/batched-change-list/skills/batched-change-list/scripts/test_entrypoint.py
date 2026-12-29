import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
PLUGIN = SKILL_DIR.parents[1]
BCL = PLUGIN / "bin/bcl"


class EntrypointDiscoverabilityTests(unittest.TestCase):
    def test_docs_name_plugin_bin_when_bcl_is_not_on_path(self):
        docs = (
            PLUGIN / "AGENTS.md",
            PLUGIN / "README.md",
            SKILL_DIR / "SKILL.md",
        )
        for path in docs:
            text = path.read_text(encoding="utf-8")
            self.assertIn("bin/bcl", text, path.name)
            self.assertIn("not on PATH", text, path.name)

    def test_missing_data_file_prints_adopt_guidance_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing-tracker.json"
            env = {
                **os.environ,
                "BCL_STATE_DIR": str(root / "state"),
                "BCL_SYNC_NETWORK": "0",
            }
            for stage in ("status", "adopt"):
                result = subprocess.run(
                    [sys.executable, str(BCL), "--data", str(missing), stage],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                combined = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, combined)
                self.assertNotIn("Traceback", combined)
                self.assertNotIn("FileNotFoundError", combined)
                self.assertIn("adopt", combined.lower())
                self.assertIn("not found", combined.lower())


if __name__ == "__main__":
    unittest.main()
