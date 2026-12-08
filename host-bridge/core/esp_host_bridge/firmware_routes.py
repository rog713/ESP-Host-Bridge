"""The Firmware tab: its routes and its HTML.

What the tab offers follows the display's DEV: its CAPS decide which actions show. A display that sends no DEV (the
ESPHome firmware) keeps its telemetry and gets no firmware actions, except the first install: held in download mode,
it is found by its USB-Serial-JTAG and esptool writes a whole build. Recovery checks the display's partition table
before it writes anything (an ESPHome display's differs, so nothing is written).

The display's settings, its Wake Host Wi-Fi network and WAKE go to the agent as commands on its standard input
(display_jobs.py); the display answers with CFG, which the page reads back from /api/firmware.
"""

from __future__ import annotations

import base64
import html
from typing import Any, Callable, Dict

from .firmware_manager import MAX_UPLOAD, FirmwareError, FirmwareStore, Recovery, esptool_command
from .serial import get_download_ports

# The SET fields the page offers (contracts/hb1/README.md "Host to display"): label, kind, lowest, highest. Brightness
# starts at 10, the floor of the display's own slider (0 would leave the screen dark). The screensaver's particle count
# is not offered: the owner keeps it at the display's default, 90.
SETTINGS = (
    ("BRIGHT", "Screen brightness", "slider", 10, 255),
    ("SSAVER", "Screensaver after", "choice", 10, 3600),
    ("SLEEP", "Display sleep after", "choice", 30, 7200),
    ("OFFLINE", "Host offline after", "seconds", 3, 120),
    ("BOOTSCR", "Boot screen for", "seconds", 5, 300),
)
# The choices for the two timeouts, in seconds (a value set another way is added to the list by host_ui.js).
TIMEOUT_CHOICES = {
    "SSAVER": (30, 60, 120, 300, 600, 900, 1800, 3600),
    "SLEEP": (60, 120, 300, 600, 900, 1800, 3600, 7200),
}


def duration_text(seconds: int) -> str:
    """30 seconds, 1 minute, 15 minutes, 1 hour (host_ui.js has the same for values outside the lists)."""
    if seconds % 3600 == 0:
        n, unit = seconds // 3600, "hour"
    elif seconds % 60 == 0:
        n, unit = seconds // 60, "minute"
    else:
        n, unit = seconds, "second"
    return f"{n} {unit}{'' if n == 1 else 's'}"



def _display_state(pub: Any) -> Dict[str, Any]:
    status = pub.status()
    esp = status.get("esp_status") or {}
    comm = status.get("comm_status") or {}
    dev = pub.display_feed.dev_fields()
    connected = bool(comm.get("serial_connected"))
    kind = "esp-idf" if dev else ("esphome" if connected else "none")
    return {
        "kind": kind,
        "connected": connected,
        "port": str(comm.get("active_serial_port") or ""),
        "dev": dev,
        "caps": [c for c in dev.get("CAPS", "").split(",") if c],
        "settings": dict(esp.get("display_settings") or {}),
        "wifi": {key: esp.get(f"wifi_{key}") for key in ("state", "rssi_dbm", "ip", "ssid", "age_s")},
    }


def register_firmware_routes(app: Any, pub: Any, store: FirmwareStore, recovery: Recovery,
                             load_cfg: Callable[[], Dict[str, Any]]) -> None:
    from flask import jsonify, request, send_file

    def fail(message: str, status: int = 409) -> Any:
        return jsonify({"ok": False, "message": message}), status

    def agent(line: str) -> Any:
        ok, message = pub.agent_command(line)
        return jsonify({"ok": True}) if ok else fail(message)

    def needs(cap: str) -> str:
        if recovery.running():
            return "A recovery is running"
        display = _display_state(pub)
        if display["kind"] != "esp-idf":
            return "The display has not said it runs the ESP-IDF firmware (no DEV): it takes telemetry only"
        if cap not in display["caps"]:
            return f"This display's firmware ({display['dev'].get('FW', '?')}) cannot do that"
        return ""

    @app.get("/api/firmware")
    def api_firmware() -> Any:
        resp = jsonify({
            "display": _display_state(pub),
            "agent_running": pub.agent_running(),
            "releases": store.list(),
            "crash_records": store.crash_records(),
            "jobs": pub.display_feed.jobs(),
            "recovery": recovery.status(),
            "esptool": esptool_command() is not None,
            "serial_port": str(load_cfg().get("serial_port") or ""),
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/firmware/releases")
    def api_firmware_release_add() -> Any:
        upload = request.files.get("file")
        if upload is None:
            return fail("No file sent", 400)
        data = upload.stream.read(MAX_UPLOAD + 1)
        try:
            release = store.add(upload.filename or "", data)
        except FirmwareError as e:
            return fail(str(e), 400)
        return jsonify({"ok": True, "release": release})

    @app.delete("/api/firmware/releases/<release_id>")
    def api_firmware_release_delete(release_id: str) -> Any:
        try:
            store.delete(release_id)
        except FirmwareError as e:
            return fail(str(e), 404)
        return jsonify({"ok": True})

    @app.post("/api/firmware/install")
    def api_firmware_install() -> Any:
        why = needs("update")
        if why:
            return fail(why)
        body = request.get_json(silent=True) or {}
        try:
            path = store.image_path(str(body.get("release") or ""))
        except FirmwareError as e:
            return fail(str(e), 404)
        pub.display_feed.forget_job("update")
        return agent(f"update {path}")

    @app.post("/api/firmware/core")
    def api_firmware_core() -> Any:
        why = needs("coredump")
        if why:
            return fail(why)
        pub.display_feed.forget_job("core")
        return agent(f"core {store.crash_dir()}")

    @app.get("/api/firmware/core/<name>")
    def api_firmware_core_file(name: str) -> Any:
        try:
            path = store.crash_file(name)
        except FirmwareError as e:
            return fail(str(e), 404)
        return send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=path.name)

    @app.post("/api/firmware/recover")
    def api_firmware_recover() -> Any:
        body = request.get_json(silent=True) or {}
        if pub.display_feed.jobs().get("update", {}).get("phase") in ("sending", "confirming"):
            return fail("An update is running")
        try:
            build_dir = store.path(str(body.get("release") or ""))
            port = str(_display_state(pub)["port"] or load_cfg().get("serial_port") or "").strip()
            was_running = pub.agent_running()

            def start_agent() -> None:
                if was_running:
                    pub.start(load_cfg())

            recovery.start(build_dir, port, bool(body.get("erase_settings")), pub.stop, start_agent)
        except FirmwareError as e:
            return fail(str(e))
        return jsonify({"ok": True})

    @app.post("/api/firmware/first-install")
    def api_firmware_first_install() -> Any:
        body = request.get_json(silent=True) or {}
        if pub.display_feed.jobs().get("update", {}).get("phase") in ("sending", "confirming"):
            return fail("An update is running")
        try:
            build_dir = store.path(str(body.get("release") or ""))
            ports = get_download_ports()
            if not ports:
                raise FirmwareError("No display in download mode: unplug it, hold BOOT, plug it in, then let go")
            if len(ports) > 1:
                raise FirmwareError(f"{len(ports)} Espressif USB-Serial-JTAG devices are plugged in: leave only the "
                                    "display to install")
            was_running = pub.agent_running()

            def start_agent() -> None:
                if was_running:
                    pub.start(load_cfg())

            recovery.start(build_dir, ports[0], False, pub.stop, start_agent, first_install=True)
        except FirmwareError as e:
            return fail(str(e))
        return jsonify({"ok": True})

    @app.post("/api/display/settings")
    def api_display_settings() -> Any:
        why = needs("settings")
        if why:
            return fail(why)
        body = request.get_json(silent=True) or {}
        parts = []
        for key, label, _kind, low, high in SETTINGS:
            if key in body and str(body[key]).strip() != "":
                try:
                    value = int(str(body[key]).strip())
                except ValueError:
                    return fail(f"{label} must be a whole number", 400)
                parts.append(f"{key}={max(low, min(high, value))}")
        if not parts:
            return fail("No settings given", 400)
        return agent("set " + " ".join(parts))

    @app.post("/api/display/wake")
    def api_display_wake() -> Any:
        why = needs("settings")
        return fail(why) if why else agent("wake")

    @app.post("/api/display/wifi")
    def api_display_wifi() -> Any:
        why = needs("wifi")
        if why:
            return fail(why)
        body = request.get_json(silent=True) or {}
        ssid = "" if body.get("forget") else str(body.get("ssid") or "")
        password = "" if body.get("forget") else str(body.get("password") or "")
        if not body.get("forget"):
            if not ssid.strip():
                return fail("Enter the network's name", 400)
            if len(ssid.encode("utf-8")) > 32:
                return fail("The network name is longer than 32 bytes", 400)
            if len(password.encode("utf-8")) > 64 or 0 < len(password) < 8:
                return fail("The password must be 8 to 64 characters (or empty for an open network)", 400)
        enc = lambda text: base64.b64encode(text.encode("utf-8")).decode("ascii") if text else "-"  # noqa: E731
        return agent(f"wifi {enc(ssid)} {enc(password)}")


def render_firmware_html() -> str:
    """The Firmware tab's cards; host_ui.js (initFirmwareTab) fills them from /api/firmware."""
    rows = []
    for key, label, kind, low, high in SETTINGS:
        name = html.escape(label)
        if kind == "slider":
            field = (f'<div class="fw-slider"><input id="fwSet{key}" data-setting="{key}" type="range" min="{low}" '
                     f'max="{high}" step="1"><span id="fwSet{key}Value" class="fw-slider-value">-</span></div>'
                     '<div class="hint">Changes as soon as you let go</div>')
        elif kind == "choice":
            options = "".join(f'<option value="{v}">{duration_text(v)}</option>' for v in TIMEOUT_CHOICES[key])
            field = f'<select id="fwSet{key}" data-setting="{key}">{options}</select>'
        else:
            field = (f'<input id="fwSet{key}" data-setting="{key}" type="number" min="{low}" max="{high}" step="1">'
                     f'<div class="hint">{low}-{high} seconds</div>')
        rows.append(f'<div class="row"><label for="fwSet{key}">{name}</label><div>{field}</div></div>')
    setting_rows = "".join(rows)
    return f"""
<div class="card fw-card" id="fwDisplayCard">
  <div class="card-title"><span class="mdi mdi-monitor-dashboard" aria-hidden="true"></span> Display</div>
  <div id="fwDisplayKind" class="hint">Waiting for the display...</div>
  <dl class="fw-facts" id="fwFacts"></dl>
  <div class="row"><label>Wi-Fi (Wake Host)</label><div id="fwWifiStatus" class="hint">-</div></div>
  <div class="actions"><button id="fwWakeBtn" class="secondary" type="button" disabled>Wake display</button></div>
  <div id="fwDisplayNote" class="hint" aria-live="polite"></div>
</div>
<div class="card fw-card" id="fwSettingsCard">
  <div class="card-title"><span class="mdi mdi-tune-variant" aria-hidden="true"></span> Display settings</div>
  <div class="hint">The display keeps these itself; changes made on its screen show here. Save settings sends the
    timeouts; brightness goes on its own.</div>
  {setting_rows}
  <div class="actions"><button id="fwSettingsSaveBtn" type="button" disabled>Save settings</button></div>
  <div id="fwSettingsNote" class="hint" aria-live="polite"></div>
</div>
<div class="card fw-card" id="fwWifiCard">
  <div class="card-title"><span class="mdi mdi-wifi" aria-hidden="true"></span> Wake Host network</div>
  <div class="hint">The display joins this Wi-Fi only to wake the host from its HOST OFFLINE screen. The password is
  kept on the display and never shown.</div>
  <div class="row"><label>Saved network</label><div id="fwWifiSaved" class="hint">-</div></div>
  <div class="row"><label for="fwWifiSsid">Network name</label><div><input id="fwWifiSsid" type="text" maxlength="32" autocomplete="off" spellcheck="false"></div></div>
  <div class="row"><label for="fwWifiPass">Password</label><div><input id="fwWifiPass" type="password" maxlength="64" autocomplete="new-password"></div></div>
  <div class="actions"><button id="fwWifiSaveBtn" type="button" disabled>Save network</button><button id="fwWifiForgetBtn" class="secondary" type="button" disabled>Forget network</button></div>
  <div id="fwWifiNote" class="hint" aria-live="polite"></div>
</div>
<div class="card fw-card" id="fwUpdateCard">
  <div class="card-title"><span class="mdi mdi-update" aria-hidden="true"></span> Firmware update</div>
  <div class="hint">Add a release (host_key.bin, or the .zip of an archived build), then install it over USB. The
  display checks the image, restarts into it, and goes back to its current firmware if the new one does not start.</div>
  <div class="actions"><input id="fwReleaseFile" type="file" accept=".bin,.zip"><button id="fwReleaseAddBtn" class="secondary" type="button">Add release</button></div>
  <div id="fwReleases" class="fw-releases"></div>
  <div class="actions"><button id="fwInstallBtn" type="button" disabled>Install on the display</button></div>
  <div class="fw-progress" hidden id="fwProgressWrap"><div id="fwProgressBar"></div></div>
  <div id="fwUpdateNote" class="hint" aria-live="polite"></div>
</div>
<div class="card fw-card" id="fwCoreCard">
  <div class="card-title"><span class="mdi mdi-alert-octagon-outline" aria-hidden="true"></span> Crash records</div>
  <div id="fwCoreState" class="hint">-</div>
  <div class="actions"><button id="fwCoreBtn" class="secondary" type="button" disabled>Read and save</button></div>
  <div id="fwCoreNote" class="hint" aria-live="polite"></div>
  <ul id="fwCoreList" class="fw-core-list"></ul>
</div>
<div class="card fw-card" id="fwFirstCard">
  <div class="card-title"><span class="mdi mdi-chip" aria-hidden="true"></span> First install</div>
  <div class="hint">For a display still on ESPHome. Unplug it, hold its BOOT button, plug it in, then let go. Add the
  release zip above, choose it here and click First install. Host Bridge stops its agent, clears ESPHome's settings,
  writes the release and starts the agent again. There is no way back to ESPHome afterwards.</div>
  <div class="row"><label for="fwFirstRelease">Release</label><div><select id="fwFirstRelease"></select></div></div>
  <div class="actions"><button id="fwFirstBtn" class="danger" type="button" disabled>First install</button></div>
  <div id="fwFirstNote" class="hint" aria-live="polite"></div>
  <pre id="fwFirstLog" class="fw-log" hidden></pre>
</div>
<div class="card fw-card" id="fwRecoverCard">
  <div class="card-title"><span class="mdi mdi-lifebuoy" aria-hidden="true"></span> Recovery</div>
  <div class="hint">For a display whose firmware does not start. Host Bridge stops its agent, writes a whole archived
  build with esptool over the cable (no button to press), and starts the agent again. It first checks the display's
  partition table and writes nothing if it differs. Settings and pages are kept unless you erase them.</div>
  <div class="row"><label for="fwRecoverRelease">Release</label><div><select id="fwRecoverRelease"></select></div></div>
  <div class="row"><label></label><div><label><input id="fwRecoverErase" type="checkbox"> Also erase the display's settings, Wi-Fi and pages</label></div></div>
  <div class="actions"><button id="fwRecoverBtn" class="danger" type="button" disabled>Recover the display</button></div>
  <div id="fwRecoverNote" class="hint" aria-live="polite"></div>
  <pre id="fwRecoverLog" class="fw-log" hidden></pre>
</div>
"""
