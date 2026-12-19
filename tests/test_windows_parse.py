import pytest

from peripherals_doctor.models import Category, Health
from peripherals_doctor.platforms.windows import (
    apply_events, human_location, parse_devices, ps_quote, storage_devices,
)

INTERNAL = "{00000000-0000-0000-ffff-ffffffffffff}"


def item(**kw):
    base = {"id": "USB\\VID_27C6&PID_538C\\1", "name": "Goodix Fingerprint", "cls": "Biometric", "status": "OK",
            "code": 0, "present": True, "location": "Port_#0009.Hub_#0001", "container": INTERNAL}
    base.update(kw)
    return base


def test_healthy_internal_fingerprint_is_parsed_with_readable_location():
    (d,) = parse_devices([item()])
    assert d.category == Category.FINGERPRINT and d.health == Health.OK
    assert d.internal is True and d.location == "USB hub 1, port 9"
    assert d.services == ["WbioSrvc"]


def test_code_43_is_a_hardware_suspect():
    (d,) = parse_devices([item(status="Error", code=43)])
    assert d.health == Health.FAILED and "hardware" in d.kinds()


def test_failed_usb_enumeration_is_a_hardware_suspect():
    (d,) = parse_devices([item(cls="USB", name="Unknown USB Device (Device Descriptor Request Failed)",
                               id="USB\\VID_0000&PID_0002\\5", status="Error", code=43)])
    assert "hardware" in d.kinds()
    assert "cable or port" in d.findings[0].message


def test_disabled_device_is_disabled_not_broken():
    (d,) = parse_devices([item(code=22, status="Error")])
    assert d.health == Health.DISABLED


def test_internal_device_that_vanished_is_reported_unless_it_was_re_enumerated():
    vanished = item(id="USB\\VID_27C6&PID_538C\\OLD", present=False, status="Unknown")
    assert parse_devices([vanished])[0].kinds() == {"missing"}
    assert len(parse_devices([vanished, item()])) == 1  # same name+category present now


def test_virtual_network_adapters_and_healthy_software_devices_are_ignored():
    devs = parse_devices([
        item(cls="Net", name="WAN Miniport (IP)", id="SWD\\MSRRAS\\1"),
        item(cls="Bluetooth", name="Bluetooth LE Generic Attribute Service", id="BTHLEDEVICE\\{x}"),
        item(cls="HIDClass", name="HID-compliant vendor-defined device", id="HID\\VID_1\\2"),
    ])
    assert devs == []


def test_hid_touchpad_is_classified_as_pointing():
    (d,) = parse_devices([item(cls="HIDClass", name="HID-compliant touch pad", id="HID\\ELAN0670\\1")])
    assert d.category == Category.POINTING


def test_event_log_errors_mark_the_matching_device_unstable():
    devs = parse_devices([item()])
    apply_events(devs, [{"id": 411, "msg": "Device USB\\VID_27C6&PID_538C\\1 had a problem starting."}], 24)
    assert "unstable" in devs[0].kinds()


def test_powershell_quoting_doubles_every_kind_of_single_quote():
    assert ps_quote("a'b") == "'a''b'"
    assert ps_quote("a\u2019b") == "'a\u2019\u2019b'"
    with pytest.raises(ValueError):
        ps_quote("evil\nStop-Computer")


def test_location_parsing():
    assert human_location("PCI bus 0, device 20, function 3", "PCI\\VEN_8086") == ("pci", "PCI 00:14.3")


def test_unhealthy_drive_is_a_hardware_failure():
    (d,) = storage_devices([{"id": "0", "uid": "u", "name": "SSD", "bus": "NVMe", "health": "Unhealthy",
                             "wear": 95, "temp": 40}])
    assert d.health == Health.FAILED and d.internal is True
    assert "hardware" in d.kinds() and "wear" in d.kinds()


def test_inventory_lists_cpu_and_memory_and_flags_slow_ram():
    from peripherals_doctor.platforms.windows import apply_inventory
    gpu = parse_devices([item(cls="Display", name="Intel HD Graphics P630", id="PCI\\VEN_8086&DEV_591D\\3")])
    data = {
        "cpus": [{"id": "CPU0", "name": "Intel Xeon E3-1505M v6", "cores": 4, "threads": 8, "max": 3000, "l3": 8192}],
        "mem": [{"cap": 17179869184, "speed": 2400, "cfg": 2133, "mfr": "Samsung", "type": 26, "slot": "DIMM A",
                 "tag": "Physical Memory 0"}],
        "memarr": [{"slots": 4, "max": 67108864}],
        "gpus": [{"pnp": "PCI\\VEN_8086&DEV_591D\\3", "w": 1920, "h": 1080, "hz": 60, "ram": 1073741824}],
    }
    extra = apply_inventory(gpu, data)
    cpu = next(d for d in extra if d.category == Category.PROCESSOR)
    ram = next(d for d in extra if d.category == Category.MEMORY)
    assert cpu.metrics["Cores / threads"] == "4 / 8" and cpu.metrics["Base speed"] == "3.00 GHz"
    assert ram.name == "16 GB DDR4-2400 memory (Samsung)" and ram.metrics["Slots used"] == "1 of 4"
    assert "link" in ram.kinds() and ram.metrics["Max supported"] == "64 GB"
    assert gpu[0].metrics["Resolution"] == "1920 x 1080 @ 60 Hz"


def test_software_ghost_devices_are_not_reported_missing():
    from peripherals_doctor.platforms.windows import parse_devices
    internal = "{00000000-0000-0000-ffff-ffffffffffff}"
    items = [
        {"id": "USB\\VID_06CB&PID_009A\\1", "name": "Synaptics WBDI - SGX", "cls": "Biometric", "present": False,
         "container": internal},
        {"id": "AVSTREAM\\{X}\\1", "name": "Microsoft Streaming Clock Proxy", "cls": "MEDIA", "present": False,
         "container": internal},
        {"id": "TS_INPT\\TS_KBD\\1", "name": "Remote Desktop Keyboard Device", "cls": "Keyboard", "present": False,
         "container": internal},
    ]
    names = [d.name for d in parse_devices(items)]
    assert names == ["Synaptics WBDI - SGX"]
