#!/bin/sh
# Launch the action with the bundled packages. The job's checkout, Python
# environment and site startup can otherwise select a different module.
set -eu
src="$(dirname "$0")/../src"
exec python3 -I -S -c '
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

if sys.version_info < (3, 12):
    sys.exit("github-cron-trigger actions need Python 3.12 or newer")

src = sys.argv.pop(1)
dependency = Path(sys.argv.pop(1)) if len(sys.argv) > 1 else Path()
target = dependency / "gh_transient" / "__init__.py"
if not dependency.is_absolute() or not target.is_file():
    sys.exit("github-cron-trigger: expected gh-transient source from the setup step")

spec = spec_from_file_location("gh_transient", target)
if spec is None or spec.loader is None:
    sys.exit("github-cron-trigger: could not load gh-transient from the setup step")
module = module_from_spec(spec)
sys.modules[spec.name] = module
try:
    spec.loader.exec_module(module)
except (ImportError, OSError) as error:
    sys.exit(f"github-cron-trigger: could not import gh-transient from the setup step: {error}")

sys.path.append(src)
from github_cron_trigger.__main__ import main
sys.exit(main())
' "$src" "$@"
