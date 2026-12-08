"""Writes contracts/hb1/vectors/*.json. Expected lines come from the Python builders and are then read by eye;
the test decodes every b64 field independently, so a builder bug cannot pass by construction."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "host-bridge/core"))
from esp_host_bridge.runtime import build_hb1_frame
from esp_host_bridge.hb1_keystone import build_hb1_ai_frame, build_hb1_aicap_frame
from esp_host_bridge import hb1_shot

out = ROOT / "contracts/hb1/vectors"
out.mkdir(parents=True, exist_ok=True)

build = [
    ("hello_first", "HELLO", 1, [["SESSION", "7F3A21C0"], ["HOSTNAME", "host-a"], ["PWR", "RUNNING"], ["REQ", "VIEW"], ["HOSTIP", "192.0.2.10"]]),
    ("hello_steady", "HELLO", 4, [["SESSION", "7F3A21C0"], ["HOSTNAME", "host-a"], ["PWR", "RUNNING"]]),
    ("hello_power_ack", "HELLO", 9, [["SESSION", "7F3A21C0"], ["HOSTNAME", "host-a"], ["PWR", "SHUTTING_DOWN"]]),
    ("sys_generic", "SYS", 2, [["MODE", "GENERIC"], ["CPU", "12.3"], ["MEM", "67.8"], ["TEMP", "45.6"], ["TEMPAV", "1"], ["UP", "1234"], ["RX", "10"], ["TX", "20"], ["IFACE", "eth0"], ["WOLMAC", "02:00:00:00:00:01"], ["DISK", "51.2"], ["DISKTAV", "1"], ["DISKPCT", "73.4"]]),
    ("sys_no_temps_no_mac", "SYS", 5, [["MODE", "UNRAID"], ["CPU", "3.0"], ["MEM", "41.5"], ["TEMP", "0.0"], ["TEMPAV", "0"], ["UP", "86400"], ["RX", "0"], ["TX", "0"], ["IFACE", ""], ["WOLMAC", ""], ["DISK", "0.0"], ["DISKTAV", "0"], ["DISKPCT", "12.0"]]),
    ("work_sanitized", "WORK", 3, [["DOCKEN", "1"], ["DOCKTXT", "alpha|up;bravo|down"], ["VMSEN", "1"], ["VMSTXT", "vm-a|running|2|2048|Running"]]),
    ("work_disabled", "WORK", 6, [["DOCKEN", "0"], ["DOCKTXT", ""], ["VMSEN", "0"], ["VMSTXT", "-"]]),
    ("sys_macos", "SYS", 8, [["MODE", "MACOS"], ["CPU", "8.5"], ["MEM", "62.0"], ["TEMP", "48.0"], ["TEMPAV", "1"], ["UP", "3600"], ["RX", "5"], ["TX", "6"], ["IFACE", "en0"], ["WOLMAC", ""], ["DISK", "0.0"], ["DISKTAV", "0"], ["DISKPCT", "90.0"]]),
    ("sys_linux", "SYS", 9, [["MODE", "LINUX"], ["CPU", "1.0"], ["MEM", "20.0"], ["TEMP", "40.0"], ["TEMPAV", "1"], ["UP", "60"], ["RX", "1"], ["TX", "2"], ["IFACE", "eth0"], ["WOLMAC", ""], ["DISK", "35.0"], ["DISKTAV", "1"], ["DISKPCT", "10.0"]]),
    ("text_with_newline", "HELLO", 7, [["SESSION", "S"], ["HOSTNAME", "web|api\nv2"], ["PWR", "RUNNING"]]),
]
build_cases = []
for name, t, seq, fields in build:
    line = build_hb1_frame(t, seq, **{k: v for k, v in fields})
    build_cases.append({"name": name, "type": t, "seq": seq, "fields": fields, "line": line.rstrip("\n")})

def parse_case(name, line, t, fields, missing=()):
    return {"name": name, "line": line, "type": t, "fields": fields, "missing": list(missing)}

parse = [parse_case(c["name"], c["line"], c["type"],
                    {"SEQ": str(c["seq"]), **{k: v.replace("|", "/").replace("\n", " ").strip() for k, v in c["fields"]}})
         for c in build_cases]
parse += [
    parse_case("prefix_keys", "HB1|T=SYS|SEQ=1|DISKTAV=1|DISK=41.0|TEMPAV=0|TEMP=", "SYS",
               {"SEQ": "1", "DISKTAV": "1", "DISK": "41.0", "TEMPAV": "0", "TEMP": ""}, ["CPU", "DISKT", "TEMPA"]),
    parse_case("value_holds_equals", "HB1|T=AICAP|SEQ=9|DESC=YQ==|TAGS=", "AICAP",
               {"SEQ": "9", "DESC": "YQ==", "TAGS": ""}, ["CAM"]),
    parse_case("view_from_display", "HB1|T=VIEW|PAGE=DOCKER", "VIEW", {"PAGE": "DOCKER"}, ["SEQ"]),
    parse_case("dev_from_display",
               "HB1|T=DEV|PROTO=2|FW=0.1.0|BUILD=0123456789abcdef|HW=ws-amoled-164|SLOT=ota_0|IMG=valid|RESET=POWERON|BOOT=0A1B2C3D|RXMAX=4096|CAPS=update,settings,wifi",
               "DEV", {"PROTO": "2", "FW": "0.1.0", "BUILD": "0123456789abcdef", "HW": "ws-amoled-164", "SLOT": "ota_0",
                       "IMG": "valid", "RESET": "POWERON", "BOOT": "0A1B2C3D", "RXMAX": "4096", "CAPS": "update,settings,wifi"}),
    parse_case("upd_ack", "HB1|T=UPD|OP=ACK|OFF=8640", "UPD", {"OP": "ACK", "OFF": "8640"}, ["CODE"]),
    parse_case("upd_data", "HB1|T=UPD|OP=DATA|OFF=2880|D=6QAAAA+/", "UPD", {"OP": "DATA", "OFF": "2880", "D": "6QAAAA+/"}),
    parse_case("unknown_type", "HB1|T=FUTURE|SEQ=1|X=1", "FUTURE", {"SEQ": "1", "X": "1"}),
    parse_case("set_partial", "HB1|T=SET|SEQ=40|BRIGHT=180|SLEEP=900", "SET", {"SEQ": "40", "BRIGHT": "180", "SLEEP": "900"}, ["SSAVER"]),
    parse_case("wifi_credentials", "HB1|T=WIFI|SEQ=41|SSID=QmVuY2ggTmV0|PASS=c2VjcmV0LXBhc3M=", "WIFI",
               {"SEQ": "41", "SSID": "QmVuY2ggTmV0", "PASS": "c2VjcmV0LXBhc3M="}),
    parse_case("wifi_forget", "HB1|T=WIFI|SEQ=42|SSID=|PASS=", "WIFI", {"SEQ": "42", "SSID": "", "PASS": ""}),
    parse_case("wake_display", "HB1|T=WAKE|SEQ=44", "WAKE", {"SEQ": "44"}),
    parse_case("get_cfg", "HB1|T=GET|SEQ=43|WHAT=CFG", "GET", {"SEQ": "43", "WHAT": "CFG"}),
    parse_case("cfg_from_display", "HB1|T=CFG|BRIGHT=180|SSAVER=300|SLEEP=900|OFFLINE=15|BOOTSCR=60|PARTICLES=90|WIFI=QmVuY2ggTmV0|WIFIPW=1",
               "CFG", {"BRIGHT": "180", "SSAVER": "300", "SLEEP": "900", "OFFLINE": "15", "BOOTSCR": "60",
                       "PARTICLES": "90", "WIFI": "QmVuY2ggTmV0", "WIFIPW": "1"}, ["PASS"]),
    parse_case("part_without_equals", "HB1|T=SYS|SEQ=3|junk|CPU=5.0", "SYS", {"SEQ": "3", "CPU": "5.0"}, ["junk"]),
]
reject = [
    {"name": "legacy_command", "line": "CMD=display_wake"},
    {"name": "legacy_boot", "line": "ESP=BOOT,ID=0A1B2C3D,REASON=POWERON"},
    {"name": "log_line", "line": "I (1234) link: host link up on USB-Serial-JTAG"},
    {"name": "lower_case_prefix", "line": "hb1|T=SYS|SEQ=1"},
    {"name": "wrong_separator", "line": "HB1:T=SYS|SEQ=1"},
]
no_type = [{"name": "frame_without_type", "line": "HB1|SEQ=1|CPU=5.0"}]
sanitize = [
    {"name": "pipe_and_newlines", "in": "web|api\r\nv2", "out": "web/api  v2"},
    {"name": "untouched", "in": "a/b=c;d", "out": "a/b=c;d"},
]
# ---- Version 2 (README "Version 2"): literal lines both halves must produce and read ----
def b64(text):
    import base64
    return base64.b64encode(text.encode("utf-8")).decode("ascii")

V2_DOCKER = [("nginx", 1, "Up 3 days"), ("db/primary", 1, "Up 3 days (healthy)"), ("a;b=c|d", 0, "Exited (0) 2 hours ago")]
V2_VMS = [("win11", "running", 4, 8192, "Running"), ("ubuntu/dev", "paused", 2, 4096, "Paused"),
          ("truenas", "shutoff", 2, 16384, "Shut off"), ("old", "shutoff", None, 1024, "Shut off")]
dock = ";".join(f"{b64(n)},{r},{b64(st)}" for n, r, st in V2_DOCKER)
vms = ";".join(f"{b64(n)},{k},{'' if c is None else c},{'' if m is None else m},{b64(l)}" for n, k, c, m, l in V2_VMS)
v2 = [
    {"name": "hello_v2", "line": "HB1|T=HELLO|SEQ=1|SESSION=7F3A21C0|HOSTNAME=host-a|PWR=RUNNING|PROTO=2|TIME=1796400000|TZ=-360",
     "expect": {"proto": 2, "time": 1796400000, "tz_minutes": -360}},
    {"name": "work_v2", "line": f"HB1|T=WORK|SEQ=3|DOCKEN=1|DOCK={dock}|VMSEN=1|VMS={vms}",
     "expect": {"docker": [{"name": n, "running": bool(r), "status": st} for n, r, st in V2_DOCKER],
                "vms": [{"name": n, "state": k, "vcpus": -1 if c is None else c, "mem_mib": -1 if m is None else m,
                         "label": l} for n, k, c, m, l in V2_VMS]}},
    {"name": "work_v2_empty", "line": "HB1|T=WORK|SEQ=4|DOCKEN=1|DOCK=|VMSEN=0|VMS=",
     "expect": {"docker": [], "vms_enabled": False}},
    {"name": "cmd_docker_stop", "line": f"HB1|T=CMD|ID=7|DO=docker_stop|NAME={b64('db/primary')}",
     "expect": {"id": 7, "verb": "docker_stop", "target": "db/primary"}},
    {"name": "cmd_shutdown", "line": "HB1|T=CMD|ID=8|DO=shutdown", "expect": {"id": 8, "verb": "shutdown", "target": ""}},
    {"name": "ack_ok", "line": f"HB1|T=ACK|ID=7|OK=1|MSG={b64('Stopped db/primary')}",
     "expect": {"id": 7, "ok": True, "msg": "Stopped db/primary"}},
    {"name": "ack_refused", "line": f"HB1|T=ACK|ID=8|OK=0|MSG={b64('Host commands are turned off')}",
     "expect": {"id": 8, "ok": False, "msg": "Host commands are turned off"}},
    {"name": "net_connected", "line": f"HB1|T=NET|STATE=CONNECTED|RSSI=-61|IP=192.0.2.50|SSID={b64('Bench, Net')}",
     "expect": {"state": "CONNECTED", "rssi": -61, "ip": "192.0.2.50", "ssid": "Bench, Net"}},
    {"name": "net_disconnected", "line": f"HB1|T=NET|STATE=DISCONNECTED|REASON=201|SSID={b64('Bench')}",
     "expect": {"state": "DISCONNECTED", "reason": 201, "ssid": "Bench"}},
    {"name": "net_off", "line": "HB1|T=NET|STATE=OFF", "expect": {"state": "OFF"}},
]

frames = {
    "about": "HB1 frame vectors; see contracts/hb1/README.md. build: build_hb1_frame(type, seq, fields) must give line. "
             "parse: line must give type and fields; keys in missing must be absent. reject: not an HB1 frame. "
             "no_type: starts HB1| but has no T, so the Python parser returns None and the display ignores it. "
             "sanitize: the C hb1_sanitize (the Python sender also strips spaces at both ends). "
             "v2: version 2 lines (README \"Version 2\"); the sender must produce each line exactly and the receiver "
             "must read it to expect.",
    "rx_line_max": 4096,
    "build": build_cases, "parse": parse, "reject": reject, "no_type": no_type, "sanitize": sanitize,
    "v2": v2,
}
(out / "frames.json").write_text(json.dumps(frames, indent=2, ensure_ascii=False) + "\n")

status_v012 = {
    "app": "Keystone", "version": "0.1.2", "mac": "02:00:00:00:00:02", "advertiseIp": "192.0.2.20",
    "controllerHost": "192.0.2.1",
    "control": {"adopted": True, "connected": True, "connections": 1, "lastError": None,
                "consoleName": "Console | Lab", "protectVersion": "7.4.114", "commands": {"recognizeKeyFrames": 412}},
    "search": {"connected": True, "lastError": None, "queriesServed": 17, "imageQueriesServed": 3,
               "semanticIndex": {"ready": True, "supported": True}},
    "aiport": {"enabled": False},
    "worker": {"queued": 2, "active": 1, "completed": 398, "failed": 5, "captionConsecutiveFailed": 0,
               "captionLastError": None, "captionLastErrorAt": None, "captionLastSuccessAt": 1796400000000,
               "avgLatencyMs": 4210, "lastLatencyMs": 3875},
    "vision": {"provider": "openai", "model": "qwen2.5-vl-7b/q4", "baseUrl": "http://192.0.2.30:8080/v1",
               "frameLayout": "grid", "maxFrames": 4},
    "cameras": {"cam1": "Camera 1"},
    "acceleration": {"provider": "auto", "activeProviders": {"embeddingsVision": "OpenVINOExecutionProvider",
                                                             "embeddingsText": "CPUExecutionProvider"}},
}
status_offline = {**status_v012, "control": {**status_v012["control"], "connected": False},
                  "worker": {**status_v012["worker"], "captionConsecutiveFailed": 6, "captionLastError": "connect timeout"}}
ai = [
    {"name": "v012_running", "seq": 21, "status": status_v012, "uptime_s": 93784, "vision_ok": True},
    {"name": "v012_vision_offline", "seq": 22, "status": status_offline, "uptime_s": 93814, "vision_ok": False},
    {"name": "empty_status", "seq": 23, "status": {}, "uptime_s": None, "vision_ok": None},
    {"name": "wrong_types", "seq": 24, "status": {"version": 2, "control": "up", "worker": {"completed": True, "failed": -1, "queued": "3"},
                                                  "search": {"queriesServed": 4}}, "uptime_s": None, "vision_ok": None},
]
for c in ai:
    c["line"] = build_hb1_ai_frame(c["status"], c["seq"], uptime_s=c["uptime_s"], vision_ok=c["vision_ok"]).rstrip("\n")

long_desc = "A person in a dark coat walks up the path, stops at the door and leaves a parcel. " * 5
aicap = [
    {"name": "caption", "seq": 31, "event": {"timestamp": 1796400123456, "cameraId": "cam1", "cameraName": "Camera 1",
                                             "eventId": "66a1f0c2e4b0a1b2c3d4e5f6", "description": "A person walks a dog past the gate.",
                                             "tags": ["person", "dog"], "elapsedMs": 3875}},
    {"name": "caption_with_pipe_and_slash", "seq": 32, "event": {"timestamp": 1796400200000, "cameraId": "cam2",
                                             "eventId": "66a1f0c2e4b0a1b2c3d4e5f7", "description": "Car | van / truck in drive",
                                             "tags": ["vehicle"], "elapsedMs": 4102}},
    {"name": "long_description_cut", "seq": 33, "event": {"timestamp": 1796400300000, "cameraName": "Camera 1",
                                             "eventId": "66a1f0c2e4b0a1b2c3d4e5f8", "description": long_desc,
                                             "tags": [], "elapsedMs": 5000}},
    {"name": "missing_fields", "seq": 34, "event": {"eventId": "66a1f0c2e4b0a1b2c3d4e5f9"}},
]
for c in aicap:
    c["line"] = build_hb1_aicap_frame(c["event"], c["seq"]).rstrip("\n")

keystone = {
    "about": "T=AI and T=AICAP vectors; see contracts/hb1/README.md. ai: build_hb1_ai_frame(status, seq, uptime_s, "
             "vision_ok) must give line. aicap: build_hb1_aicap_frame(event, seq) must give line. The status has the "
             "shape Keystone v0.1.2 builds (app.py get_status); addresses are documentation ranges.",
    "ai": ai, "aicap": aicap,
}
(out / "keystone.json").write_text(json.dumps(keystone, indent=2, ensure_ascii=False) + "\n")
# ---- Screenshots (README "Screenshots") ----
def rle_case(name, pixels):
    return {"name": name, "pixels": pixels, "coded": hb1_shot.encode_row(pixels).hex()}

A, B, C, D = 0x0000, 0xFFFF, 0xF800, 0x07E0
rle = [
    rle_case("single", [C]),
    rle_case("two_equal", [C, C]),
    rle_case("two_different", [C, D]),
    rle_case("run_129", [B] * 129),
    rle_case("run_130", [B] * 130),
    rle_case("run_131", [B] * 131),
    rle_case("literal_128", [i * 3 for i in range(128)]),
    rle_case("literal_129", [i * 3 for i in range(129)]),
    rle_case("literal_then_run", [1, 2, 3, 4, 4, 4, 5]),
    rle_case("run_then_literal", [9, 9, 9, 1, 2]),
    rle_case("row_of_456", [A] * 100 + [i & 0xFFFF for i in range(0, 256 * 97, 97)] + [D] * 100),
]
tiny = [A] * 6 + [A, B, A, B, A, B] + [C, C, C, D, B, B] + [0x1234, 0x1234, 0xBEEF, 0x0001, 0x0001, 0x0001]
images = []
for name, px, w, h, page, layers, shot_id, chunk_max, ms in [
    ("tiny_in_chunks", tiny, 6, 4, "HOME", [], 1, 16, 41),
    ("with_layers", [D, D, D, C, C, C], 3, 2, "DOCKER", ["CARD", "TOAST"], 7, 2700, 63),
]:
    images.append({"name": name, "w": w, "h": h, "pixels": px, "page": page, "layers": layers, "id": shot_id,
                   "chunk_max": chunk_max, "ms": ms, "crc": hb1_shot.crc_of(px),
                   "lines": hb1_shot.encode_lines(px, w, h, shot_id=shot_id, page=page, layers=layers,
                                                  chunk_max=chunk_max, ms=ms)})
good = images[0]["lines"]
begin, datas, end = good[0], good[1:-1], good[-1]
bad = [
    {"name": "crc_mismatch", "lines": [begin, *datas, end.replace(images[0]["crc"], "00000000")]},
    {"name": "rows_out_of_order", "lines": [begin, datas[1], datas[0], *datas[2:], end]},
    {"name": "rows_missing", "lines": [begin, *datas[:-1], end]},
    {"name": "short_row", "lines": [begin, "HB1|T=SHOT|OP=DATA|ID=1|Y=0|N=1|D=gQAA", end]},
    {"name": "bytes_left_over", "lines": [begin, "HB1|T=SHOT|OP=DATA|ID=1|Y=0|N=1|D=hAAAAA==", end]},
    {"name": "row_overrun", "lines": [begin, "HB1|T=SHOT|OP=DATA|ID=1|Y=0|N=1|D=hgAA", end]},
    {"name": "error_from_display", "lines": [begin, "HB1|T=SHOT|OP=ERR|ID=1|CODE=BUSY"]},
]
shot = {
    "about": "T=SHOT vectors; see contracts/hb1/README.md \"Screenshots\". get: the host's request (SEQ as sent). "
             "rle: one row's pixels and their RLE16 coding (hex); the display's coder must give exactly this, any "
             "decoder must give the pixels back. images: a picture (pixels row after row, RGB565 as numbers) and the "
             "display's whole answer with DATA lines of at most chunk_max coded bytes; the host must read the lines back "
             "to the pixels, page and layers. bad: answers the host must drop (no picture).",
    "get": "HB1|T=SHOT|SEQ=12|OP=GET",
    "chunk_max": hb1_shot.CHUNK_MAX,
    "rle": rle, "images": images, "bad": bad,
}
(out / "shot.json").write_text(json.dumps(shot, indent=1, ensure_ascii=False) + "\n")
print("ok")
