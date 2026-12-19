"""Command line entry point. With no arguments the desktop window opens."""
from __future__ import annotations

import argparse
import sys

from . import __version__
from .models import Category, Health

# Exit codes: 0 all good, 3 warnings, 4 something is not working. (1 = the tool itself crashed.)
EXIT_WARNING, EXIT_FAILED = 3, 4

_COLORS = {Health.OK: "32", Health.WARNING: "33", Health.DEGRADED: "33", Health.FAILED: "31",
           Health.MISSING: "31", Health.DISABLED: "90", Health.UNKNOWN: "90"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="peripherals-doctor",
        description="Find, test and restart failing peripherals without rebooting.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--cli", action="store_true", help="run in the terminal instead of opening the window")
    p.add_argument("--repair", action="store_true", help="restart devices that fail (asks for admin rights)")
    p.add_argument("--report", metavar="FILE", help="save a report (.html or .json)")
    p.add_argument("--no-touch", action="store_true", help="skip the fingerprint touch test")
    p.add_argument("--touch-timeout", type=int, default=15, metavar="SEC")
    p.add_argument("--camera-test", action="store_true",
                   help="also switch each camera on for a moment to check it gives a picture (needs opencv)")
    p.add_argument("--no-camera", action="store_true", help=argparse.SUPPRESS)  # the default now
    p.add_argument("--deep", action="store_true", help="if a device still fails, reset its USB hub/port")
    p.add_argument("--include-disruptive", action="store_true",
                   help="also restart network and display adapters (connection/screen blinks)")
    p.add_argument("--force", nargs="+", default=[], metavar="CATEGORY",
                   choices=[c.value for c in Category], help="always restart these categories")
    p.add_argument("--no-updates", action="store_true", help="skip the driver/firmware update check")
    p.add_argument("--install-updates", action="store_true",
                   help="install every driver update found (asks for admin rights)")
    p.add_argument("--no-autoscan", action="store_true", help="window: do not scan automatically at start")
    p.add_argument("--theme", choices=["system", "light", "dark"],
                   help="window colours (default: the last choice, or follow the system)")
    p.add_argument("--resume", action="store_true", help=argparse.SUPPRESS)  # used by the Startup entry
    p.add_argument("--tray", action="store_true",
                   help="start hidden in the system tray (used when starting with the OS)")
    p.add_argument("--quit", action="store_true", help="close the copy of the app that is running")
    p.add_argument("--demo", action="store_true", help="simulate a laptop with faults (touches no hardware)")
    p.add_argument("--reset-baseline", action="store_true",
                   help="forget the remembered list of built-in devices")
    return p


def options_from(args: argparse.Namespace):
    from .platforms.base import Options
    return Options(touch_test=not args.no_touch, touch_timeout=max(3, min(args.touch_timeout, 120)),
                   camera_test=args.camera_test and not args.no_camera, include_disruptive=args.include_disruptive,
                   deep_reset=args.deep, force_categories={Category(c) for c in args.force},
                   check_updates=not args.no_updates)


def run_cli(args: argparse.Namespace) -> int:
    from .baseline import Baseline
    from .engine import Doctor
    from .platforms import RunContext, get_backend
    from .report import save

    color = sys.stdout.isatty()

    def paint(h: Health, text: str) -> str:
        return f"\033[{_COLORS[h]}m{text}\033[0m" if color else text

    baseline = Baseline.temporary() if args.demo else Baseline()
    if args.reset_baseline:
        baseline.reset()
    ctx = RunContext(options_from(args), log=lambda m: print(f"  {m}", flush=True),
                     prompt=lambda m, s: print(f"\n>>> {m} ({s} s)\n", flush=True))
    doctor = Doctor(get_backend(args.demo), baseline)
    report = doctor.run(ctx, repair=args.repair)
    if args.install_updates and report.updates:
        doctor.install_updates(report, [u["id"] for _, u in report.updates], ctx)
        if any("reboot" in d.kinds() for d in report.devices):
            print("\nRestart the computer to finish installing the updates.")

    print()
    for d in report.devices:
        print(f"{paint(d.health, f'[{d.health.label:^11}]')} {d.category.label:<22} {d.name}")
    if report.problems:
        print("\nDiagnosis")
        for d in report.problems:
            print(f"\n- {d.name}  ({d.where})")
            print(f"  {paint(d.health, d.verdict or d.health.label)}")
            if d.cause:
                print(f"  Why: {d.cause}")
            if d.recommendation:
                print(f"  What to do: {d.recommendation}")
    if report.updates:
        print("\nDriver / firmware updates available")
        for d, u in report.updates:
            print(f"  - {d.name}: {u.get('title')}" + (f" ({u['date']})" if u.get("date") else ""))
        if not args.install_updates:
            print("  Install them with --install-updates (or the 'Install driver updates' button).")
    if args.report:
        print(f"\nReport saved to {save(report, args.report)}")
    worst = max((d.health.rank for d in report.devices), default=0)
    return EXIT_FAILED if worst >= Health.MISSING.rank else EXIT_WARNING if worst >= Health.WARNING.rank else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cli or args.repair or args.report or args.install_updates:
        return run_cli(args)
    try:
        from .gui.app import run_gui
    except ImportError as exc:  # PySide6 missing -> fall back to the terminal
        print(f"Desktop window unavailable ({exc}); running in the terminal.", file=sys.stderr)
        return run_cli(args)
    return run_gui(args)
