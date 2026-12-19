from peripherals_doctor.models import Category, Health
from peripherals_doctor.platforms.macos import parse_profile

PROFILE = {
    "SPBluetoothDataType": [{"controller_properties": {"controller_chipset": "BCM_4387", "controller_state": "attrib_off"}}],
    "SPCameraDataType": [{"_name": "FaceTime HD Camera", "spcamera_unique-id": "abc"}],
    "SPPowerDataType": [{"_name": "spbattery_information",
                         "sppower_battery_health_info": {"sppower_battery_cycle_count": 1100,
                                                         "sppower_battery_health": "Service Recommended",
                                                         "sppower_battery_health_maximum_capacity": "68%"}}],
    "SPStorageDataType": [{"_name": "Macintosh HD", "physical_drive": {"device_name": "APPLE SSD AP0512Z",
                                                                        "is_internal_disk": "yes",
                                                                        "smart_status": "Failing"}}],
    "SPAirPortDataType": [{"spairport_airport_interfaces": [{"_name": "en0",
                                                              "spairport_status_information": "spairport_status_connected"}]}],
}


def test_mac_profile_is_parsed_into_health():
    devs = {d.category: d for d in parse_profile(PROFILE)}
    assert devs[Category.BLUETOOTH].health == Health.DISABLED
    assert devs[Category.CAMERA].internal is True and devs[Category.CAMERA].restartable
    assert devs[Category.BATTERY].health == Health.DEGRADED
    assert devs[Category.STORAGE].health == Health.FAILED
    assert devs[Category.NETWORK].extra["iface"] == "en0"
