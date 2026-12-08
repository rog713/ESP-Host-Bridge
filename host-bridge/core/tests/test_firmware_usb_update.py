"""The USB update sender, crash-record reader and recovery commands (esp_host_bridge/firmware_usb.py) against a fake
display that answers as firmware/app/main/link/update_rx.c and core_tx.c do: frames wait at the display until it
reads them, every DATA gets an answer with the offset wanted and FOR (the offset it answers), in order."""

from __future__ import annotations

import base64
import hashlib
import random
import tempfile
import unittest
import zlib
from collections import deque
from pathlib import Path

from esp_host_bridge import firmware_usb as fw

CHUNK = 2880


def frame(kind: str, **fields: str) -> str:
    return "|".join([f"HB1|T={kind}"] + [f"{k}={v}" for k, v in fields.items()])


class FakeDisplay:
    """update_rx.c's rules. Frames written wait in `inbox` (the display's receive buffer) and are taken one by one
    when the host reads. Faults by offset, each once: damage (refused), splice (bytes changed, CRC catches it), lose
    (the frame never arrives), lose_ack (the answer never arrives), refuse_always (a frame refused every time)."""

    def __init__(self, win=3, damage=(), splice=(), lose=(), lose_ack=(), refuse_always=(), with_for=True,
                 check_crc=True) -> None:
        self.win, self.with_for, self.check_crc = win, with_for, check_crc
        self.damage, self.splice, self.lose = set(damage), set(splice), set(lose)
        self.lose_ack, self.refuse_always = set(lose_ack), set(refuse_always)
        self.inbox: deque[str] = deque()
        self.out: deque[str] = deque()
        self.data = bytearray()
        self.size = 0
        self.sha = ""
        self.active = False
        self.frames = 0
        self.max_inbox = 0
        self.aborted = False
        self.crash: bytes | None = None
        self.log_lines = False

    def write_line(self, text: str) -> None:
        self.inbox.append(text)
        self.max_inbox = max(self.max_inbox, sum(1 for t in self.inbox if "OP=DATA" in t))

    def read_line(self, timeout: float):
        while not self.out and self.inbox:
            self._take(self.inbox.popleft())
        return self.out.popleft() if self.out else None

    def _say(self, line: str) -> None:
        if self.log_lines:
            self.out.append("I (1234) link: a log line in between")
        self.out.append(line)

    def _take(self, text: str) -> None:
        f = dict(p.split("=", 1) for p in text.split("|")[1:] if "=" in p)
        if f["T"] == "UPD":
            self._upd(f)
        elif f["T"] == "CORE":
            self._core(f)

    def _upd(self, f) -> None:
        op = f["OP"]
        if op == "BEGIN":
            self.size, self.sha, self.data, self.active = int(f["SIZE"]), f["SHA"], bytearray(), True
            win = f"|WIN={self.win}" if self.win else ""
            self._say(f"HB1|T=UPD|OP=READY|SLOT=ota_0|CHUNK={CHUNK}|OFF=0{win}")
        elif op == "DATA":
            off = int(f["OFF"])
            self.frames += 1
            if off in self.lose:
                self.lose.discard(off)
                return
            payload = base64.b64decode(f["D"])
            if off in self.damage:
                self.damage.discard(off)
                payload = b""
            if off in self.splice:
                self.splice.discard(off)
                payload = payload[:-10] + bytes(10)
            want = min(CHUNK, self.size - len(self.data))
            crc_ok = not self.check_crc or ("CRC" in f and int(f["CRC"], 16) == zlib.crc32(payload) & 0xFFFFFFFF)
            if off == len(self.data) and len(payload) == want and crc_ok and off not in self.refuse_always:
                self.data += payload
            if off in self.lose_ack:
                self.lose_ack.discard(off)
                return
            extra = f"|FOR={off}" if self.with_for else ""
            self._say(f"HB1|T=UPD|OP=ACK|OFF={len(self.data)}{extra}")
        elif op == "END":
            if len(self.data) != self.size:
                self._say("HB1|T=UPD|OP=ERR|CODE=SHORT|OFF=0")
            elif hashlib.sha256(self.data).hexdigest() != self.sha:
                self._say("HB1|T=UPD|OP=ERR|CODE=SHA|OFF=0")
            else:
                self._say(f"HB1|T=UPD|OP=DONE|SLOT=ota_0|SHA={self.sha}")
        elif op == "ABORT":
            self.aborted = True
            self._say("HB1|T=UPD|OP=ABORTED")

    def _core(self, f) -> None:
        if f["OP"] == "GET":
            if self.crash is None:
                self._say("HB1|T=CORE|OP=NONE")
                return
            self._say(f"HB1|T=CORE|OP=BEGIN|SIZE={len(self.crash)}|SHA={hashlib.sha256(self.crash).hexdigest()}")
            for off in range(0, len(self.crash), 2700):
                self._say(f"HB1|T=CORE|OP=DATA|OFF={off}|D={base64.b64encode(self.crash[off:off + 2700]).decode()}")
            self._say("HB1|T=CORE|OP=END")
        elif f["OP"] == "ERASE":
            if self.crash is not None and f.get("SHA") != hashlib.sha256(self.crash).hexdigest():
                self._say("HB1|T=CORE|OP=ERR|CODE=CHANGED")
                return
            self.crash = None
            self._say("HB1|T=CORE|OP=ERASED")


def image(n: int) -> bytes:
    return random.Random(n).randbytes(n)


class FastTimeouts(unittest.TestCase):
    def setUp(self) -> None:
        self._old = (fw.ACK_WAIT_S, fw.NO_PROGRESS_S)
        fw.ACK_WAIT_S, fw.NO_PROGRESS_S = 0.01, 0.5

    def tearDown(self) -> None:
        fw.ACK_WAIT_S, fw.NO_PROGRESS_S = self._old


class UpdateTests(FastTimeouts):
    def check(self, disp: FakeDisplay, img: bytes, window: int = 3) -> fw.UpdateResult:
        result = fw.send_update(disp, img, frame)
        self.assertEqual(bytes(disp.data), img)
        self.assertLessEqual(disp.max_inbox, window, "more frames waiting at the display than its WIN")
        return result

    def test_clean_update_keeps_frames_in_flight(self) -> None:
        img = image(CHUNK * 50 + 123)
        disp = FakeDisplay()
        result = self.check(disp, img)
        self.assertEqual((result.resends, result.window, disp.frames), (0, 3, 51))
        self.assertEqual(disp.max_inbox, 3)

    def test_damaged_spliced_and_lost_frames(self) -> None:
        for faults in ({"damage": {CHUNK * 7, CHUNK * 20}}, {"splice": {CHUNK * 9}}, {"lose": {CHUNK * 12}},
                       {"lose_ack": {CHUNK * 5}}, {"lose_ack": {CHUNK * 29}}, {"lose": {0}}, {"damage": {CHUNK * 29}}):
            with self.subTest(faults):
                self.check(FakeDisplay(**faults), image(CHUNK * 30))

    def test_lost_last_answers_still_end_in_success(self) -> None:
        # The display took the last frames but their answers were lost: the resent copies are answered after END is
        # sent, and those answers must not be read as END's reply.
        img = image(CHUNK * 6)
        result = self.check(FakeDisplay(lose_ack={CHUNK * 4, CHUNK * 5}), img)
        self.assertGreaterEqual(result.resends, 1)

    def test_without_for_and_without_win(self) -> None:
        self.check(FakeDisplay(with_for=False, damage={CHUNK * 3}), image(CHUNK * 10))
        disp = FakeDisplay(win=0, damage={CHUNK * 2})
        self.check(disp, image(CHUNK * 6), window=1)
        self.assertEqual(disp.max_inbox, 1)

    def test_a_display_ignoring_crc_is_caught_at_end_and_told_to_abort(self) -> None:
        disp = FakeDisplay(splice={CHUNK * 9}, check_crc=False)
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(disp, image(CHUNK * 20), frame)
        self.assertEqual(caught.exception.code, "SHA")
        while disp.inbox or disp.out:   # the display takes what is left in its buffer
            disp.read_line(0)
        self.assertTrue(disp.aborted)

    def test_a_frame_refused_every_time_gives_up(self) -> None:
        disp = FakeDisplay(refuse_always={CHUNK * 4})
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(disp, image(CHUNK * 10), frame)
        self.assertIn(caught.exception.code, ("REFUSED", "TIMEOUT"))
        while disp.inbox or disp.out:   # the display takes what is left in its buffer
            disp.read_line(0)
        self.assertTrue(disp.aborted)

    def test_log_lines_between_answers(self) -> None:
        disp = FakeDisplay()
        disp.log_lines = True
        self.check(disp, image(CHUNK * 8))

    def test_refusal_silence_and_bad_answers(self) -> None:
        class Refuses(FakeDisplay):
            def _upd(self, f):
                self._say("HB1|T=UPD|OP=ERR|CODE=NOSLOT|OFF=0")
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(Refuses(), image(100), frame)
        self.assertEqual(caught.exception.code, "NOSLOT")

        class Silent(FakeDisplay):
            def _upd(self, f):
                if f["OP"] == "BEGIN":
                    super()._upd(f)
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(Silent(), image(CHUNK * 3), frame)
        self.assertEqual(caught.exception.code, "TIMEOUT")

        class WantsTooMuch(FakeDisplay):
            def _upd(self, f):
                if f["OP"] == "DATA":
                    self._say(f"HB1|T=UPD|OP=ACK|OFF={10 ** 9}|FOR={f['OFF']}")
                else:
                    super()._upd(f)
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(WantsTooMuch(), image(CHUNK * 3), frame)
        self.assertEqual(caught.exception.code, "ARGS")

        class OtherImage(FakeDisplay):
            def _upd(self, f):
                if f["OP"] == "END":
                    self._say("HB1|T=UPD|OP=DONE|SLOT=ota_0|SHA=" + "0" * 64)
                else:
                    super()._upd(f)
        with self.assertRaises(fw.UpdateError) as caught:
            fw.send_update(OtherImage(), image(CHUNK * 2), frame)
        self.assertEqual(caught.exception.code, "SHA")

    def test_progress_reaches_the_end(self) -> None:
        seen = []
        fw.send_update(FakeDisplay(), image(CHUNK * 4), frame, progress=lambda a, b: seen.append((a, b)))
        self.assertEqual(seen[-1], (CHUNK * 4, CHUNK * 4))

    def test_image_build_id_is_devs_build(self) -> None:
        img = bytearray(400)
        img[0xB0:0xB8] = bytes.fromhex("0ff3d948d57bd09e")
        self.assertEqual(fw.image_build_id(bytes(img)), "0ff3d948d57bd09e")
        self.assertEqual(fw.image_build_id(b"short"), "")


class CrashRecordTests(unittest.TestCase):
    def test_read_check_and_erase_by_sha(self) -> None:
        disp = FakeDisplay()
        self.assertIsNone(fw.read_crash_record(disp, frame, timeout=0.1))
        disp.crash = image(70000)
        disp.log_lines = True
        record, sha = fw.read_crash_record(disp, frame, timeout=0.1)
        self.assertEqual(record, disp.crash)
        disp.crash = image(5000)   # a newer crash between reading and erasing stays
        self.assertFalse(fw.erase_crash_record(disp, frame, sha, timeout=0.1))
        self.assertIsNotNone(disp.crash)
        self.assertTrue(fw.erase_crash_record(disp, frame, hashlib.sha256(disp.crash).hexdigest(), timeout=0.1))
        self.assertIsNone(fw.read_crash_record(disp, frame, timeout=0.1))

    def test_damaged_short_and_refused_records(self) -> None:
        disp = FakeDisplay()
        disp.crash = image(5000)
        real = disp._core

        def corrupt(f):
            real(f)
            if f["OP"] == "GET":
                disp.out[1] = disp.out[1][:-8] + "AAAAAAAA"
        disp._core = corrupt
        with self.assertRaises(fw.UpdateError) as caught:
            fw.read_crash_record(disp, frame, timeout=0.1)
        self.assertEqual(caught.exception.code, "SHA")

        class Damaged(FakeDisplay):
            def _core(self, f):
                self._say("HB1|T=CORE|OP=ERR|CODE=DAMAGED")
        with self.assertRaises(fw.UpdateError) as caught:
            fw.read_crash_record(Damaged(), frame, timeout=0.1)
        self.assertEqual(caught.exception.code, "DAMAGED")


class RecoveryTests(unittest.TestCase):
    def archive(self, tmp: str) -> Path:
        build = Path(tmp)
        for name in ("bootloader.bin", "partition-table.bin", "ota_data_initial.bin", "host_key.bin"):
            (build / name).write_bytes(name.encode())
        (build / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256((build / n).read_bytes()).hexdigest()}  {n}\n"
            for n in ("bootloader.bin", "partition-table.bin", "ota_data_initial.bin", "host_key.bin")))
        return build

    def test_addresses_follow_partitions_csv(self) -> None:
        csv = Path(__file__).resolve().parents[3] / "firmware" / "app" / "partitions.csv"
        rows = {r.split(",")[0].strip(): int(r.split(",")[3], 16) for r in csv.read_text().splitlines()
                if r.strip() and not r.startswith("#")}
        layout = dict((name, addr) for addr, name in fw.RECOVERY_LAYOUT)
        self.assertEqual(layout["ota_data_initial.bin"], rows["otadata"])
        self.assertEqual(layout["host_key.bin"], rows["ota_0"])
        self.assertEqual(fw.NVS_REGION[0], rows["nvs"])

    def test_command_keeps_nvs_and_the_bootloader_unless_asked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            build = self.archive(tmp)
            fw.check_archive(build, with_bootloader=True)
            cmd = fw.recovery_command(["esptool"], "/dev/ttyACM0", build)
            self.assertIn("watchdog_reset", cmd)
            self.assertEqual(cmd[cmd.index("write_flash") + 1::2], ["0x8000", "0x9000", "0x20000"])
            cmd = fw.recovery_command(["esptool"], "/dev/ttyACM0", build, with_bootloader=True)
            self.assertEqual(cmd[cmd.index("write_flash") + 1::2][0], "0x0")
            erase = fw.erase_settings_command(["esptool"], "/dev/ttyACM0")
            self.assertEqual(erase[-3:], ["erase_region", "0xc000", "0x14000"])
            (build / "host_key.bin").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                fw.check_archive(build)

    def test_first_install_clears_esphome_leftovers_then_writes_everything(self) -> None:
        csv = Path(__file__).resolve().parents[3] / "firmware" / "app" / "partitions.csv"
        rows = {r.split(",")[0].strip(): (int(r.split(",")[3], 16), int(r.split(",")[4], 16))
                for r in csv.read_text().splitlines() if r.strip() and not r.startswith("#")}
        self.assertEqual(fw.COREDUMP_REGION, rows["coredump"])
        with tempfile.TemporaryDirectory() as tmp:
            build = self.archive(tmp)
            nvs, core, write = fw.first_install_commands(["esptool"], "/dev/ttyACM0", build)
            self.assertEqual(nvs[-3:], ["erase_region", "0xc000", "0x14000"])
            self.assertEqual(core[-3:], ["erase_region", "0xe20000", "0x40000"])
            self.assertEqual(write[write.index("write_flash") + 1::2], ["0x0", "0x8000", "0x9000", "0x20000"])
            self.assertIn("watchdog_reset", write)
            reset = fw.reset_command(["esptool"], "/dev/ttyACM0")
            self.assertEqual(reset[reset.index("--after") + 1], "watchdog_reset")

    def test_partition_table_must_match(self) -> None:
        self.assertTrue(fw.same_partition_table(b"\xaa\x50" + b"x" * 100, b"\xaa\x50" + b"x" * 100 + b"\xff" * 50))
        self.assertFalse(fw.same_partition_table(b"\xaa\x50" + b"x" * 100, b"\xaa\x50" + b"y" * 100))


if __name__ == "__main__":
    unittest.main()
