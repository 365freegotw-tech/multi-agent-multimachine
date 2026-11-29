"""Entry point for `python -m amm`."""

from __future__ import annotations

import sys

from amm.cli import main

if __name__ == "__main__":
    sys.exit(main())
