"""Topmost keypad overlay, with navigation only when pinned from the tray."""

import tkinter as tk
from collections.abc import Callable
from tkinter import font

from .session import Presentation
from .settings import Config, PadKey


_BG = "#111827"
_EDGE = "#46546d"
_TILE = "#1c293d"
_TEXT = "#f4f7fb"
_MUTED = "#b0c1d9"
_ACCENT = "#90ead0"


class Overlay:
    def __init__(
        self, root: tk.Tk, browse: Callable[[int], None],
        follow: Callable[[], None], close: Callable[[], None],
    ) -> None:
        self.window = tk.Toplevel(root, background=_EDGE, takefocus=True)
        self.window.withdraw()
        self.window.title("Macroscope layout")
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", close)
        self.window.bind("<Escape>", lambda _: close())
        self.window.bind("<Left>", lambda _: browse(-1))
        self.window.bind("<Right>", lambda _: browse(1))
        self.window.bind("<Home>", lambda _: follow())
        self.panel = tk.Frame(self.window, background=_BG)
        self.panel.pack(fill="both", expand=True, padx=1, pady=1)
        self.family = font.nametofont("TkDefaultFont", root=root).actual("family")
        self._scale = float(root.tk.call("tk", "scaling")) * 0.75
        self._browse, self._follow, self._close = browse, follow, close
        self._pinned = False

    def _px(self, units: int) -> int:
        return round(units * self._scale)

    def _label(self, parent: tk.Misc, text: str, size: int, *,
               color: str = _TEXT, background: str = _BG, bold: bool = False,
               **options) -> tk.Label:
        return tk.Label(
            parent, text=text, background=background, foreground=color,
            font=(self.family, size, "bold" if bold else "normal"),
            padx=0, pady=0, borderwidth=0, **options,
        )

    def _button(self, parent: tk.Misc, text: str, command: Callable[[], None],
                enabled: bool = True) -> tk.Button:
        return tk.Button(
            parent, text=text, command=command, state="normal" if enabled else "disabled",
            background=_TILE, foreground=_TEXT, activebackground=_EDGE,
            activeforeground=_TEXT, disabledforeground="#8795aa", relief="flat",
            highlightbackground=_BG, highlightcolor=_ACCENT, highlightthickness=1,
            font=(self.family, 9), padx=self._px(9), pady=self._px(4),
        )

    def _tile(self, parent: tk.Misc, key: PadKey, width: int, height: int) -> tk.Frame:
        frame = tk.Frame(parent, background=_TILE, highlightthickness=1,
                         highlightbackground=_EDGE)
        padding = self._px(8 if width >= self._px(80) else 4)
        wrap = max(1, width - 2 * padding - 2)
        compact = height < self._px(60) or width < self._px(90)
        label = self._label(
            frame, key.label or key.key, 9 if compact else 11, background=_TILE,
            bold=True, wraplength=wrap, justify="left", anchor="w",
        )
        # In a very dense grid prioritize the annotation over the identifier.
        if key.label and height >= self._px(47):
            id_height = self._px(16)
            self._label(frame, key.key, 8, color=_MUTED, background=_TILE, anchor="w").place(
                x=padding, y=self._px(5), width=wrap, height=id_height,
            )
            top = self._px(5) + id_height
        else:
            top = 0
        label.place(x=padding, y=top, width=wrap, height=height - top - self._px(4))
        return frame

    def show(self, config: Config, frame: Presentation) -> None:
        focus = frame.pinned and not self._pinned
        current_focus = self.window.focus_get() if frame.pinned and not focus else None
        restore_focus = current_focus is not None and current_focus.winfo_toplevel() == self.window
        self._pinned = frame.pinned
        for child in self.panel.winfo_children():
            child.destroy()

        layer = config.layers[frame.shown]
        rows = layer.rows
        columns = max(map(len, rows))
        screen_w, screen_h = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        inset, gap, margin = self._px(16), self._px(7), self._px(24)
        bottom = self._px(66)
        top = self._px(68)
        footer_height = self._px(49 if frame.pinned else 13)
        tile_w = min(self._px(144), (screen_w - 2 * (margin + inset) - (columns - 1) * gap) // columns)
        tile_h = min(self._px(78), (screen_h - margin - bottom - top - footer_height
                                   - (len(rows) - 1) * gap) // len(rows))
        grid_width = columns * tile_w + (columns - 1) * gap
        grid_height = len(rows) * tile_h + (len(rows) - 1) * gap
        width = max(grid_width + 2 * inset, self._px(392 if frame.pinned else 305))
        height = top + grid_height + footer_height

        caption = "VIRTUAL LAYER" if layer.virtual_id is not None else "LAYER MAP"
        self._label(self.panel, f"MACROSCOPE  /  {caption}", 8, color=_MUTED, bold=True).place(
            x=inset, y=self._px(11), anchor="nw",
        )
        self._label(self.panel, "ACTIVE" if frame.shown == frame.active else "PREVIEW", 8,
                    color=_ACCENT, bold=True).place(relx=1, x=-inset, y=self._px(11), anchor="ne")
        self._label(self.panel, layer.name, 17, bold=True, anchor="w").place(
            x=inset, y=self._px(28), width=width - 2 * inset - 2, height=self._px(30),
        )

        deck = tk.Frame(self.panel, background=_BG)
        deck.place(x=inset, y=top, width=grid_width, height=grid_height)
        for row_idx, row in enumerate(rows):
            for col_idx, key in enumerate(row):
                if key is not None:
                    self._tile(deck, key, tile_w, tile_h).place(
                        x=col_idx * (tile_w + gap), y=row_idx * (tile_h + gap),
                        width=tile_w, height=tile_h,
                    )

        if frame.pinned:
            controls = tk.Frame(self.panel, background=_BG)
            controls.place(x=inset, rely=1, y=-self._px(10), width=width - 2 * inset - 2, anchor="sw")
            multiple = len(config.layers) > 1
            self._button(controls, "Previous", lambda: self._browse(-1), multiple).pack(side="left")
            self._label(controls, f"{frame.shown + 1} / {len(config.layers)}", 9, color=_MUTED).pack(
                side="left", padx=self._px(7),
            )
            self._button(controls, "Next", lambda: self._browse(1), multiple).pack(side="left")
            self._button(controls, "Close", self._close).pack(side="right")
            self._button(controls, "Active layer", self._follow, multiple).pack(
                side="right", padx=(0, self._px(6)),
            )

        self.window.geometry(f"{width}x{height}+{(screen_w - width) // 2}+{screen_h - height - bottom}")
        if self.window.state() == "withdrawn":
            self.window.deiconify()
        if focus:
            self.window.focus_force()
        elif restore_focus:
            self.window.focus_set()

    def hide(self) -> None:
        self.window.withdraw()
        self._pinned = False
