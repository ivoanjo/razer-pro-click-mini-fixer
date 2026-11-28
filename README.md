# Warning from an actual human: This is AI slop that worked for me. If you break your razer click pro mini, you get to keep both parts. It's kinda bonkers that razer didn't release a firmware upgrade to fix the mouse, I really like this tiny unit. I have 3 of them! Have a nice day ;)

# Razer Pro Click Mini BLE Fixer

A single-file, zero-dependency Python tool for Linux that unwedges broken Bluetooth Low Energy (BLE) pairing on the **Razer Pro Click Mini (`RZ01-03990`)** using an undocumented vendor HID command over the included **2.4 GHz USB dongle (`1532:009A`)**—**without erasing your DPI stages, polling rate, or button bindings**.

---

## What Is Actually Wrong With the Mouse?

There's **three firmware bugs** that cause the widely reported "Bluetooth pairing stops working / won't pair with phones" behavior:

1. **The 8-Bond Lifetime Whitelist Cliff (breaks Android / iOS / RPA devices):**
   - Although the firmware logs `advertising_start: erase_which_bond`, it **never calls `pm_peer_delete()`** when you re-pair a slot. Every pairing over the mouse's lifetime leaks a permanent bond record in Nordic's Flash Data Storage (`FDS`, `0xED000–0xEF000`).
   - Meanwhile, the firmware's `whitelist_set` routine allocates an **8-entry buffer (`MAX_PEERS_WLIST = 8`)** and loads peers starting from `peer_id = 0` upward, stopping at 8 (`0..7`).
   - Once you have paired the mouse **8 times total across its lifetime**, any 9th+ bond (`peer_id >= 8`) is **never added to the `nRF52840` whitelist or IRK resolution table**. Modern phones (Android 14–16, iOS) use rotating Resolvable Private Addresses (RPAs) with an IRK—so the mouse enables strict whitelist filtering containing only old ghost peers `0..7` and silently drops every connection from your phone.
2. **Active-Connection Re-Pair Bug:**
   - If you hold the pairing button while a slot is **actively connected**, the firmware calls `sd_ble_gap_addr_set` *before* `sd_ble_gap_disconnect`. Nordic's SoftDevice rejects address changes while connected (`NRF_ERROR_INVALID_STATE`), the firmware ignores the error, and the mouse advertises on its *old* MAC while saving the *new* MAC offset to flash—breaking the bond on the next sleep/reboot.
3. **4.002-Second Actual Hold Time (not 3 seconds):**
   - The manual says hold the bottom pairing button for 3 seconds, but the firmware waits `3,000 ms` + `1,001` additional 1 ms ticks (**`4.002 seconds`**). Releasing between 3.0s and 4.0s triggers a slot switch instead of pairing mode.

*(Note: Official Razer firmware updates preserve the `FDS` flash region to avoid losing pairings, and Synapse's "Factory Reset" only resets DPI/button settings—neither clears the leaked BLE bond records.)*

---

## How This Tool Fixes It

The mouse firmware contains an undocumented **2.4 GHz-only** vendor HID subcommand (**`Class 0x00, Command 0x0B, data[0] = 0x02`**) that:
1. Synchronously erases all three 4 KB Nordic `FDS` BLE bond pages (`0xED000–0xEF000`) to `0xFF` and verifies them via CRC-16 (`0x0FE1`).
2. Resets the 3 BLE slot MAC-offset counters (`0, 1, 2`) and active BLE slot (`0`).
3. **Leaves everything else intact:**
   - `0x8B000`: 2.4 GHz dongle pairing key & serial (untouched)
   - `0x8C000`: Global settings (sleep timer, low-battery threshold)
   - `0x8D000`: DPI stages, active DPI stage, polling rate, lift-off calibration, and all 9 normal + 9 Hypershift button bindings (untouched)

> **Why this script must be careful with routing:**
> On the 2.4 GHz dongle (`1532:009A`), `Class 0x00` commands are checked locally by the dongle first.
> - `data[0] = 0x01` **erases the dongle's own 2.4 GHz pairing flash** and factory-resets the mouse—**this script never sends `0x01`**.
> - `data[0] = 0x02` is ignored locally by the dongle and tunneled over 2.4 GHz RF to the mouse.
> - `transaction_id` must have bit 7 = `0` (`0x1F`) so the 2-device HyperSpeed dongle routes to **Slot 0 (mouse)** rather than Slot 1 (optional keyboard, which `0xFF` would target).

---

## Usage (Linux)

### 1. Plug in the 2.4 GHz Dongle
Remove the tiny USB-A dongle from under the mouse's magnetic top cover, plug it into your PC, and slide the bottom switch on the mouse to **`2.4`**.

### 2. Grant `hidraw` Permissions (Optional, avoids `sudo`)
Add a udev rule for the dongle (`1532:009A`):

```bash
echo 'SUBSYSTEM=="hidraw", ATTRS{idVendor}=="1532", ATTRS{idProduct}=="009a", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/99-razer-proclick-mini.rules
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=hidraw
```

### 3. Back Up Your Settings (Read-Only)
Wiggle the mouse so it's awake, then run:

```bash
python3 razer_proclick_fixer.py backup
```

This verifies Slot 0 is online and saves your DPI stages, polling rate, sleep timer, and all 18 button/Hypershift mappings to `./settings_backup.json`.

### 4. Wipe the BLE Bond Table
Keep the mouse **completely stationary** for ~2 seconds after running this so it flushes the updated BLE slot counters cleanly:

```bash
python3 razer_proclick_fixer.py wipe-ble --confirm-ble-wipe
```

The script verifies `status == 0x02` and re-reads all settings to confirm zero data loss.

### 5. Re-Pair Your Devices
1. **Before switching the mouse back to `BT`:** Forget/Remove `"ProClick M"` / `"ProClickM"` from Bluetooth settings on all previously paired PCs and phones (since the wipe resets slot MACs back to `base_mac + {0, 1, 2}`).
2. Slide the mouse switch **`2.4 → OFF → BT`**.
3. Pair each slot cleanly (tap to pick Blue/Green/Yellow, then **hold for 4.5–5 seconds** until it double-blinks).

---

## Avoiding the Bug Going Forward
- **Always pair from a disconnected state:** Turn Bluetooth off (or Forget the mouse) on the old device *before* holding the pairing button on that slot. Never hold the pairing button while actively connected.
- **Hold for 4.5–5 seconds** (not 3s).
- Every ~8 total pairings across all slots, re-run `backup` + `wipe-ble --confirm-ble-wipe` over the 2.4 GHz dongle.

---

## Compatibility & Disclaimer
- Audited against **Razer Pro Click Mini (`RZ01-03990`, dongle `1532:009A`, BLE `1532:009B`) firmware `v1.01.00_r1`**.
- Use at your own risk. Always run `backup` first to confirm the script communicates cleanly with your dongle before running `wipe-ble`.
