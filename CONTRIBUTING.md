# Contributing

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest            # tests run on any OS: hardware is faked
ruff check .
peripherals-doctor --demo   # try the UI without touching hardware
```

- Every new check or rule gets a test (see `tests/`). Backends expose pure parsing functions (`parse_devices`, `parse_profile`, a fake sysfs tree for Linux) so tests never need real hardware.
- Anything that ends up in a privileged command must be quoted (`ps_quote`, `shlex.quote`) and come from the OS, never from a device name. Linux writes are limited to `/sys/devices` and `/sys/bus` (`LinuxBackend._safe_sys`).
- Keep commits small and focused; describe *why* in the message. Add a line to `CHANGELOG.md` under "Unreleased".
- Decisions that shape the architecture go in `docs/adr/`.
