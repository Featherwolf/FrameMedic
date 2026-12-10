"""PyInstaller entry point (a plain script, so the package's relative imports work)."""
import sys

from framemedic.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
