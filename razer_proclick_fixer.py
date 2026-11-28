#!/usr/bin/env python3
"""
Razer Pro Click Mini (RZ01-03990) 2.4 GHz Dongle Settings Backup & BLE NVRAM Wipe Tool.

Requires Python 3 standard library only (Linux hidraw).
Protocol verified against Pro Click Mini v1.01.00_r1 mouse & dongle firmware:
- Targets USB Interface 0 (bInterfaceNumber == 00) of 1532:009A via HIDIOCSFEATURE(91) / HIDIOCGFEATURE(91).
- Uses transaction_id = 0x1F (bit 7 = 0 -> RF Slot 0 for mouse).
- `backup`: Read-only dump of persistent mouse settings (0x8C000 / 0x8D000) to JSON.
- `wipe-ble --confirm-ble-wipe`: Sends Class 0x00, Cmd 0x0B, data[0] = 0x02 to erase ONLY
  the 3 Nordic FDS BLE bond flash pages (0xED000..0xEF000) and reset BLE slot counters.
"""

import argparse
import fcntl
import glob
import json
import os
import struct
import sys
import time

VID = "00001532"
PID = "0000009A"


def _ioc(ioc_dir, ioc_type, nr, size):
    return (ioc_dir << 30) | (size << 16) | (ord(ioc_type) << 8) | nr


HIDIOCSFEATURE_91 = _ioc(3, "H", 0x06, 91)
HIDIOCGFEATURE_91 = _ioc(3, "H", 0x07, 91)

TX_ID_SLOT0 = 0x1F  # Bit 7 MUST be 0 (Slot 0 = Pro Click Mini mouse)


def find_dongle_hidraw():
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(path, "device", "uevent")
        if not os.path.exists(uevent_path):
            continue
        with open(uevent_path, "r") as f:
            uevent = f.read()
        if f"HID_ID=0003:{VID}:{PID}" not in uevent:
            continue
        iface_path = os.path.join(path, "device", "..", "bInterfaceNumber")
        if os.path.exists(iface_path):
            with open(iface_path, "r") as f:
                iface = f.read().strip()
            if iface == "00":
                return "/dev/" + os.path.basename(path)
    return None


def build_razer_report(tx_id, data_size, cmd_class, cmd_id, args=b""):
    buf = bytearray(90)
    buf[0] = 0x00  # status
    buf[1] = tx_id
    buf[2] = 0x00  # remaining packets
    buf[3] = 0x00
    buf[4] = 0x00  # protocol type
    buf[5] = data_size
    buf[6] = cmd_class
    buf[7] = cmd_id
    if len(args) > 80:
        raise ValueError("args too long")
    buf[8 : 8 + len(args)] = args
    crc = 0
    for b in buf[2:88]:
        crc ^= b
    buf[88] = crc
    buf[89] = 0x00
    return bytes(buf)


def send_command(fd, tx_id, data_size, cmd_class, cmd_id, args=b"", timeout_ms=600, poll_ms=25):
    pkt = build_razer_report(tx_id, data_size, cmd_class, cmd_id, args)
    out_buf = bytearray(b"\x00" + pkt)  # Report ID 0x00 + 90 bytes
    fcntl.ioctl(fd, HIDIOCSFEATURE_91, out_buf)

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while True:
        time.sleep(poll_ms / 1000.0)
        in_buf = bytearray(91)
        in_buf[0] = 0x00
        fcntl.ioctl(fd, HIDIOCGFEATURE_91, in_buf)
        resp = bytes(in_buf[1:])
        if resp[0] != 0x01:  # 0x01 = BUSY
            return resp
        if time.monotonic() >= deadline:
            return resp


def check_dongle_slot0(fd):
    # Local dongle query: Class 0x00, Cmd 0xBF
    resp = send_command(fd, 0x00, 0x07, 0x00, 0xBF, timeout_ms=300, poll_ms=10)
    if resp[0] != 0x02:
        raise RuntimeError(f"Dongle slot query (0x00/0xBF) failed with status 0x{resp[0]:02x}")
    return {
        "num_slots": resp[8],
        "slot0_online": resp[9],
        "slot0_pid": f"0x{(resp[10] << 8) | resp[11]:04x}",
        "slot1_online": resp[12],
        "slot1_pid": f"0x{(resp[13] << 8) | resp[14]:04x}",
    }


def read_all_settings(fd):
    info = {}

    def q(name, data_size, cmd_class, cmd_id, args=b""):
        resp = send_command(fd, TX_ID_SLOT0, data_size, cmd_class, cmd_id, args)
        info[name] = {
            "status": resp[0],
            "data_size": resp[5],
            "raw_hex": resp[8 : 8 + max(data_size, resp[5])].hex(),
        }
        return resp

    fw_r = q("fw_version", 0x02, 0x00, 0x81)
    ser_r = q("serial", 0x16, 0x00, 0x82)
    poll_r = q("polling_rate_persistent", 0x01, 0x00, 0x85, b"\x01")
    q("polling_rate_alt", 0x01, 0x00, 0xB3)
    dpi_act_r = q("dpi_active_stage", 0x01, 0x04, 0x80)
    dpi_tbl_r = q("dpi_stages", 0x26, 0x04, 0x86, b"\x01")
    bat_r = q("battery", 0x02, 0x07, 0x80)
    lowbat_r = q("low_battery_threshold", 0x01, 0x07, 0x81)
    sleep_r = q("sleep_timeout", 0x02, 0x07, 0x83)
    q("liftoff", 0x08, 0x07, 0x8D, b"\x01")

    buttons = {}
    for layer in (0, 1):
        layer_name = "normal" if layer == 0 else "hypershift"
        buttons[layer_name] = {}
        for btn_id in range(1, 10):
            resp = send_command(
                fd, TX_ID_SLOT0, 0x0A, 0x02, 0x8C, bytes([0x01, btn_id, layer])
            )
            buttons[layer_name][str(btn_id)] = {
                "status": resp[0],
                "raw_hex": resp[8 : 8 + 10].hex(),
            }
    info["buttons"] = buttons

    summary = {}
    if fw_r[0] == 0x02:
        summary["firmware_version"] = f"{fw_r[8]}.{fw_r[9]:02d}"
    if ser_r[0] == 0x02:
        summary["serial"] = ser_r[8:30].split(b"\x00", 1)[0].decode("ascii", errors="replace")
    if poll_r[0] == 0x02:
        hz_map = {0x01: "1000 Hz", 0x02: "500 Hz", 0x08: "125 Hz"}
        summary["polling_rate"] = hz_map.get(poll_r[8], f"0x{poll_r[8]:02x}")
    if bat_r[0] == 0x02:
        summary["battery_raw"] = f"{bat_r[9]} / 255 ({round(bat_r[9] * 100 / 255)}%)"
    if lowbat_r[0] == 0x02:
        summary["low_battery_threshold_raw"] = lowbat_r[8]
    if sleep_r[0] == 0x02:
        summary["idle_sleep_seconds"] = struct.unpack(">H", sleep_r[8:10])[0]
    if dpi_act_r[0] == 0x02:
        summary["active_dpi_stage_index"] = dpi_act_r[8]
    if dpi_tbl_r[0] == 0x02:
        num_stages = dpi_tbl_r[10]
        stages = []
        off = 11
        for _ in range(min(num_stages, 5)):
            if off + 7 <= len(dpi_tbl_r):
                sid = dpi_tbl_r[off]
                x, y = struct.unpack(">HH", dpi_tbl_r[off + 1 : off + 5])
                stages.append({"stage": sid, "x_dpi": x, "y_dpi": y})
                off += 7
        summary["dpi_stages_count"] = num_stages
        summary["dpi_active_from_table"] = dpi_tbl_r[9]
        summary["dpi_stages"] = stages

    return {"summary": summary, "raw": info}


def main():
    parser = argparse.ArgumentParser(
        description="Back up Razer Pro Click Mini settings and wipe wedged BLE bond flash via the 2.4 GHz dongle."
    )
    parser.add_argument("action", choices=["backup", "wipe-ble"])
    parser.add_argument(
        "--confirm-ble-wipe",
        action="store_true",
        help="Required confirmation flag to erase the mouse's 3 BLE bond flash pages.",
    )
    parser.add_argument(
        "--backup-file",
        default="settings_backup.json",
        help="Path to save/verify the settings backup JSON (default: ./settings_backup.json).",
    )
    args = parser.parse_args()

    dev = find_dongle_hidraw()
    if not dev:
        print("ERROR: Razer Pro Click Mini 2.4 GHz dongle (1532:009A, interface 00) not found.", file=sys.stderr)
        sys.exit(1)
    print(f"Found dongle Interface 0: {dev}")

    fd = os.open(dev, os.O_RDWR)
    try:
        slot_info = check_dongle_slot0(fd)
        print("Dongle slot status:", json.dumps(slot_info))
        if slot_info["slot0_online"] != 1:
            print("ERROR: Mouse is not online on Slot 0 (wiggle/click the mouse in 2.4 mode and retry).", file=sys.stderr)
            sys.exit(2)

        if args.action == "backup":
            data = read_all_settings(fd)
            with open(args.backup_file, "w") as f:
                json.dump(data, f, indent=2)
            print("Saved backup to:", args.backup_file)
            print("Settings summary:", json.dumps(data["summary"], indent=2))

        elif args.action == "wipe-ble":
            if not args.confirm_ble_wipe:
                print("Refusing to wipe without --confirm-ble-wipe", file=sys.stderr)
                sys.exit(3)
            if not os.path.exists(args.backup_file):
                print("ERROR: Run 'backup' first before 'wipe-ble'.", file=sys.stderr)
                sys.exit(4)
            with open(args.backup_file, "r") as f:
                before = json.load(f)

            print("Sending Class 0x00, Cmd 0x0B, data[0] = 0x02 (BLE FDS wipe ONLY)...")
            resp = send_command(fd, TX_ID_SLOT0, 0x01, 0x00, 0x0B, b"\x02", timeout_ms=800, poll_ms=25)
            print(f"Wipe response status: 0x{resp[0]:02x} (expected 0x02)")
            if resp[0] != 0x02:
                print("ERROR: Wipe command did not return success (0x02).", file=sys.stderr)
                sys.exit(5)

            print("Waiting 1.5s with mouse stationary for 0x8C000 flash flush...")
            time.sleep(1.5)

            after = read_all_settings(fd)
            diffs = []
            for k, v in before["raw"].items():
                if after["raw"].get(k) != v:
                    diffs.append((k, v, after["raw"].get(k)))
            if diffs:
                print("DIFFERENCES DETECTED AFTER WIPE:")
                for k, bv, av in diffs:
                    print(f"  {k}: before={bv} | after={av}")
            else:
                print("VERIFIED: 100% of settings and button bindings are identical after BLE wipe.")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
