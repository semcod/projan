"""Exercise the installed CLI without writing into the caller's checkout."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CLITests(unittest.TestCase):
    def test_scope_defaults_to_current_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "example.py").write_text("def example():\n    return 1\n")
            completed = subprocess.run(
                [sys.executable, "-m", "project_analysis", "--scope-only"],
                cwd=root, text=True, capture_output=True, timeout=90,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue((root / "project/source-selection-preview.json").is_file())


if __name__ == "__main__":
    unittest.main()