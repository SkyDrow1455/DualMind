"""Frameless animated splash screen (Easy Anti-Cheat style) for DualMind.

Can be launched as an isolated child process (`pythonw -m app.splash`) controlled
via stdin line messages (`<fraction>|<STATUS>` and `CLOSE`) so the splash stays on
screen seamlessly until pywebview finishes initializing Edge WebView2 and fires
`window.events.loaded` — eliminating any blank delay between splash and app window.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageTk

from app.paths import get_project_root, get_resource_dir, is_frozen
from app.version import __version__

ASSETS_DIR = get_resource_dir() / "assets"
SPLASH_IMAGE_PATH = ASSETS_DIR / "splash.jpg"
ICON_PATH = ASSETS_DIR / "dualmind.ico"

SPLASH_W = 704
SPLASH_H = 396  # Exact 16:9
BAR_HEIGHT = 4


@dataclass
class _SplashState:
    target: float = 0.08
    status: str = "INICIANDO DUALMIND"
    should_close: bool = False


def _build_gradient_bar(width: int, height: int) -> Image.Image:
    """Create a sleek sapphire-blue -> cyan -> emerald gradient matching DualMind branding."""
    img = Image.new("RGB", (max(1, width), height))
    draw = ImageDraw.Draw(img)
    c1 = (59, 130, 246)
    c2 = (56, 189, 248)
    c3 = (52, 211, 153)
    for x in range(width):
        t = x / max(1, width - 1)
        if t < 0.5:
            u = t * 2.0
            r = int(c1[0] + (c2[0] - c1[0]) * u)
            g = int(c1[1] + (c2[1] - c1[1]) * u)
            b = int(c1[2] + (c2[2] - c1[2]) * u)
        else:
            u = (t - 0.5) * 2.0
            r = int(c2[0] + (c3[0] - c2[0]) * u)
            g = int(c2[1] + (c3[1] - c2[1]) * u)
            b = int(c2[2] + (c3[2] - c2[2]) * u)
        draw.line([(x, 0), (x, height - 1)], fill=(r, g, b))
    if width >= 4:
        draw.rectangle([(width - 3, 0), (width - 1, height - 1)], fill=(224, 247, 255))
    return img


def _prepare_splash_background(width: int, height: int) -> Image.Image:
    """Load splash.jpg cleanly resized to (width, height) with a subtle 1px frame."""
    if SPLASH_IMAGE_PATH.exists():
        img = Image.open(SPLASH_IMAGE_PATH).convert("RGB")
        img = img.resize((width, height), Image.Resampling.LANCZOS)
    else:
        img = Image.new("RGB", (width, height), (11, 16, 28))

    draw = ImageDraw.Draw(img)
    draw.rectangle([(0, 0), (width - 1, height - 1)], outline=(35, 52, 78), width=1)
    draw.rectangle(
        [(1, height - BAR_HEIGHT - 1), (width - 2, height - 2)], fill=(10, 15, 25)
    )
    return img


def _set_dpi_awareness() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


class SplashProcess:
    """Handle for the isolated splash screen child process."""

    def __init__(self, proc: subprocess.Popen[str] | None) -> None:
        self._proc = proc
        self._lock = threading.Lock()
        self._closed = False
        self.started_at = time.monotonic()

    @classmethod
    def launch(cls) -> "SplashProcess":
        try:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if is_frozen():
                cmd = [sys.executable, "--splash-worker"]
                cwd = str(get_project_root())
            else:
                main_script = get_project_root() / "main.py"
                cmd = [sys.executable, str(main_script), "--splash-worker"]
                cwd = str(get_project_root())
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                cwd=cwd,
                creationflags=creationflags,
            )
            return cls(proc)
        except Exception:
            return cls(None)

    def update(self, fraction: float, status: str) -> None:
        with self._lock:
            if self._closed or self._proc is None or self._proc.stdin is None:
                return
            try:
                val = max(0.0, min(1.0, float(fraction)))
                clean_status = status.replace("\n", " ").strip().upper()
                self._proc.stdin.write(f"{val:.3f}|{clean_status}\n")
                self._proc.stdin.flush()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._proc is None:
                return
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.write("CLOSE\n")
                    self._proc.stdin.flush()
                    self._proc.stdin.close()
            except Exception:
                try:
                    self._proc.terminate()
                except Exception:
                    pass


def _run_splash_process() -> None:
    """Entry point when executed as `python -m app.splash`."""
    _set_dpi_awareness()
    state = _SplashState()
    lock = threading.Lock()

    def stdin_reader() -> None:
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                if line == "CLOSE":
                    with lock:
                        state.target = 1.0
                        state.status = "LISTO"
                        state.should_close = True
                    return
                if "|" in line:
                    frac_str, status_txt = line.split("|", 1)
                    try:
                        frac = float(frac_str)
                    except ValueError:
                        frac = 0.0
                    with lock:
                        state.target = max(state.target, min(1.0, frac))
                        if status_txt.strip():
                            state.status = status_txt.strip()
        except Exception:
            pass
        finally:
            # Parent closed stdin or exited -> ensure splash closes cleanly (no orphans)
            with lock:
                state.should_close = True

    reader = threading.Thread(target=stdin_reader, daemon=True)
    reader.start()

    import tkinter as tk

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#0b101c")

    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max(0, (screen_w - SPLASH_W) // 2)
    pos_y = max(0, (screen_h - SPLASH_H) // 2)
    root.geometry(f"{SPLASH_W}x{SPLASH_H}+{pos_x}+{pos_y}")

    try:
        root.attributes("-alpha", 0.0)
        supports_alpha = True
    except Exception:
        supports_alpha = False

    canvas = tk.Canvas(
        root,
        width=SPLASH_W,
        height=SPLASH_H,
        highlightthickness=0,
        bd=0,
        bg="#0b101c",
    )
    canvas.pack(fill="both", expand=True)

    bg_pil = _prepare_splash_background(SPLASH_W, SPLASH_H)
    bg_photo = ImageTk.PhotoImage(bg_pil)
    canvas.create_image(0, 0, anchor="nw", image=bg_photo)

    # Subtle version badge in the top-right corner (always synced with app/version.py)
    ver_label = f"v{__version__}"
    canvas.create_text(
        SPLASH_W - 17,
        15,
        text=ver_label,
        anchor="ne",
        fill="#050810",
        font=("Segoe UI Semibold", 9),
    )
    canvas.create_text(
        SPLASH_W - 18,
        14,
        text=ver_label,
        anchor="ne",
        fill="#9ec5ea",
        font=("Segoe UI Semibold", 9),
    )

    full_bar_pil = _build_gradient_bar(SPLASH_W - 2, BAR_HEIGHT)
    bar_item = canvas.create_image(1, SPLASH_H - BAR_HEIGHT - 1, anchor="nw")
    bar_photo_ref: list[ImageTk.PhotoImage | None] = [None]

    text_x = SPLASH_W - 22
    text_y = SPLASH_H - 22
    shadow_item = canvas.create_text(
        text_x + 1,
        text_y + 1,
        text="INICIANDO DUALMIND…",
        anchor="se",
        fill="#050810",
        font=("Segoe UI Semibold", 10),
    )
    status_item = canvas.create_text(
        text_x,
        text_y,
        text="INICIANDO DUALMIND…",
        anchor="se",
        fill="#dceeff",
        font=("Segoe UI Semibold", 10),
    )

    start_ts = time.monotonic()
    current_prog = 0.03
    alpha = 0.0
    closing = False
    last_bar_px = -1
    max_lifetime = 25.0  # Safety ceiling so splash can never hang forever

    def tick() -> None:
        nonlocal current_prog, alpha, closing, last_bar_px

        elapsed = time.monotonic() - start_ts
        with lock:
            target = state.target
            status_txt = state.status
            want_close = state.should_close

        if elapsed > max_lifetime:
            want_close = True

        if not closing and supports_alpha and alpha < 1.0:
            alpha = min(1.0, elapsed / 0.16)
            root.attributes("-alpha", alpha)

        # Gentle creeping progress while waiting on WebView2 so bar always feels alive
        if not want_close and current_prog < min(0.95, target + 0.06):
            effective_target = max(target, min(0.94, current_prog + 0.008))
        else:
            effective_target = 1.0 if want_close else target

        current_prog += (effective_target - current_prog) * (0.28 if want_close else 0.14)
        if abs(effective_target - current_prog) < 0.004:
            current_prog = effective_target

        bar_px = max(2, int((SPLASH_W - 2) * current_prog))
        if bar_px != last_bar_px:
            cropped = full_bar_pil.crop((0, 0, bar_px, BAR_HEIGHT))
            photo = ImageTk.PhotoImage(cropped)
            bar_photo_ref[0] = photo
            canvas.itemconfig(bar_item, image=photo)
            last_bar_px = bar_px

        if want_close:
            display_txt = "LISTO"
        else:
            dots = "." * (int(elapsed * 2.5) % 4)
            display_txt = f"{status_txt}{dots}"

        canvas.itemconfig(shadow_item, text=display_txt)
        canvas.itemconfig(status_item, text=display_txt)

        if want_close or closing:
            closing = True
            if supports_alpha:
                alpha = max(0.0, alpha - 0.16)
                root.attributes("-alpha", alpha)
                if alpha > 0.02:
                    root.after(16, tick)
                    return
            root.destroy()
            return

        root.after(16, tick)

    root.after(10, tick)
    root.mainloop()


if __name__ == "__main__":
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    _run_splash_process()
