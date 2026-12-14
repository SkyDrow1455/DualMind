"""FastAPI server coordinating screen watching, manual uploads, and live Gemini streaming."""

from __future__ import annotations

import asyncio
import base64
import io
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from app.config import AppConfig, load_config, save_config
from app.gemini_client import (
    NO_CHANGE_TOKEN,
    QuotaExceededError,
    list_available_models,
    pick_best_default_model,
    stream_gemini_analysis,
)
from app.paths import get_resource_dir
from app.providers import (
    PROVIDERS,
    QuotaTracker,
    stream_with_failover,
    test_provider_connection,
)
from app.screen import (
    ScreenChangeDetector,
    capture_monitor_image,
    encode_image_jpeg,
    get_external_input_idle_seconds,
    list_monitors,
    make_thumbnail_base64,
)
from app.version import __version__

STATIC_DIR = get_resource_dir() / "static"


class AttachedImage(BaseModel):
    mime_type: str = "image/jpeg"
    data: str  # raw base64 (without data:... prefix, or stripped automatically)


class ConfigUpdate(BaseModel):
    api_key: str | None = None
    model: str | None = None
    monitor_index: int | None = None
    auto_mode: bool | None = None
    auto_paused: bool | None = None
    debounce_seconds: float | None = None
    periodic_check_seconds: float | None = None
    sensitivity: str | None = None
    ignore_taskbar: bool | None = None
    web_search: bool | None = None
    context: str | None = None
    auto_failover: bool | None = None
    rotate_gemini_models: bool | None = None
    fallback_order: list[str] | None = None
    groq_api_key: str | None = None
    groq_model: str | None = None
    openrouter_api_key: str | None = None
    openrouter_model: str | None = None
    github_api_key: str | None = None
    github_model: str | None = None
    mistral_api_key: str | None = None
    mistral_model: str | None = None


class ProviderTestRequest(BaseModel):
    provider_id: str
    api_key: str | None = None
    model: str | None = None


class QuotaResetRequest(BaseModel):
    provider_id: str | None = None


class ModelsRequest(BaseModel):
    api_key: str | None = None


class AnalyzeRequest(BaseModel):
    include_screen: bool = True
    prompt: str = ""
    images: list[AttachedImage] = Field(default_factory=list)


class CopilotEngine:
    """In-memory runtime coordinating monitor polling, WebSocket clients, and Gemini streams."""

    def __init__(self) -> None:
        self.config: AppConfig = load_config()
        # Always wait for explicit user click on "Iniciar monitoreo" on app startup
        if self.config.auto_mode:
            self.config.auto_paused = True
        self.detector = ScreenChangeDetector(
            debounce_seconds=self.config.debounce_seconds,
            sensitivity=self.config.sensitivity,
            ignore_taskbar=self.config.ignore_taskbar,
            periodic_check_seconds=self.config.periodic_check_seconds,
        )
        self.quota = QuotaTracker()
        self.gemini_cached_models: list[str] = []
        self.clients: set[WebSocket] = set()
        self.entries: list[dict[str, Any]] = []
        self.chat_memory: list[dict[str, str]] = []
        self.status: dict[str, Any] = {
            "phase": "idle",  # idle, watching, stabilizing, analyzing, error
            "label": "Modo Manual · Listo",
            "remaining_seconds": 0.0,
        }
        self._watcher_task: asyncio.Task[None] | None = None
        self._analysis_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._analysis_lock = asyncio.Lock()

    async def start(self) -> None:
        self._stop_event.clear()
        self._update_idle_status()
        self._watcher_task = asyncio.create_task(self._watch_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._analysis_task and not self._analysis_task.done():
            self._analysis_task.cancel()
        if self._watcher_task and not self._watcher_task.done():
            self._watcher_task.cancel()
            try:
                await self._watcher_task
            except asyncio.CancelledError:
                pass

    def _update_idle_status(self) -> None:
        if not self.config.has_any_api_key():
            self.status = {
                "phase": "idle",
                "label": "Falta configurar tu API Key",
                "remaining_seconds": 0.0,
            }
        elif self.config.auto_mode and self.config.auto_paused:
            self.status = {
                "phase": "paused",
                "label": f"Automático · Pulsa «Iniciar monitoreo» (Monitor {self.config.monitor_index})",
                "remaining_seconds": 0.0,
            }
        elif self.config.auto_mode:
            self.status = {
                "phase": "watching",
                "label": f"Automático · Vigilando Monitor {self.config.monitor_index}",
                "remaining_seconds": 0.0,
            }
        else:
            self.status = {
                "phase": "idle",
                "label": f"Manual · Monitor {self.config.monitor_index} listo",
                "remaining_seconds": 0.0,
            }

    async def broadcast(self, event: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def set_status(
        self, phase: str, label: str, remaining_seconds: float = 0.0
    ) -> None:
        new_status = {
            "phase": phase,
            "label": label,
            "remaining_seconds": remaining_seconds,
        }
        if new_status != self.status:
            self.status = new_status
            await self.broadcast({"type": "status", "status": new_status})

    async def apply_config_update(self, update: ConfigUpdate) -> dict[str, Any]:
        prev_auto = self.config.auto_mode
        prev_paused = self.config.auto_paused
        prev_monitor = self.config.monitor_index

        if update.api_key is not None:
            self.config.api_key = update.api_key.strip()
        if update.model is not None:
            self.config.model = update.model.strip()
        if update.monitor_index is not None:
            self.config.monitor_index = max(1, int(update.monitor_index))
        if update.auto_mode is not None:
            self.config.auto_mode = bool(update.auto_mode)
            if self.config.auto_mode and not prev_auto and update.auto_paused is None:
                # Switching to Auto mode shows "Iniciar monitoreo" and waits for user click
                self.config.auto_paused = True
        if update.auto_paused is not None:
            self.config.auto_paused = bool(update.auto_paused)
        if update.debounce_seconds is not None:
            self.config.debounce_seconds = max(
                1.0, min(10.0, float(update.debounce_seconds))
            )
        if update.periodic_check_seconds is not None:
            p = float(update.periodic_check_seconds)
            self.config.periodic_check_seconds = (
                0.0 if p <= 0 else max(5.0, min(60.0, p))
            )
        if update.sensitivity is not None and update.sensitivity in (
            "low",
            "medium",
            "high",
        ):
            self.config.sensitivity = update.sensitivity
        if update.ignore_taskbar is not None:
            self.config.ignore_taskbar = bool(update.ignore_taskbar)
        if update.web_search is not None:
            self.config.web_search = bool(update.web_search)
        if update.context is not None:
            self.config.context = update.context
        if update.auto_failover is not None:
            self.config.auto_failover = bool(update.auto_failover)
        if update.rotate_gemini_models is not None:
            self.config.rotate_gemini_models = bool(update.rotate_gemini_models)
        if update.fallback_order is not None:
            valid_b = ["groq", "openrouter", "github", "mistral"]
            cleaned = [p for p in update.fallback_order if p in valid_b]
            for p in valid_b:
                if p not in cleaned:
                    cleaned.append(p)
            self.config.fallback_order = cleaned
        for pid in ("groq", "openrouter", "github", "mistral"):
            key_val = getattr(update, f"{pid}_api_key", None)
            if key_val is not None:
                setattr(self.config, f"{pid}_api_key", key_val.strip())
                self.quota.reset_cooldowns(pid)
            model_val = getattr(update, f"{pid}_model", None)
            if model_val is not None and model_val.strip():
                setattr(self.config, f"{pid}_model", model_val.strip())
        if update.api_key is not None:
            self.quota.reset_cooldowns("gemini")

        self.detector.update_settings(
            debounce_seconds=self.config.debounce_seconds,
            sensitivity=self.config.sensitivity,
            ignore_taskbar=self.config.ignore_taskbar,
            periodic_check_seconds=self.config.periodic_check_seconds,
        )

        # Reset baseline if switching monitor, turning auto ON, or resuming from pause
        resumed = self.config.auto_mode and prev_paused and not self.config.auto_paused
        if (
            self.config.monitor_index != prev_monitor
            or (self.config.auto_mode and not prev_auto)
            or resumed
        ):
            self.detector.reset()

        save_config(self.config)

        if not self.is_analyzing():
            self._update_idle_status()
            await self.broadcast({"type": "status", "status": self.status})

        public_cfg = self.config.to_public_dict()
        await self.broadcast({"type": "config", "config": public_cfg})
        await self.broadcast(
            {"type": "quota", "quota": self.quota.get_snapshot(self.config)}
        )
        return public_cfg

    def is_analyzing(self) -> bool:
        return self._analysis_task is not None and not self._analysis_task.done()

    async def cancel_analysis(self) -> None:
        if self._analysis_task and not self._analysis_task.done():
            self._analysis_task.cancel()
            try:
                await self._analysis_task
            except asyncio.CancelledError:
                pass
        self._update_idle_status()
        await self.broadcast({"type": "status", "status": self.status})

    async def clear_history(self) -> None:
        await self.cancel_analysis()
        self.entries.clear()
        self.chat_memory.clear()
        self.detector.reset()
        await self.broadcast({"type": "history_cleared"})

    async def trigger_analysis(
        self,
        *,
        source: str,  # "auto" | "manual_screen" | "manual_upload" | "manual_chat"
        screen_image: Image.Image | None = None,
        attached_images: list[tuple[str, str]] | None = None,
        prompt: str = "",
    ) -> str:
        """Start a streaming AI analysis task with automatic quota failover."""
        if not self.config.has_any_api_key():
            raise ValueError(
                "Configura al menos una API key (Gemini o un proveedor de respaldo) en Ajustes."
            )

        # Auto-discover Gemini model once if Gemini key is configured without a model
        if self.config.api_key.strip() and not self.config.model.strip():
            try:
                models = await list_available_models(self.config.api_key)
                self.gemini_cached_models = [m["id"] for m in models]
                self.config.model = pick_best_default_model(models)
                save_config(self.config)
                await self.broadcast(
                    {"type": "config", "config": self.config.to_public_dict()}
                )
            except Exception:
                pass

        # Cancel any currently streaming request so the latest screen/prompt wins cleanly
        if self._analysis_task and not self._analysis_task.done():
            self._analysis_task.cancel()
            try:
                await self._analysis_task
            except asyncio.CancelledError:
                pass

        entry_id = uuid.uuid4().hex[:10]
        images_payload: list[tuple[str, str]] = []
        thumbnails: list[str] = []

        if screen_image is not None:
            _, b64 = await asyncio.to_thread(
                encode_image_jpeg,
                screen_image,
                self.config.max_image_width,
                self.config.jpeg_quality,
            )
            images_payload.append(("image/jpeg", b64))
            thumb = await asyncio.to_thread(make_thumbnail_base64, screen_image, 360)
            thumbnails.append(thumb)
            # Keep detector synced so manual screen reads don't get re-triggered in auto mode
            self.detector.mark_analyzed(screen_image)

        if attached_images:
            for mime_type, raw_b64 in attached_images:
                clean_b64 = raw_b64.split(",", 1)[-1].strip()
                norm_mime, norm_b64, thumb = await asyncio.to_thread(
                    self._normalize_attached_image, mime_type, clean_b64
                )
                images_payload.append((norm_mime, norm_b64))
                thumbnails.append(thumb)

        entry = {
            "id": entry_id,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "source": source,
            "prompt": prompt.strip(),
            "context_used": self.config.context.strip(),
            "thumbnails": thumbnails,
            "provider": "Google Gemini" if self.config.api_key.strip() else "",
            "model": self.config.model,
            "text": "",
            "sources": [],
            "done": False,
            "error": None,
        }

        # For non-auto triggers, publish the card immediately so the user gets instant feedback.
        # For auto triggers, wait until the first few chars confirm it's NOT [[SIN_CAMBIOS]].
        publish_immediately = source != "auto"
        if publish_immediately:
            self._append_entry(entry)
            await self.broadcast({"type": "analysis_start", "entry": entry})

        self._analysis_task = asyncio.create_task(
            self._run_stream(
                entry,
                images_payload,
                prompt,
                auto_mode_skip=(source == "auto"),
                card_published=publish_immediately,
            )
        )
        return entry_id

    def _append_entry(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)
        # Keep memory bounded to last 40 cards
        if len(self.entries) > 40:
            self.entries = self.entries[-40:]

    def _normalize_attached_image(
        self, mime_type: str, b64_data: str
    ) -> tuple[str, str, str]:
        raw = base64.b64decode(b64_data)
        with Image.open(io.BytesIO(raw)) as img:
            _, resized_b64 = encode_image_jpeg(
                img, max_width=self.config.max_image_width, quality=self.config.jpeg_quality
            )
            thumb = make_thumbnail_base64(img, max_width=360)
        return "image/jpeg", resized_b64, thumb

    async def _run_stream(
        self,
        entry: dict[str, Any],
        images_payload: list[tuple[str, str]],
        prompt: str,
        *,
        auto_mode_skip: bool = False,
        card_published: bool = True,
    ) -> None:
        entry_id = entry["id"]
        skip_token_upper = NO_CHANGE_TOKEN.upper()
        await self.set_status("analyzing", f"Analizando con {self.config.model}…")
        chunks: list[str] = []
        sources: list[dict[str, str]] = []
        prefix_buf = ""
        skipped = False

        async def ensure_published(initial_text: str = "") -> None:
            nonlocal card_published
            if not card_published:
                self._append_entry(entry)
                await self.broadcast({"type": "analysis_start", "entry": entry})
                card_published = True
            if initial_text:
                chunks.append(initial_text)
                entry["text"] = "".join(chunks)
                await self.broadcast(
                    {"type": "analysis_chunk", "id": entry_id, "delta": initial_text}
                )

        async def on_attempt(pid: str, model_id: str, is_fallback: bool) -> None:
            provider_name = PROVIDERS[pid].display_name
            entry["provider"] = provider_name
            entry["model"] = model_id
            label = (
                f"Respaldo · {provider_name} ({model_id})…"
                if is_fallback
                else f"Analizando con {model_id}…"
            )
            await self.set_status("analyzing", label)
            if card_published:
                await self.broadcast(
                    {
                        "type": "analysis_meta",
                        "id": entry_id,
                        "provider": provider_name,
                        "model": model_id,
                    }
                )
            await self.broadcast(
                {"type": "quota", "quota": self.quota.get_snapshot(self.config)}
            )

        async def on_web_search(query: str) -> None:
            short_q = query if len(query) <= 44 else f"{query[:44]}…"
            await self.set_status("analyzing", f"🌐 Buscando en internet: {short_q}")

        try:
            async for delta in stream_with_failover(
                cfg=self.config,
                quota=self.quota,
                images=images_payload,
                user_context=self.config.context,
                user_prompt=prompt,
                history=self.chat_memory if self.chat_memory else None,
                auto_mode_skip=auto_mode_skip,
                sources_out=sources,
                gemini_cached_models=self.gemini_cached_models,
                on_attempt=on_attempt,
                on_web_search=on_web_search,
                gemini_stream_fn=stream_gemini_analysis,
            ):
                if auto_mode_skip and not card_published:
                    prefix_buf += delta
                    trimmed = prefix_buf.lstrip()
                    trimmed_upper = trimmed.upper()
                    if not trimmed:
                        continue
                    if trimmed_upper.startswith(skip_token_upper):
                        skipped = True
                        break
                    if skip_token_upper.startswith(trimmed_upper):
                        # Still possibly forming [[SIN_CAMBIOS]]; keep buffering briefly
                        continue
                    # Diverged from skip token -> publish real answer immediately!
                    await ensure_published(prefix_buf)
                    prefix_buf = ""
                    continue

                chunks.append(delta)
                entry["text"] = "".join(chunks)
                await self.broadcast(
                    {"type": "analysis_chunk", "id": entry_id, "delta": delta}
                )

            # Flush short buffered response if stream ended before diverging
            if auto_mode_skip and not card_published and not skipped:
                cleaned_buf = prefix_buf.strip()
                if not cleaned_buf or cleaned_buf.upper().startswith(skip_token_upper):
                    skipped = True
                else:
                    await ensure_published(prefix_buf)

            if skipped:
                await self.set_status(
                    "watching",
                    f"Sin preguntas nuevas · Vigilando Monitor {self.config.monitor_index}",
                )
                await asyncio.sleep(1.5)
                return

            full_text = "".join(chunks).strip()
            entry["text"] = full_text
            entry["sources"] = sources[:6]
            entry["done"] = True
            if full_text:
                user_note = prompt.strip() or "[Captura de pantalla analizada]"
                self.chat_memory.append({"role": "user", "text": user_note})
                self.chat_memory.append({"role": "model", "text": full_text})
                if len(self.chat_memory) > 16:
                    self.chat_memory = self.chat_memory[-16:]

            await self.broadcast(
                {
                    "type": "analysis_done",
                    "id": entry_id,
                    "text": full_text,
                    "sources": entry["sources"],
                    "provider": entry.get("provider", ""),
                    "model": entry.get("model", ""),
                }
            )
        except asyncio.CancelledError:
            if card_published:
                entry["done"] = True
                if not entry["text"]:
                    entry["error"] = "Análisis cancelado."
                await self.broadcast(
                    {
                        "type": "analysis_done",
                        "id": entry_id,
                        "text": entry["text"],
                        "cancelled": True,
                    }
                )
            raise
        except Exception as exc:
            err_msg = str(exc)
            if not card_published:
                self._append_entry(entry)
                await self.broadcast({"type": "analysis_start", "entry": entry})
                card_published = True
            entry["done"] = True
            entry["error"] = err_msg
            await self.broadcast(
                {"type": "analysis_error", "id": entry_id, "error": err_msg}
            )
            await self.set_status("error", "Error al consultar Gemini")
            await asyncio.sleep(2.5)
        finally:
            self._update_idle_status()
            await self.broadcast({"type": "status", "status": self.status})
            await self.broadcast(
                {"type": "quota", "quota": self.quota.get_snapshot(self.config)}
            )

    async def _watch_loop(self) -> None:
        """Poll Monitor N every ~0.45s in Automatic mode with scroll-stabilization debounce."""
        poll_interval = 0.45
        while not self._stop_event.is_set():
            try:
                if (
                    not self.config.auto_mode
                    or self.config.auto_paused
                    or not self.config.has_any_api_key()
                ):
                    await asyncio.sleep(0.4)
                    continue

                if self.is_analyzing():
                    await asyncio.sleep(0.4)
                    continue

                img = await asyncio.to_thread(
                    capture_monitor_image, self.config.monitor_index
                )
                input_idle = get_external_input_idle_seconds()
                result = self.detector.evaluate(
                    img, now=time.monotonic(), input_idle_seconds=input_idle
                )

                if result.state == "stabilizing":
                    rem = result.remaining_seconds
                    await self.set_status(
                        "stabilizing",
                        f"Esperando que termines de escribir / moverte ({rem:.1f}s)…",
                        remaining_seconds=rem,
                    )
                elif result.state == "trigger" and result.should_analyze:
                    await self.trigger_analysis(
                        source="auto",
                        screen_image=img,
                        prompt="",
                    )
                else:
                    await self.set_status(
                        "watching",
                        f"Automático · Vigilando Monitor {self.config.monitor_index}",
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                await self.set_status("error", f"Error de captura: {exc}")
                await asyncio.sleep(1.5)

            await asyncio.sleep(poll_interval)


engine = CopilotEngine()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await engine.start()
    try:
        yield
    finally:
        await engine.stop()


app = FastAPI(title="DualMind", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    monitors = await asyncio.to_thread(list_monitors)
    return {
        "version": __version__,
        "config": engine.config.to_public_dict(),
        "quota": engine.quota.get_snapshot(engine.config),
        "monitors": monitors,
        "status": engine.status,
        "entries": engine.entries,
    }


@app.get("/api/quota")
async def get_quota() -> dict[str, Any]:
    return {"quota": engine.quota.get_snapshot(engine.config)}


@app.post("/api/quota/reset")
async def reset_quota(req: QuotaResetRequest) -> dict[str, Any]:
    engine.quota.reset_cooldowns(req.provider_id)
    snap = engine.quota.get_snapshot(engine.config)
    await engine.broadcast({"type": "quota", "quota": snap})
    return {"quota": snap}


@app.post("/api/providers/test")
async def api_test_provider(req: ProviderTestRequest) -> dict[str, Any]:
    pid = req.provider_id.strip().lower()
    if pid not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Proveedor inválido: {pid}")
    key = (req.api_key or engine.config.get_provider_key(pid)).strip()
    model = (req.model or engine.config.get_provider_model(pid)).strip()
    if not key:
        raise HTTPException(
            status_code=400,
            detail=f"Ingresa la API key de {PROVIDERS[pid].display_name} primero.",
        )

    try:
        res = await test_provider_connection(pid, key, model)
        # Save key & model on successful test
        if req.api_key and req.api_key.strip():
            if pid == "gemini":
                engine.config.api_key = key
            else:
                setattr(engine.config, f"{pid}_api_key", key)
        if req.model and req.model.strip():
            if pid == "gemini":
                engine.config.model = res["model"]
            else:
                setattr(engine.config, f"{pid}_model", res["model"])
        save_config(engine.config)

        raw_hdrs = res.get("headers") or {}
        engine.quota.record_success(
            pid,
            res["model"],
            headers=httpx.Headers(raw_hdrs) if raw_hdrs else None,
        )
        snap = engine.quota.get_snapshot(engine.config)
        await engine.broadcast({"type": "config", "config": engine.config.to_public_dict()})
        await engine.broadcast({"type": "quota", "quota": snap})
        return {
            "ok": True,
            "message": res["message"],
            "model": res["model"],
            "config": engine.config.to_public_dict(),
            "quota": snap,
        }
    except QuotaExceededError as qerr:
        engine.quota.record_quota_exceeded(
            pid,
            model,
            str(qerr),
            retry_after_seconds=qerr.retry_after_seconds,
            is_daily=qerr.is_daily,
        )
        snap = engine.quota.get_snapshot(engine.config)
        await engine.broadcast({"type": "quota", "quota": snap})
        raise HTTPException(status_code=429, detail=str(qerr)) from qerr
    except Exception as exc:
        engine.quota.record_error(pid, model, str(exc))
        snap = engine.quota.get_snapshot(engine.config)
        await engine.broadcast({"type": "quota", "quota": snap})
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/monitors")
async def get_monitors() -> dict[str, Any]:
    monitors = await asyncio.to_thread(list_monitors)
    return {"monitors": monitors}


@app.get("/api/monitors/{monitor_index}/preview")
async def get_monitor_preview(monitor_index: int) -> Response:
    try:
        img = await asyncio.to_thread(capture_monitor_image, monitor_index)
        raw_bytes, _ = await asyncio.to_thread(encode_image_jpeg, img, 640, 74)
        return Response(content=raw_bytes, media_type="image/jpeg")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/config")
async def update_config(update: ConfigUpdate) -> dict[str, Any]:
    cfg = await engine.apply_config_update(update)
    return {"config": cfg, "status": engine.status}


@app.post("/api/models")
async def fetch_models(req: ModelsRequest) -> dict[str, Any]:
    api_key = (req.api_key or engine.config.api_key).strip()
    if not api_key:
        raise HTTPException(
            status_code=400, detail="Ingresa tu API key de Google AI Studio."
        )
    try:
        models = await list_available_models(api_key)
        engine.gemini_cached_models = [m["id"] for m in models]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # If user provided a valid key via this call, persist it and auto-select best model if empty
    if req.api_key and req.api_key.strip():
        engine.config.api_key = api_key
        if not engine.config.model or engine.config.model not in {m["id"] for m in models}:
            engine.config.model = pick_best_default_model(models)
        save_config(engine.config)
        engine._update_idle_status()
        await engine.broadcast({"type": "config", "config": engine.config.to_public_dict()})
        await engine.broadcast({"type": "status", "status": engine.status})

    return {
        "models": models,
        "selected_model": engine.config.model,
        "config": engine.config.to_public_dict(),
    }


@app.post("/api/analyze")
async def analyze_now(req: AnalyzeRequest) -> dict[str, Any]:
    screen_img: Image.Image | None = None
    if req.include_screen:
        try:
            screen_img = await asyncio.to_thread(
                capture_monitor_image, engine.config.monitor_index
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error al capturar pantalla: {exc}") from exc

    attached = [(item.mime_type, item.data) for item in req.images]
    if screen_img is None and not attached and not req.prompt.strip():
        raise HTTPException(
            status_code=400,
            detail="Activa la captura de pantalla, adjunta una imagen o escribe una pregunta.",
        )

    if attached and screen_img is None:
        source = "manual_upload"
    elif screen_img is not None:
        source = "manual_screen"
    else:
        source = "manual_chat"

    try:
        entry_id = await engine.trigger_analysis(
            source=source,
            screen_image=screen_img,
            attached_images=attached,
            prompt=req.prompt,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"id": entry_id}


@app.post("/api/cancel")
async def cancel_current() -> dict[str, Any]:
    await engine.cancel_analysis()
    return {"ok": True}


@app.post("/api/history/clear")
async def clear_history() -> dict[str, Any]:
    await engine.clear_history()
    return {"ok": True}


@app.get("/api/update/check")
async def api_check_update() -> dict[str, Any]:
    from app.updater import check_for_update

    info = await asyncio.to_thread(check_for_update, timeout=5.0)
    if info is None:
        return {
            "update_available": False,
            "current_version": __version__,
        }
    return {
        "update_available": True,
        "current_version": __version__,
        "latest_version": info.version,
        "html_url": info.html_url,
        "notes": info.notes,
    }


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    engine.clients.add(ws)
    try:
        await ws.send_json(
            {
                "type": "init",
                "config": engine.config.to_public_dict(),
                "quota": engine.quota.get_snapshot(engine.config),
                "status": engine.status,
                "entries": engine.entries,
            }
        )
        while True:
            # Keep socket alive; client pings or simple heartbeats
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        engine.clients.discard(ws)
