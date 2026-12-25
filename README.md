# Macroscope

A Windows tray companion that shows an annotated map of your macro pad. It shows the current layer on a shortcut press, while the shortcut is held, or when your pad sends a layer-switch shortcut.

## Run on Windows

Install Python 3.11 or later with Tcl/Tk enabled (included by default in the Windows installer). Double-click `run_macroscope.pyw`, or launch it with `pythonw run_macroscope.pyw`. Look for **Macroscope** in the notification area; it may be under the hidden-icons arrow.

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

Settings are saved to `%LOCALAPPDATA%\Macroscope\settings.json`. Key annotations are display-only: edit the actual macros with your pad's firmware or configuration tool.

## Build a standalone executable

Run on Windows from this directory:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --onefile --windowed --name Macroscope run_macroscope.pyw
```

Launch `dist\Macroscope.exe`. The built executable does not require Python on the target machine.

Run the configuration and overlay-state tests with `py -m unittest discover -s tests -v` (or `python3 -m unittest discover -s tests -v` on Linux).
