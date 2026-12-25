"""A provider worker with the tape installed. Started in place of `python -m engine.plugin_worker`."""
import os
import sys
from pathlib import Path

sys.path[0] = os.environ["MOSSDL_PROOF_ENGINE"]
sys.path.append(str(Path(__file__).resolve().parent))

import tape  # noqa: E402

tape.install_from_env()
from engine.plugin_worker import main  # noqa: E402

raise SystemExit(main())
