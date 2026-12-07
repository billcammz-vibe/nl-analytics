"""Make the repo root importable so tests can `import core.*` regardless of
the directory pytest is invoked from."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
