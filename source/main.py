from utils import (
    wifi_connect,
    has_saved_wifi,
    wifi_scan,
    led_toggle,
    get_mac,
    check_reset_button,
    clear_device_state,
    ntfy_alert,
)
from ble import run_ble
import machine
import ota.rollback
import utime as time
import uasyncio as asyncio
import mqtt
from version import FIRMWARE_VERSION


def _get_device_label():
    """Get device name from NVS for boot-time alerts, fallback to MAC."""
    try:
        import esp32
        nvs = esp32.NVS("device")
        buf = bytearray(128)
        length = nvs.get_blob("name", buf)
        name = buf[:length].decode()
        if name:
            return '"%s"' % name
    except Exception:
        pass
    return get_mac()


def _sync_time():
    """Best-effort NTP sync so device timestamps are real Unix time.
    Non-fatal: on failure, timestamps fall back to boot-relative. ntptime
    uses a short internal socket timeout, so a blocked NTP port won't hang."""
    try:
        import ntptime
        ntptime.settime()
        print("NTP: time synced")
    except Exception as e:
        print("NTP: sync failed (non-fatal):", e)


def startup():
    # Check for factory reset button on boot
    print("Checking for factory reset button...")
    if check_reset_button():
        print("Factory reset triggered on boot!")
        clear_device_state()
        time.sleep(1)
        machine.reset()

    led_toggle()
    ip = wifi_connect()
    # A device that has been onboarded keeps trying before falling back to BLE.
    # One failed connect used to strand it in BLE mode for good, with no way
    # back short of a power cycle (My Azan, 2026-11-01, after a remote reboot).
    # Each round is wifi_connect's own two attempts (~40s); with these waits
    # the worst case is about 4 minutes. A fresh device has no saved SSID and
    # still goes straight to BLE. The WDT is not running yet at this point.
    if not ip and has_saved_wifi():
        for wait in (10, 30, 60):
            print("WiFi: boot connect failed, retrying in %ds..." % wait)
            time.sleep(wait)
            ip = wifi_connect()
            if ip:
                break
    if ip:
        print("connected: ", ip)
        _sync_time()
        return True
    print("no WiFi connection")
    ntfy_alert("[ESP32 %s] WiFi failed at boot" % _get_device_label(), priority=4, tags="warning")
    return False


def main():
    import ota.status

    ota.status.status()

    wifi_success = startup()
    if wifi_success:
        device_id = get_mac()
        label = _get_device_label()
        client = mqtt.MQTTHandler(device_id)
        conn = client.mqtt_connect()
        if conn:
            ntfy_alert("[ESP32 %s] Online (v%s)" % (label, FIRMWARE_VERSION), topic="projectbilal-events", priority=2, tags="electric_plug")
            client.mqtt_run()
        else:
            ntfy_alert("[ESP32 %s] MQTT connect failed" % label, priority=4, tags="warning")
    else:
        # Scan WiFi BEFORE starting BLE — the shared radio can't do both.
        # Cache results so BLE can serve them instantly when phone asks.
        print("Scanning WiFi networks before BLE starts...")
        cached_networks = wifi_scan()
        # Fully shut down WiFi radio before BLE takes over
        import network
        wlan = network.WLAN(network.STA_IF)
        wlan.disconnect()
        wlan.active(False)
        time.sleep(3)
        print("Starting bluetooth advertising...")
        asyncio.run(run_ble(cached_networks))


try:
    ota.rollback.cancel()
    main()
except Exception as e:
    ntfy_alert("[ESP32 %s] Boot crash: %s" % (_get_device_label(), e), priority=4, tags="warning")
    time.sleep(1)
    machine.reset()
