import json

from peripherals_doctor.models import Category, Device, Health, Report, SystemInfo
from peripherals_doctor.report import to_html, to_json


def report_with(name):
    d = Device(id="1", name=name, category=Category.OTHER)
    d.add("status", Health.FAILED, name)
    return Report(system=SystemInfo(hostname="secret-host", model="M"), devices=[d])


def test_device_names_from_usb_gadgets_cannot_inject_html():
    html = to_html(report_with('<script>alert(1)</script>'))
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_exported_json_leaves_out_the_host_name():
    data = json.loads(to_json(report_with("x")))
    assert "hostname" not in data["system"]
    assert data["devices"][0]["health"] == "failed"
