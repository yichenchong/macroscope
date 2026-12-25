# Macroscope

A Windows tray companion that shows an annotated map of your macro pad and runs macros stored on your PC. It shows the current layer on a shortcut press, while the shortcut is held, or when your pad sends a layer-switch shortcut.

## Run on Windows

On 64-bit Windows, run `Macroscope-Setup.exe` to install for your Windows account and add a Start menu shortcut. Python is not required on an installed machine. To run from source instead, use Python 3.11 or later with Tcl/Tk and double-click `run_macroscope.pyw`, or run `pythonw run_macroscope.pyw`.

Look for **Macroscope** in the notification area; it may be under the hidden-icons arrow. To launch the tray app at sign-in, select **Start at sign-in** during setup or toggle **Start with Windows** in the tray menu.

Left-click the tray icon or select **Show layout** from its context menu to pin the overlay. Use **Previous**, **Next**, or the arrow keys to browse. **Active layer** returns to the layer currently reported by the pad. Browsing never sends anything back to the pad. Close the overlay with **Close**, **Esc**, or **Hide overlay** in the tray menu.

## Set up the pad

The included layout and annotations are examples, not assignments made to your pad. Open **Settings** from the tray to edit them.

| Default shortcut | What to program on the pad |
| --- | --- |
| `F13` | A dedicated show-layout key. In **Timed** mode, a tap shows the overlay for the set duration; in **While held** mode, the pad must send key-down on press and key-up on release. |
| `F14` | A tap whenever the pad enters **Layer 1**. |
| `F15` | A tap whenever the pad enters **Layer 2**. |

Use a different shortcut for each layer, including the return to your base layer. For a momentary layer, report the destination both when pressing the layer key and when releasing it. The first configured layer is assumed active when the app starts. For other layers to display automatically, the pad or its configuration software must be able to emit a Windows keyboard shortcut on each transition. Internal-only layer changes are invisible to Windows; the tray preview still works with no signals configured.

The shortcuts are global: the same shortcut sent from another keyboard also works, and Windows reserves registered shortcuts while Macroscope runs. Use dedicated chords rather than shortcuts you need in other apps. A blank shortcut disables that trigger. The timed show and layer-switch durations are independent and are configured in milliseconds.

## Edit layouts

In **Settings**, each line is a physical row; `|` separates keys. Write `ID: Annotation` to put an action on a key, or just `ID` to display the key name. An empty cell represents a gap. Enclose an entire cell in double quotes if the annotation contains `|`.

```text
M0: Copy | M1: Paste | M2: Undo
M3: Find |          | "M4: Toggle A | B"
```

Settings are saved to `%LOCALAPPDATA%\Macroscope\settings.json`. Annotations are display-only; create PC actions separately in **Macros**.

## Run macros stored on the PC

1. Make your pad emit a **vendor-defined Raw HID input report** for every host-macro key. Give each distinct key or layer/key combination a stable report and emit it once per press, not on release or repeat.
2. Open **Macros** in the tray and click **New**. Add and order **Shortcut**, **Type text**, and **Wait** actions.
3. Select the pad, click **Learn**, and press the physical key. Repeat to assign another key to the same macro. Click **Save**.

Macroscope learns reports as opaque bytes; you don't need to type a report ID, VID/PID, or byte sequence. It matches the entire learned report **and** the Windows HID interface it came from. A normal keyboard-only pad won't appear in the device list. If Windows gives the pad a new interface path after moving it to a different USB port, re-learn its keys. Use the same report on multiple layers only when those keys should run the same macro.

Macros are saved in `%LOCALAPPDATA%\Macroscope\macros.json`, not on the pad, and editing them does not require reflashing. Keyboard input goes to the foreground app; Windows may block input into a higher-privilege app. Macros do not run while a Macroscope editor is open. Text is stored in plain JSON, so don't use it to store passwords.

### QMK example

Enable `RAW_ENABLE = yes` in your keymap's `rules.mk`. Reserve custom keycodes and place them on the desired keys. If your keymap already defines `process_record_user` or custom keycodes, merge these cases into those definitions:

```c
#include "raw_hid.h"

enum custom_keycodes {
    HOST_1 = SAFE_RANGE,
    HOST_2,
};

bool process_record_user(uint16_t keycode, keyrecord_t *record) {
    uint8_t slot;
    switch (keycode) {
        case HOST_1: slot = 1; break;
        case HOST_2: slot = 2; break;
        default: return true;
    }

    if (record->event.pressed) {
        uint8_t report[32] = {0x4D, 0x53, slot};
        raw_hid_send(report, sizeof(report));
    }
    return false;
}
```

The slot numbers only identify physical triggers. Assign and change their actions in Macroscope. Your existing layer-change shortcuts still drive the overlay independently.

### Assign keys in Vial

On a Vial-capable pad, you can use the stock Vial GUI to decide **which physical key on which layer** sends each host-macro report. The firmware must expose the actions once: change `HOST_1 = SAFE_RANGE` in the example to `HOST_1 = QK_KB_0` (or extend your existing custom-keycode enum) and add matching entries in the same order to the device's `vial.json`:

```json
"customKeycodes": [
  {"name": "Host 1", "title": "Send Macroscope trigger 1", "shortName": "HOST 1"},
  {"name": "Host 2", "title": "Send Macroscope trigger 2", "shortName": "HOST 2"}
]
```

After flashing that firmware once, assign **Host 1** and **Host 2** from Vial's **User** tab. Close Vial before learning or testing the reports in Macroscope if the firmware shares Vial's Raw HID interface. Vial saves the physical key assignments to the pad; Macroscope saves the macro steps on the PC. You can change either in its GUI without reflashing. See [Vial's custom keycode guide](https://get.vial.today/docs/custom_keycode.html) for the firmware-side setup.

## Build the Windows installer

Install Python 3.11+ and NSIS 3 on Windows, then run:

```powershell
.\build.ps1
```

The output is `dist\Macroscope-Setup.exe`. The **Windows installer** GitHub Actions workflow can also build it on demand. Quit Macroscope from the tray before upgrading or uninstalling. Uninstall removes startup registration and the app but keeps your layouts and macros.

Run tests with `py -m unittest discover -s tests -v` (or `python3 -m unittest discover -s tests -v` on Linux).
