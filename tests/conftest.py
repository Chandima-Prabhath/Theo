import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os

os.environ.setdefault("PACER_DB_PATH", "")  # tests never write pacer_state.db into the working directory
