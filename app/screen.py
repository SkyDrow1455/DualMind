"""Multi-monitor capture and smart scroll-stabilization change detector."""

from __future__ import annotations

import base64
import ctypes
import io
import os
import sys
import time
from dataclasses import dataclass
from typing import Any

import mss
from PIL import Image, ImageChops, ImageGrab

# Threshold presets: (motion_global, motion_tile, content_global, content_tile)
# - global: average grayscale delta (0..255) across the whole monitor (scroll / window switch)
# - tile: max average delta inside any single tile of an 8x6 grid (catches typing a single line)
SENSITIVITY_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "high": (0.6, 2.0, 0.9, 2.8),    # Detects even a few typed words
    "medium": (1.2, 3.2, 1.8, 4.5),  # Balanced: catches typed lines & scroll, ignores cursor blink
    "low": (2.5, 6.5, 3.8, 9.5),     # Only larger page/window changes
}


@dataclass
class MonitorInfo:
    index: int
    name: str
    width: int
    height: int
    left: int
    top: int
    is_primary: bool


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def get_external_input_idle_seconds() -> float | None:
    """
    Return seconds since the last keyboard/mouse input on Windows, or None if
    Screen Copilot's own window is currently focused (so interacting with the
    copilot window on Monitor 2 does not delay captures of Monitor 1).
    Does NOT inspect or log keystrokes — only reads Windows' OS idle timer.
    """
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        hwnd = user32.GetForegroundWindow()
        if hwnd:
            fg_pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
            if fg_pid.value == os.getpid():
                return None

        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(lii)):
            return None

        now_tick = kernel32.GetTickCount()
        elapsed_ms = (now_tick - lii.dwTime) & 0xFFFFFFFF
        return elapsed_ms / 1000.0
    except Exception:
        return None


def _raw_physical_monitors() -> list[dict[str, Any]]:
    """Return physical monitors ordered with the Primary monitor always first."""
    raw_list: list[dict[str, Any]] = []
    with mss.MSS() as sct:
        # sct.monitors[0] is the virtual bounding box of all monitors combined.
        for mon in sct.monitors[1:]:
            is_primary = mon["left"] == 0 and mon["top"] == 0
            raw_list.append(
                {
                    "width": mon["width"],
                    "height": mon["height"],
                    "left": mon["left"],
                    "top": mon["top"],
                    "is_primary": is_primary,
                }
            )
    # Sort so the primary display is always Monitor 1, then left-to-right
    raw_list.sort(key=lambda m: (not m["is_primary"], m["left"], m["top"]))
    return raw_list


def list_monitors() -> list[dict[str, Any]]:
    """Return all physical monitors detected by Windows (Primary always first)."""
    monitors: list[dict[str, Any]] = []
    for idx, mon in enumerate(_raw_physical_monitors(), start=1):
        label = f"Monitor {idx} ({mon['width']}×{mon['height']})"
        if mon["is_primary"]:
            label += " · Principal"
        monitors.append(
            {
                "index": idx,
                "name": label,
                "width": mon["width"],
                "height": mon["height"],
                "left": mon["left"],
                "top": mon["top"],
                "is_primary": mon["is_primary"],
            }
        )
    return monitors


def capture_monitor_image(monitor_index: int = 1) -> Image.Image:
    """Capture a single physical monitor (1-based, Primary first) as a PIL RGB Image."""
    physical = _raw_physical_monitors()
    if not physical:
        raise RuntimeError("No se detectaron monitores disponibles.")
    idx = max(1, min(monitor_index, len(physical)))
    mon = physical[idx - 1]
    region = {
        "left": mon["left"],
        "top": mon["top"],
        "width": mon["width"],
        "height": mon["height"],
    }

    try:
        with mss.MSS() as sct:
            raw = sct.grab(region)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        # Fallback to PIL ImageGrab if GDI BitBlt via mss hits a transient quirk
        try:
            bbox = (
                mon["left"],
                mon["top"],
                mon["left"] + mon["width"],
                mon["top"] + mon["height"],
            )
            return ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
        except Exception as exc:
            raise RuntimeError(
                "No se pudo capturar la pantalla (verifica que la sesión de Windows esté desbloqueada)."
            ) from exc


def encode_image_jpeg(
    image: Image.Image,
    max_width: int = 1600,
    quality: int = 86,
) -> tuple[bytes, str]:
    """Resize if wider than max_width and return (jpeg_bytes, base64_string)."""
    img = image
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max_width > 0 and img.width > max_width:
        ratio = max_width / float(img.width)
        new_height = max(1, int(img.height * ratio))
        img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    raw_bytes = buf.getvalue()
    return raw_bytes, base64.b64encode(raw_bytes).decode("ascii")


def make_thumbnail_base64(image: Image.Image, max_width: int = 360) -> str:
    """Create a small JPEG data-URL thumbnail for UI history/preview."""
    _, b64 = encode_image_jpeg(image, max_width=max_width, quality=72)
    return f"data:image/jpeg;base64,{b64}"


def make_comparison_frame(
    image: Image.Image,
    ignore_taskbar: bool = True,
    size: tuple[int, int] = (320, 180),
) -> Image.Image:
    """Convert image into a compact grayscale frame for fast global + local tile diffing."""
    work = image
    if ignore_taskbar and work.height > 120:
        # Exclude bottom ~5.5% where the Windows clock & tray icons live
        crop_bottom = int(work.height * 0.945)
        work = work.crop((0, 0, work.width, crop_bottom))
    return work.convert("L").resize(size, Image.Resampling.BILINEAR)


def _mean_from_diff_image(diff_img: Image.Image) -> float:
    total_pixels = diff_img.width * diff_img.height
    if total_pixels == 0:
        return 0.0
    hist = diff_img.histogram()
    weighted_sum = sum(intensity * count for intensity, count in enumerate(hist))
    return weighted_sum / total_pixels


def compute_frame_diff(frame_a: Image.Image, frame_b: Image.Image) -> float:
    """Return global Mean Absolute Difference (0.0 to 255.0) between two grayscale frames."""
    if frame_a.size != frame_b.size:
        frame_b = frame_b.resize(frame_a.size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(frame_a, frame_b)
    return _mean_from_diff_image(diff)


def compute_frame_metrics(
    frame_a: Image.Image,
    frame_b: Image.Image,
    grid: tuple[int, int] = (8, 6),
) -> tuple[float, float]:
    """
    Return (global_mad, max_tile_mad) between two grayscale frames.
    Local tile MAD lets us catch small typed lines (e.g. a single question in Notepad)
    that would be diluted below threshold in a full-screen average.
    """
    if frame_a.size != frame_b.size:
        frame_b = frame_b.resize(frame_a.size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(frame_a, frame_b)
    global_mad = _mean_from_diff_image(diff)

    cols, rows = grid
    tile_w = max(1, diff.width // cols)
    tile_h = max(1, diff.height // rows)
    max_tile_mad = 0.0
    for r in range(rows):
        top = r * tile_h
        bottom = diff.height if r == rows - 1 else (r + 1) * tile_h
        for c in range(cols):
            left = c * tile_w
            right = diff.width if c == cols - 1 else (c + 1) * tile_w
            tile_mad = _mean_from_diff_image(diff.crop((left, top, right, bottom)))
            if tile_mad > max_tile_mad:
                max_tile_mad = tile_mad
    return global_mad, max_tile_mad


@dataclass
class DetectorResult:
    state: str  # "idle", "stabilizing", "trigger", "unchanged"
    should_analyze: bool
    remaining_seconds: float = 0.0
    diff_from_prev: float = 0.0
    diff_from_analyzed: float = 0.0
    reason: str = ""  # "change" | "periodic" | ""


class ScreenChangeDetector:
    """
    Stateful detector combining:
    1. Global + local-tile change detection (catches both scrolling and typing new lines).
    2. Scroll/typing stabilization debounce (waits `debounce_seconds` of calm before triggering).
    3. Deduplication against the last analyzed screen.
    4. Periodic fallback check (`periodic_check_seconds`, e.g. 10s): if subtle pixel edits
       occurred below the normal threshold, triggers a verification capture after 10s.
    """

    def __init__(
        self,
        debounce_seconds: float = 3.5,
        sensitivity: str = "medium",
        ignore_taskbar: bool = True,
        periodic_check_seconds: float = 10.0,
    ) -> None:
        self.debounce_seconds = debounce_seconds
        self.sensitivity = sensitivity
        self.ignore_taskbar = ignore_taskbar
        self.periodic_check_seconds = periodic_check_seconds

        self._prev_frame: Image.Image | None = None
        self._last_analyzed_frame: Image.Image | None = None
        self._pending_change: bool = False
        self._last_motion_ts: float = 0.0
        self._last_check_ts: float | None = None

    def update_settings(
        self,
        debounce_seconds: float | None = None,
        sensitivity: str | None = None,
        ignore_taskbar: bool | None = None,
        periodic_check_seconds: float | None = None,
    ) -> None:
        if debounce_seconds is not None:
            self.debounce_seconds = max(1.0, min(10.0, float(debounce_seconds)))
        if periodic_check_seconds is not None:
            p = float(periodic_check_seconds)
            self.periodic_check_seconds = 0.0 if p <= 0 else max(5.0, min(60.0, p))
        if sensitivity is not None and sensitivity in SENSITIVITY_PRESETS:
            self.sensitivity = sensitivity
        if ignore_taskbar is not None:
            if ignore_taskbar != self.ignore_taskbar:
                self.ignore_taskbar = ignore_taskbar
                self.reset()

    def reset(self) -> None:
        self._prev_frame = None
        self._last_analyzed_frame = None
        self._pending_change = False
        self._last_motion_ts = 0.0
        self._last_check_ts = None

    def mark_analyzed(self, image: Image.Image, now: float | None = None) -> None:
        """Record that this image was just analyzed (e.g., manually or automatically)."""
        ts = time.monotonic() if now is None else now
        frame = make_comparison_frame(image, ignore_taskbar=self.ignore_taskbar)
        self._last_analyzed_frame = frame
        self._prev_frame = frame
        self._pending_change = False
        self._last_check_ts = ts

    def evaluate(
        self,
        image: Image.Image,
        now: float | None = None,
        input_idle_seconds: float | None = None,
    ) -> DetectorResult:
        """
        Process a newly captured image and decide whether to wait or trigger analysis.
        When `input_idle_seconds` is provided (from Windows OS idle timer while another
        window is focused), captures are deferred while the user is still typing or
        scrolling so sentences are never cut off mid-way.
        """
        ts = time.monotonic() if now is None else now
        motion_global, motion_tile, content_global, content_tile = SENSITIVITY_PRESETS.get(
            self.sensitivity, SENSITIVITY_PRESETS["medium"]
        )
        curr_frame = make_comparison_frame(image, ignore_taskbar=self.ignore_taskbar)
        user_active = (
            input_idle_seconds is not None
            and input_idle_seconds < self.debounce_seconds
        )

        # First frame ever seen after clicking "Iniciar monitoreo" -> analyze after short beat
        if self._prev_frame is None:
            self._prev_frame = curr_frame
            if self._last_check_ts is None:
                self._last_check_ts = ts
            if self._last_analyzed_frame is None:
                self._pending_change = True
                self._last_motion_ts = ts - max(0.0, self.debounce_seconds - 0.8)
                return DetectorResult(
                    state="stabilizing",
                    should_analyze=False,
                    remaining_seconds=min(0.8, self.debounce_seconds),
                )
            return DetectorResult(state="idle", should_analyze=False)

        prev_global, prev_tile = compute_frame_metrics(curr_frame, self._prev_frame)
        self._prev_frame = curr_frame

        # Detect active visual movement (higher threshold when idle, finer when already typing)
        typing_motion = self._pending_change and prev_tile >= 0.35
        if prev_global >= motion_global or prev_tile >= motion_tile or typing_motion:
            self._pending_change = True
            self._last_motion_ts = ts
            return DetectorResult(
                state="stabilizing",
                should_analyze=False,
                remaining_seconds=round(self.debounce_seconds, 1),
                diff_from_prev=max(prev_global, prev_tile),
            )

        # If user is actively typing/interacting in another window and screen already
        # started differing subtly from last analyzed (e.g. first few letters typed),
        # enter stabilizing mode so we wait until they finish the whole sentence.
        if (
            not self._pending_change
            and user_active
            and self._last_analyzed_frame is not None
        ):
            an_global, an_tile = compute_frame_metrics(
                curr_frame, self._last_analyzed_frame
            )
            if an_global >= 0.04 or an_tile >= 0.45:
                self._pending_change = True
                self._last_motion_ts = ts
                rem = max(0.1, self.debounce_seconds - (input_idle_seconds or 0.0))
                return DetectorResult(
                    state="stabilizing",
                    should_analyze=False,
                    remaining_seconds=round(rem, 1),
                    diff_from_analyzed=max(an_global, an_tile),
                )

        # Screen is visually calm; check if a pending change is ready to analyze
        if self._pending_change:
            visual_elapsed = ts - self._last_motion_ts
            visual_rem = max(0.0, self.debounce_seconds - visual_elapsed)
            input_rem = (
                max(0.0, self.debounce_seconds - input_idle_seconds)
                if user_active and input_idle_seconds is not None
                else 0.0
            )
            remaining = max(visual_rem, input_rem)
            if remaining > 0.0:
                return DetectorResult(
                    state="stabilizing",
                    should_analyze=False,
                    remaining_seconds=round(remaining, 1),
                    diff_from_prev=max(prev_global, prev_tile),
                )

            # Both screen and user input have stabilized -> verify real diff vs last analyzed
            self._pending_change = False
            self._last_check_ts = ts
            if self._last_analyzed_frame is None:
                self._last_analyzed_frame = curr_frame
                return DetectorResult(
                    state="trigger",
                    should_analyze=True,
                    diff_from_prev=max(prev_global, prev_tile),
                    diff_from_analyzed=255.0,
                    reason="change",
                )

            an_global, an_tile = compute_frame_metrics(
                curr_frame, self._last_analyzed_frame
            )
            # If user had been actively typing (or crossed normal threshold), accept subtle text too
            if (
                an_global >= content_global
                or an_tile >= content_tile
                or (input_idle_seconds is not None and (an_global >= 0.04 or an_tile >= 0.45))
            ):
                self._last_analyzed_frame = curr_frame
                return DetectorResult(
                    state="trigger",
                    should_analyze=True,
                    diff_from_prev=max(prev_global, prev_tile),
                    diff_from_analyzed=max(an_global, an_tile),
                    reason="change",
                )

            return DetectorResult(
                state="unchanged",
                should_analyze=False,
                diff_from_prev=max(prev_global, prev_tile),
                diff_from_analyzed=max(an_global, an_tile),
            )

        # Periodic safety check (e.g., every 10s): only runs when user is NOT mid-typing!
        if (
            not user_active
            and self.periodic_check_seconds > 0
            and self._last_check_ts is not None
            and (ts - self._last_check_ts) >= self.periodic_check_seconds
        ):
            self._last_check_ts = ts
            if self._last_analyzed_frame is None:
                self._last_analyzed_frame = curr_frame
                return DetectorResult(
                    state="trigger",
                    should_analyze=True,
                    diff_from_analyzed=255.0,
                    reason="periodic",
                )
            an_global, an_tile = compute_frame_metrics(
                curr_frame, self._last_analyzed_frame
            )
            if an_global >= 0.04 or an_tile >= 0.45:
                self._last_analyzed_frame = curr_frame
                return DetectorResult(
                    state="trigger",
                    should_analyze=True,
                    diff_from_analyzed=max(an_global, an_tile),
                    reason="periodic",
                )

        return DetectorResult(
            state="idle",
            should_analyze=False,
            diff_from_prev=max(prev_global, prev_tile),
        )
