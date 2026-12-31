"""Exercise the lazy-loaded popup with real Omarchy controls and isolated config."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class TestPanel(unittest.TestCase):
    def test_lazy_popup(self) -> None:
        shell = Path(os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy") / "shell"
        if not shell.is_dir() or not shutil.which("quickshell"):
            return  # Non-Omarchy hosts run the model tests.
        source = Path(__file__).resolve()
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            for name in ("Commons", "Ui", "services"):
                (work / name).symlink_to(shell / name)
            (work / "plugin").symlink_to(source.parents[1])
            shutil.copy(source.with_name("panel.qml"), work / "shell.qml")
            env = dict(os.environ, OMARCHY_PATH=str(shell.parent), XDG_CONFIG_HOME=td,
                       XDG_RUNTIME_DIR=td, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
            result = subprocess.run(
                ["quickshell", "-p", td, "--no-color"], env=env, capture_output=True, text=True, timeout=15
            )
            log = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, log)
            self.assertIn("PANEL_OK", log)
            self.assertNotRegex(log, r"TypeError|ReferenceError|Binding loop|Unable to assign")
