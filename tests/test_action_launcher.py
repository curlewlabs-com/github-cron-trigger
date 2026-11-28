"""Verify the action interpreter's dependency boundary with an installed copy."""

import os
import shutil
import subprocess
import tempfile
import unittest
import venv
from pathlib import Path

import gh_transient

LAUNCHER = Path(__file__).resolve().parents[1] / "lib/run-package.sh"
SITE_MARKER = "site customization ran"


class ActionLauncherTest(unittest.TestCase):
    def test_installed_packages_cannot_supply_the_action_dependency(self) -> None:
        # Use a real interpreter with a discoverable installed package and a
        # site hook, so success requires isolating startup as well as imports.
        assert gh_transient.__file__ is not None
        package = Path(gh_transient.__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            venv.create(directory, symlinks=True, with_pip=False)
            bin_dir = Path(directory) / "bin"
            environment = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            }
            interpreter = str(bin_dir / "python3")
            site = Path(
                subprocess.check_output(
                    [
                        interpreter,
                        "-I",
                        "-c",
                        "import sysconfig; print(sysconfig.get_path('purelib'))",
                    ],
                    text=True,
                ).strip()
            )
            shutil.copytree(package, site / package.name)
            (site / "launcher-test.pth").write_text(
                f"import sys; print({SITE_MARKER!r}, file=sys.stderr)\n",
                encoding="utf-8",
            )
            installed = subprocess.run(
                [
                    interpreter,
                    "-I",
                    "-c",
                    "import gh_transient; print(gh_transient.__file__)",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                Path(installed.stdout.strip()).resolve(),
                (site / package.name / "__init__.py").resolve(),
            )
            self.assertIn(SITE_MARKER, installed.stderr)

            missing = subprocess.run(
                [str(LAUNCHER), directory, "--help"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(missing.returncode, 1)
            self.assertIn(
                "expected gh-transient source from the setup step", missing.stderr
            )
            self.assertNotIn(SITE_MARKER, missing.stderr)

            bundled = subprocess.run(
                [str(LAUNCHER), str(package.parent), "--help"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bundled.returncode, 0, bundled.stderr)
            self.assertIn("usage: github-cron-trigger", bundled.stdout)
            self.assertNotIn(SITE_MARKER, bundled.stderr)
