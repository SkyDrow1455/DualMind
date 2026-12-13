"""Desktop launcher for DualMind with seamless Easy-Anti-Cheat-style splash handoff."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

# Under pythonw.exe (no console window), sys.stdout and sys.stderr are None,
# which crashes libraries that call .isatty() or write to stdout/stderr.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Handle isolated splash worker mode immediately before importing heavy modules
if "--splash-worker" in sys.argv:
    from app.splash import _run_splash_process

    _run_splash_process()
    sys.exit(0)

from app.paths import get_crash_log_path, get_resource_dir, is_frozen

ICON_PATH = get_resource_dir() / "assets" / "dualmind.ico"


def find_free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def wait_for_server(url: str, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.10)
    return False


def pick_window_position(width: int, height: int) -> tuple[int | None, int | None]:
    """Place the app window on the secondary monitor automatically if one exists."""
    try:
        from app.screen import list_monitors

        monitors = list_monitors()
        if len(monitors) >= 2:
            secondary = next((m for m in monitors if not m["is_primary"]), monitors[1])
            x = secondary["left"] + max(20, (secondary["width"] - width) // 2)
            y = secondary["top"] + max(20, (secondary["height"] - height) // 2)
            return int(x), int(y)
    except Exception:
        pass
    return None, None


def main() -> None:
    parser = argparse.ArgumentParser(description="DualMind")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Abrir en el navegador web en lugar de la ventana nativa.",
    )
    parser.add_argument(
        "--no-splash",
        action="store_true",
        help="Omitir la pantalla de carga inicial.",
    )
    parser.add_argument(
        "--no-update",
        action="store_true",
        help="Omitir la búsqueda automática de actualizaciones al iniciar.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Puerto HTTP local (por defecto elige automáticamente).",
    )
    args = parser.parse_args()

    splash: Any = None
    if not args.no_splash and not args.browser:
        from app.splash import SplashProcess

        splash = SplashProcess.launch()

    server: Any = None
    try:
        # Step 1: Check GitHub Releases for updates during splash screen (3s timeout)
        if not args.no_update:
            if splash:
                splash.update(0.12, "BUSCANDO ACTUALIZACIONES")
            try:
                from app.updater import (
                    check_for_update,
                    download_installer,
                    launch_silent_installer,
                )

                update_info = check_for_update(timeout=3.0)
                if update_info is not None and is_frozen():
                    if splash:
                        splash.update(0.20, f"DESCARGANDO v{update_info.version}")

                    def on_dl_progress(pct: float) -> None:
                        if splash:
                            bar_val = 0.20 + pct * 0.72
                            splash.update(
                                bar_val,
                                f"DESCARGANDO v{update_info.version} ({int(pct * 100)}%)",
                            )

                    installer_file = download_installer(
                        update_info, progress_cb=on_dl_progress
                    )
                    if splash:
                        splash.update(0.98, f"INSTALANDO v{update_info.version}")
                        time.sleep(0.25)
                    launch_silent_installer(installer_file)
                    if splash:
                        splash.close()
                    return
            except Exception:
                # Never block app launch if GitHub/network fails
                pass

        if splash:
            splash.update(0.22, "INICIANDO MOTOR")

        import uvicorn
        from app.server import app as fastapi_app

        if splash:
            splash.update(0.38, "INICIANDO SERVIDOR LOCAL")

        port = args.port or find_free_port(18765)
        url = f"http://127.0.0.1:{port}"

        config = uvicorn.Config(
            fastapi_app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
            use_colors=False,
        )
        server = uvicorn.Server(config)
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()

        if splash:
            splash.update(0.56, "DETECTANDO MONITORES")

        if not wait_for_server(f"{url}/api/monitors", timeout=12.0):
            raise RuntimeError("No se pudo iniciar el servidor local de DualMind.")

        win_w, win_h = 640, 860
        pos_x, pos_y = pick_window_position(win_w, win_h)

        if args.browser:
            print(f"DualMind corriendo en {url}")
            webbrowser.open(url)
            try:
                while server_thread.is_alive():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
            return

        if splash:
            splash.update(0.76, "CARGANDO INTERFAZ")

        try:
            import webview

            kwargs: dict[str, object] = {
                "width": win_w,
                "height": win_h,
                "min_size": (460, 560),
                "background_color": "#0f1117",
                "hidden": splash is not None,
            }
            if pos_x is not None and pos_y is not None:
                kwargs["x"] = pos_x
                kwargs["y"] = pos_y

            window = webview.create_window("DualMind", url, **kwargs)
            revealed = threading.Event()

            def reveal_main_window() -> None:
                if revealed.is_set():
                    return
                revealed.set()
                if splash is not None:
                    # Keep splash visible at least ~1.4s total so animation never flashes
                    remaining = 1.4 - (time.monotonic() - splash.started_at)
                    if remaining > 0:
                        time.sleep(remaining)
                    splash.update(1.0, "LISTO")
                    time.sleep(0.14)
                if window is not None:
                    try:
                        window.show()
                    except Exception:
                        pass
                if splash is not None:
                    splash.close()

            if splash is not None and window is not None:
                window.events.loaded += lambda: threading.Thread(
                    target=reveal_main_window, daemon=True
                ).start()

                # Safety watchdog in case WebView2 loaded event takes unusually long
                def watchdog() -> None:
                    time.sleep(7.0)
                    reveal_main_window()

                threading.Thread(target=watchdog, daemon=True).start()

            start_kwargs: dict[str, object] = {"gui": "edgechromium"}
            if ICON_PATH.exists():
                start_kwargs["icon"] = str(ICON_PATH)
            webview.start(**start_kwargs)
        except Exception as exc:
            if splash is not None:
                splash.close()
            print(
                f"No se pudo abrir la ventana nativa ({exc}). Abriendo en el navegador: {url}"
            )
            webbrowser.open(url)
            try:
                while server_thread.is_alive():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
    finally:
        if splash is not None:
            splash.close()
        if server is not None:
            server.should_exit = True


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    try:
        main()
    except Exception:
        import traceback

        get_crash_log_path().write_text(traceback.format_exc(), encoding="utf-8")
        raise
