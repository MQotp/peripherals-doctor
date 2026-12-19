"""Entry point for PyInstaller builds (a package's __main__ cannot be frozen directly)."""
import sys

from peripherals_doctor.cli import main

if __name__ == "__main__":
    sys.exit(main())
