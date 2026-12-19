"""The doctor: scan -> test -> restart what is broken -> test again -> explain."""
from __future__ import annotations

import time
from datetime import datetime

from .baseline import Baseline
from .diagnosis import POWER_TIP, diagnose
from .history import History, NullHistory
from .models import (
    DISRUPTIVE_CATEGORIES, POWER_SENSITIVE, READ_ONLY_CATEGORIES, Category, Device, Health, RepairResult, Report,
)
from .platforms import probes
from .platforms.base import Backend, RunContext

# Findings that a restart can plausibly fix.
RESTART_KINDS = {"", "hardware", "no-response", "unstable", "service", "driver"}
NEVER_RESTART_KINDS = {"disabled", "switch", "missing"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Doctor:
    def __init__(self, backend: Backend, baseline: Baseline | None = None, history: History | None = None) -> None:
        self.backend = backend
        self.baseline = baseline if baseline is not None else Baseline()
        self.history = history if history is not None else NullHistory()

    def _record_repairs(self, devices: list[Device], targeted: set[str]) -> None:
        for d in devices:
            if d.id in targeted:
                self.history.add("Restart", d.name, d.verdict or d.health.label, ok=not d.core_health.is_problem)

    # ----------------------------------------------------------------- selection
    def needs_restart(self, d: Device, ctx: RunContext) -> bool:
        opts = ctx.options
        if not d.present or not d.restartable or d.category in READ_ONLY_CATEGORIES:
            return False
        if d.category in DISRUPTIVE_CATEGORIES and not opts.include_disruptive:
            return False
        if d.category in opts.force_categories:
            return True
        if not d.health.is_problem:
            return False
        kinds = {f.kind for f in d.findings if f.severity.is_problem}
        if kinds & NEVER_RESTART_KINDS and not (kinds - NEVER_RESTART_KINDS):
            return False
        return bool(kinds & RESTART_KINDS)

    # ----------------------------------------------------------------- phases
    def _scan(self, ctx: RunContext) -> list[Device]:
        devices = self.backend.scan(ctx)
        devices.extend(self.baseline.missing_devices(devices))
        return devices

    def _check(self, devices: list[Device], ctx: RunContext) -> None:
        try:
            self.backend.functional_checks(devices, ctx)
        except Exception as exc:  # a probe must never break the scan
            ctx.log(f"Functional checks failed: {exc}")
        finally:
            ctx.prompt_done()

    def _updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        try:
            extra = self.backend.check_driver_updates(devices, ctx)
        except Exception as exc:  # an update service problem must never break the scan
            ctx.log(f"Driver update check failed: {exc}")
            return []
        n = sum(len(d.updates) for d in devices + extra)
        ctx.log(f"{n} driver/firmware update(s) available." if n else "Drivers are up to date.")
        return extra

    def install_updates(self, report: Report, update_ids: list[str], ctx: RunContext) -> list[RepairResult]:
        """Install chosen updates and record the outcome on the devices in ``report``."""
        results = self.backend.install_updates(update_ids, ctx)
        by_id = {r.device_id: r for r in results}
        for d in report.devices:
            for u in list(d.updates):
                r = by_id.get(u.get("id", ""))
                if r is None:
                    continue
                if r.ok:
                    d.updates.remove(u)
                    d.findings = [f for f in d.findings if not (f.kind == "update" and u.get("title", "") in f.message)]
                    d.repair_actions.append("Driver update installed" + (" - restart Windows to finish"
                                                                         if r.needs_reboot else ""))
                    if r.needs_reboot:
                        d.add("update", Health.WARNING, "Restart the computer to finish installing the driver update",
                              "reboot")
                else:
                    d.repair_actions.append(f"Driver update failed: {r.message or 'unknown error'}")
            diagnose(d, repaired=report.repaired, targeted=bool(d.repair_actions))
        for line in ctx.lines:
            if line not in report.log:
                report.log.append(line)
        return results

    def check_devices(self, report: Report, ids: list[str], ctx: RunContext, repair: bool = False) -> Report:
        """Scan (and optionally repair) only the given devices, updating ``report`` in place.

        A repair asked for one device by name restarts it even if it looks healthy: the user
        has told us it is not working."""
        wanted = set(ids)
        old = {d.id: d for d in report.devices}
        ctx.log(f"Checking {len(wanted)} device(s)...")
        fresh = {d.id: d for d in self._scan(ctx)}
        picked = [fresh[i] for i in ids if i in fresh]
        if picked:
            self._check(picked, ctx)
        for d in picked:
            prev = old.get(d.id)
            for u in prev.updates if prev else []:
                d.add_update(u)
            d.health_before = d.core_health
            d.repair_actions = list(prev.repair_actions) if prev else []
        targeted: set[str] = set()
        if repair and not ctx.cancelled:
            targets = [d for d in picked if d.present and d.restartable and d.category not in READ_ONLY_CATEGORIES]
            for d in picked:
                if d not in targets:
                    d.repair_actions.append("Not restarted: this kind of device is only checked, never restarted")
            if targets:
                targeted = {d.id for d in targets}
                picked = self._repair_round(picked, targets, ctx, deep=False)
                still = [d for d in picked if d.id in targeted and d.core_health.is_problem and d.present]
                if still and ctx.options.deep_reset and not ctx.cancelled:
                    picked = self._repair_round(picked, still, ctx, deep=True)
        # _repair_round re-scans everything; keep only the devices that were asked for.
        by_id = {d.id: d for d in picked if d.id in wanted}
        for i in wanted - set(by_id):
            gone = old.get(i)
            if gone is not None:
                gone.present = False
                gone.clear_findings(keep_sources=("baseline",))
                gone.add("status", Health.MISSING, "Not detected when checked again", "missing")
                by_id[i] = gone
        for d in by_id.values():
            diagnose(d, repaired=repair, targeted=d.id in targeted)
        self._record_repairs(list(by_id.values()), targeted)
        report.devices = [by_id.get(d.id, d) for d in report.devices]
        report.devices += [d for i, d in by_id.items() if i not in old]
        report.log.extend(line for line in ctx.lines if line not in report.log)
        ctx.log("Done.")
        return report

    def run(self, ctx: RunContext, repair: bool = False) -> Report:
        report = Report(system=self.backend.system_info(), devices=[], started_at=_now())
        sysinfo = report.system
        ctx.log(f"{sysinfo.os_name} {sysinfo.os_version} | {sysinfo.manufacturer} {sysinfo.model} ({sysinfo.chassis})")

        ctx.log("Detecting peripherals...")
        devices = self._scan(ctx)
        ctx.log(f"Found {sum(d.present for d in devices)} devices; running functional tests...")
        self._check(devices, ctx)
        if ctx.options.check_updates and not ctx.cancelled:
            devices.extend(self._updates(devices, ctx))
        for d in devices:
            d.health_before = d.core_health

        targeted: set[str] = set()
        if repair and not ctx.cancelled:
            targets = [d for d in devices if self.needs_restart(d, ctx)]
            if not targets:
                ctx.log("Nothing needs a restart.")
            else:
                targeted = {d.id for d in targets}
                devices = self._repair_round(devices, targets, ctx, deep=False)
                still = [d for d in devices if d.id in targeted and d.health.is_problem and d.present]
                if still and ctx.options.deep_reset and not ctx.cancelled:
                    ctx.log(f"{len(still)} device(s) still failing - deep reset (parent hub/controller)...")
                    devices = self._repair_round(devices, still, ctx, deep=True)
            report.repaired = True

        self.baseline.remember(devices)
        for d in devices:
            diagnose(d, repaired=report.repaired, targeted=d.id in targeted)
        self._record_repairs(devices, targeted)

        report.devices = sorted(devices, key=lambda d: (d.category.value, d.name.lower()))
        report.finished_at = _now()
        report.log = list(ctx.lines)
        bad = len([d for d in devices if d.health.is_problem])
        ctx.log(f"Done. {bad} device(s) need attention." if bad else "Done. Everything is working.")
        report.log = list(ctx.lines)
        return report

    def _repair_round(self, devices: list[Device], targets: list[Device], ctx: RunContext, deep: bool) -> list[Device]:
        for t in targets:
            ctx.log(f"Restarting {'parent of ' if deep else ''}{t.name}...")
        results = (self.backend.deep_reset if deep else self.backend.repair)(targets, ctx)
        by_id = {r.device_id: r for r in results}

        ctx.log("Re-checking...")
        fresh = {d.id: d for d in self._scan(ctx)}
        target_ids = {t.id for t in targets}
        retest = [fresh[i] for i in target_ids if i in fresh]
        if retest:
            self._check(retest, ctx)

        merged: list[Device] = []
        old_by_id = {d.id: d for d in devices}
        for dev_id, old in old_by_id.items():
            new = fresh.get(dev_id)
            if dev_id not in target_ids:
                merged.append(old)  # untouched devices keep their first-pass result
                continue
            if new is None:
                new = old
                new.present = False
                new.clear_findings()
                new.add("status", Health.FAILED, "Disappeared after the restart and did not come back", "hardware")
            new.health_before = old.health_before
            new.repair_actions = list(old.repair_actions)
            for u in old.updates:  # update lookup runs once per session; carry its result over
                new.add_update(u)
            r = by_id.get(dev_id)
            if r:
                label = "Deep reset" if deep else "Restart"
                state = "needs reboot" if r.needs_reboot else ("ok" if r.ok else "failed")
                new.repair_actions.append(f"{label}: {state}" + (f" ({r.method})" if r.method else "")
                                          + (f" - {r.message}" if r.message and not r.ok else ""))
                if r.needs_reboot:
                    new.add("status", Health.WARNING, "Restart the computer to finish restarting this device", "reboot")
            merged.append(new)
        # Devices that appeared only after the restart (e.g. a re-enumerated USB device).
        merged.extend(d for i, d in fresh.items() if i not in old_by_id)
        return merged

    # ----------------------------------------------------------------- daily helpers
    def set_power_saving(self, report: Report, ids: list[str], allow: bool, ctx: RunContext) -> list[RepairResult]:
        """Stop (``allow=False``) or let Windows switch these devices off to save power."""
        devs = [d for d in report.devices if d.id in set(ids)]
        owner: dict[str, str] = {}
        for d in devs:
            for pid in (d.extra.get("power_ids") or [d.id]) if not allow else ([d.id] + list(
                    d.extra.get("power_parent_ids") or [])):
                owner.setdefault(pid, d.id)
        if not owner:
            return []
        ctx.log(("Letting Windows" if allow else "Stopping Windows from") + " switching off: "
                + ", ".join(d.name for d in devs))
        results = self.backend.set_power_saving(list(owner), allow, ctx)
        failed = {owner[r.device_id] for r in results if not r.ok and r.device_id in owner}
        done = {owner[r.device_id] for r in results if r.ok and r.device_id in owner}
        for d in devs:
            if d.id in done and d.id not in failed:
                if not allow:
                    d.extra["power_parent_ids"] = [p for p in d.extra.get("power_ids") or [] if p != d.id]
                d.extra["power_saving"] = allow
                d.extra["power_ids"] = [d.id] if allow else []
                d.metrics["Power saving"] = ("Windows may switch it off to save power" if allow
                                             else "Off - Windows keeps it powered")
                d.recommendation = d.recommendation.replace(POWER_TIP, "").strip()
                if allow and d.category in POWER_SENSITIVE:
                    d.recommendation = f"{d.recommendation} {POWER_TIP}".strip()
                action = "Power saving restored" if allow else "Windows can no longer switch it off to save power"
                d.repair_actions.append(action)
                self.history.add("Power saving", d.name, action)
            else:
                why = next((r.message for r in results if not r.ok and owner.get(r.device_id) == d.id), "")
                d.repair_actions.append(f"Could not change power saving: {why or 'unknown error'}")
                self.history.add("Power saving", d.name, f"Failed: {why or 'unknown error'}", ok=False)
        report.notice = (f"Done: Windows will keep {len(done - failed)} device(s) powered."
                         if not allow else "Windows power saving restored.") if done - failed else \
            "Power saving could not be changed. Details are in the log."
        return results

    def _wait_online(self, ctx: RunContext, seconds: int) -> bool:
        end = time.monotonic() + seconds
        while True:
            if probes.internet_status().get("internet"):
                return True
            if time.monotonic() >= end or ctx.cancelled:
                return False
            time.sleep(3)

    def _online(self) -> bool:
        if getattr(self.backend, "name", "") == "demo":
            return bool(self.backend.quick_health({Category.NETWORK}, RunContext()).get(Category.NETWORK))
        return bool(probes.internet_status().get("internet"))

    def quick_fix(self, report: Report, category: Category, ctx: RunContext,
                  full_network_reset: bool = False) -> Report:
        """One click for "my fingerprint / internet / Bluetooth... is not working": restart every
        device of that kind, test it, and for the internet also refresh the IP address and DNS."""
        devs = [d for d in report.devices if d.category == category and d.present and d.restartable]
        label = category.label.lower()
        if category == Category.NETWORK:
            if full_network_reset:
                return self._network_reset(report, ctx, full=True)
            if self._online():
                report.notice = ("Your internet connection is working right now, so nothing was restarted. If it "
                                 "keeps dropping, use 'Stop Windows switching it off' on the Wi-Fi adapter.")
                ctx.log(report.notice)
                return report
        if devs:
            self.check_devices(report, [d.id for d in devs], ctx, repair=True)
        if category == Category.NETWORK:
            demo = getattr(self.backend, "name", "") == "demo"
            online = self._online() if demo else self._wait_online(ctx, 20)
            if not online and self.backend.supports_network_reset and not ctx.cancelled:
                ctx.log("Still offline - refreshing the IP address and DNS...")
                return self._network_reset(report, ctx, full=False)
            report.notice = ("Your internet connection works." if online else
                             "The network adapter restarted, but there is still no internet. Check the Wi-Fi "
                             "network or router, or try 'Reset network settings'.")
            self.history.add("Fix internet", "Network", report.notice, ok=online)
            return report
        fixed = [d for d in report.devices if d.category == category and d.present and not d.core_health.is_problem]
        broken = [d for d in report.devices if d.category == category and d.core_health.is_problem]
        if not devs and not broken:
            report.notice = f"No {label} found on this computer."
        elif broken:
            report.notice = (f"{broken[0].name}: {broken[0].verdict or broken[0].health.label}. "
                             "See the details for what to do next.")
        else:
            report.notice = f"Done: {', '.join(d.name for d in fixed)} " + ("is" if len(fixed) == 1 else "are") + \
                " working."
        return report

    def _network_reset(self, report: Report, ctx: RunContext, full: bool) -> Report:
        results = self.backend.reset_network(full, ctx)
        for r in results:
            ctx.log(f"{r.device_id}: {'ok' if r.ok else 'failed'}" + (f" - {r.message}" if r.message and not r.ok
                                                                       else ""))
        demo = getattr(self.backend, "name", "") == "demo"
        online = self._online() if demo else self._wait_online(ctx, 25)
        reboot = any(r.needs_reboot for r in results)
        if not results or all(not r.ok for r in results):
            report.notice = "The network settings could not be reset. Details are in the log."
        elif reboot:
            report.notice = "Network settings were reset. Restart the computer to finish."
            net = next((d for d in report.devices if d.category == Category.NETWORK and d.present), None)
            if net is not None:
                net.add("network", Health.WARNING, "Restart the computer to finish resetting the network settings",
                        "reboot")
        else:
            report.notice = ("Your internet connection works again." if online else
                             "The IP address and DNS were refreshed, but there is still no internet. The problem is "
                             "probably the Wi-Fi network or the router - try another network to be sure.")
        self.history.add("Reset network" if full else "Refresh IP and DNS", "Network", report.notice,
                         ok=online or reboot)
        return report

    def wake_check(self, report: Report | None, ctx: RunContext) -> list[Category]:
        """After the computer wakes up: which everyday devices stopped working? Silent and fast."""
        wanted: set[Category] = set()
        if report is not None:
            wanted = {d.category for d in report.devices if d.present and d.category in
                      (Category.FINGERPRINT, Category.NETWORK) and not d.core_health.is_problem}
        if not wanted:
            return []
        state = self.backend.quick_health(wanted, ctx)
        if Category.NETWORK in wanted and Category.NETWORK not in state:
            state[Category.NETWORK] = probes.internet_status()["internet"]
        return [c for c in (Category.FINGERPRINT, Category.NETWORK) if c in wanted and state.get(c) is False]
