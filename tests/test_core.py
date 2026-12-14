"""Automated tests for Screen Copilot core logic and FastAPI endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import AppConfig, load_config, save_config
from app.gemini_client import pick_best_default_model, _model_rank
from app.screen import (
    ScreenChangeDetector,
    capture_monitor_image,
    encode_image_jpeg,
    list_monitors,
)
from app.server import app


def _make_screen(bg: tuple[int, int, int], rect: tuple[int, int, int, int] | None = None) -> Image.Image:
    img = Image.new("RGB", (640, 360), bg)
    if rect is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle(rect, fill=(240, 240, 240))
    return img


def test_detector_waits_debounce_after_scroll_then_triggers() -> None:
    detector = ScreenChangeDetector(debounce_seconds=3.5, sensitivity="medium")
    screen_a = _make_screen((20, 20, 20), (40, 40, 300, 180))
    screen_b = _make_screen((20, 20, 20), (40, 120, 560, 300))
    screen_c = _make_screen((220, 220, 220), (10, 10, 200, 100))

    # Mark initial baseline analyzed
    detector.mark_analyzed(screen_a)

    # t=0.0: user starts scrolling (screen_b) -> stabilizing, must NOT trigger yet
    r1 = detector.evaluate(screen_b, now=0.0)
    assert r1.state == "stabilizing"
    assert not r1.should_analyze

    # t=1.5: user keeps scrolling (screen_c) -> timer resets to 3.5s from t=1.5
    r2 = detector.evaluate(screen_c, now=1.5)
    assert r2.state == "stabilizing"
    assert not r2.should_analyze

    # t=4.0: 2.5s since last motion (< 3.5s) -> still stabilizing
    r3 = detector.evaluate(screen_c, now=4.0)
    assert r3.state == "stabilizing"
    assert not r3.should_analyze

    # t=5.1: 3.6s since last motion (>= 3.5s) -> triggers!
    r4 = detector.evaluate(screen_c, now=5.1)
    assert r4.state == "trigger"
    assert r4.should_analyze

    # t=6.0: no further changes -> stays idle, never re-triggers
    r5 = detector.evaluate(screen_c, now=6.0)
    assert r5.state == "idle"
    assert not r5.should_analyze


def test_detector_skips_when_returning_to_same_analyzed_screen() -> None:
    detector = ScreenChangeDetector(debounce_seconds=3.0, sensitivity="medium")
    screen_a = _make_screen((20, 20, 20), (50, 50, 250, 250))
    screen_b = _make_screen((230, 230, 230))

    detector.mark_analyzed(screen_a)

    # User scrolls down briefly to B, then right back to A
    assert detector.evaluate(screen_b, now=0.0).state == "stabilizing"
    assert detector.evaluate(screen_a, now=1.0).state == "stabilizing"

    # After 3.5s stable on A, detector sees it matches last_analyzed -> unchanged!
    res = detector.evaluate(screen_a, now=4.5)
    assert res.state == "unchanged"
    assert not res.should_analyze


def test_detector_ignores_taskbar_clock_changes() -> None:
    detector = ScreenChangeDetector(
        debounce_seconds=2.0, sensitivity="high", ignore_taskbar=True
    )
    base = _make_screen((30, 30, 30))
    detector.mark_analyzed(base)

    # Modify only the bottom 4% (Windows taskbar area)
    with_clock_change = base.copy()
    draw = ImageDraw.Draw(with_clock_change)
    draw.rectangle((500, 345, 639, 359), fill=(255, 255, 255))

    res = detector.evaluate(with_clock_change, now=1.0)
    assert res.state == "idle"
    assert not res.should_analyze


def test_config_persistence_and_masking(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(
        api_key="AIzaSyDUMMYKEY1234567890",
        model="gemini-3.8-flash",
        monitor_index=1,
        auto_mode=True,
        debounce_seconds=4.0,
        context="Traduce al español",
    )
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.api_key == "AIzaSyDUMMYKEY1234567890"
    assert loaded.debounce_seconds == 4.0
    assert loaded.context == "Traduce al español"

    pub = loaded.to_public_dict()
    assert "api_key" not in pub
    assert pub["has_api_key"] is True
    assert pub["api_key_masked"].startswith("AIzaSy")
    assert pub["api_key_masked"].endswith("7890")


def test_model_ranking_prefers_newest_stable_flash() -> None:
    models = [
        {"id": "gemini-2.5-pro", "display_name": "Pro"},
        {"id": "gemini-3.8-flash", "display_name": "3.8 Flash"},
        {"id": "gemini-3.6-flash", "display_name": "3.6 Flash"},
        {"id": "gemini-3.8-flash-preview", "display_name": "3.8 Flash Preview"},
    ]
    models.sort(key=lambda m: _model_rank(m["id"]), reverse=True)
    assert pick_best_default_model(models) == "gemini-3.8-flash"


def test_monitor_detection_primary_first_and_encoding() -> None:
    monitors = list_monitors()
    assert len(monitors) >= 1
    assert monitors[0]["index"] == 1
    if any(m["is_primary"] for m in monitors):
        assert monitors[0]["is_primary"] is True

    sample = _make_screen((40, 60, 80), (50, 50, 300, 200))
    raw, b64 = encode_image_jpeg(sample, max_width=800)
    assert len(raw) > 100
    assert len(b64) > 100


def test_fastapi_endpoints(monkeypatch) -> None:
    import app.server as server_mod

    monkeypatch.setattr(
        server_mod,
        "capture_monitor_image",
        lambda _idx=1: _make_screen((25, 35, 55), (20, 20, 400, 220)),
    )

    with TestClient(app) as client:
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "DualMind" in r_home.text

        r_state = client.get("/api/state")
        assert r_state.status_code == 200
        data = r_state.json()
        assert "config" in data and "monitors" in data and "status" in data
        assert len(data["monitors"]) >= 1

        r_prev = client.get("/api/monitors/1/preview")
        assert r_prev.status_code == 200
        assert r_prev.headers["content-type"] == "image/jpeg"
        assert len(r_prev.content) > 100


def test_auto_mode_silently_skips_no_change_token(monkeypatch) -> None:
    import asyncio
    import app.server as server_mod

    async def fake_stream_skip(**_kwargs):
        yield "[["
        yield "SIN_"
        yield "CAMBIOS]]"

    monkeypatch.setattr(server_mod, "stream_gemini_analysis", fake_stream_skip)

    async def run() -> None:
        eng = server_mod.CopilotEngine()
        eng.config.api_key = "AIzaTEST"
        eng.config.model = "gemini-3.8-flash"
        eng.chat_memory = [
            {"role": "user", "text": "[Captura]"},
            {"role": "model", "text": "Colombia: Bogotá"},
        ]

        await eng.trigger_analysis(
            source="auto",
            screen_image=_make_screen((10, 10, 10)),
            prompt="",
        )
        assert eng._analysis_task is not None
        await eng._analysis_task
        # Must NOT add any card or pollute chat memory when skipped
        assert len(eng.entries) == 0
        assert len(eng.chat_memory) == 2

    asyncio.run(run())


def test_auto_mode_publishes_new_answer_and_passes_history(monkeypatch) -> None:
    import asyncio
    import app.server as server_mod

    captured_calls: list[dict] = []

    async def fake_stream_new(**kwargs):
        captured_calls.append(kwargs)
        yield "Próxima "
        yield "Centauri (4,24 años luz)."

    monkeypatch.setattr(server_mod, "stream_gemini_analysis", fake_stream_new)

    async def run() -> None:
        eng = server_mod.CopilotEngine()
        eng.config.api_key = "AIzaTEST"
        eng.config.model = "gemini-3.8-flash"
        eng.chat_memory = [
            {"role": "user", "text": "[Captura]"},
            {"role": "model", "text": "Colombia: Bogotá"},
        ]

        await eng.trigger_analysis(
            source="auto",
            screen_image=_make_screen((20, 20, 20)),
            prompt="",
        )
        assert eng._analysis_task is not None
        await eng._analysis_task

        assert len(captured_calls) == 1
        assert captured_calls[0]["auto_mode_skip"] is True
        assert captured_calls[0]["history"] is not None
        assert len(captured_calls[0]["history"]) >= 2

        assert len(eng.entries) == 1
        assert eng.entries[0]["text"] == "Próxima Centauri (4,24 años luz)."
        assert eng.entries[0]["done"] is True
        assert len(eng.chat_memory) == 4

    asyncio.run(run())


def test_detector_catches_single_typed_line_via_local_tile() -> None:
    detector = ScreenChangeDetector(debounce_seconds=3.0, sensitivity="medium")
    base = Image.new("RGB", (1920, 1080), (25, 25, 25))
    detector.mark_analyzed(base, now=0.0)

    # Simulate typing a single new question line in Notepad (~350x20 px -> ~0.3% of screen)
    with_line = base.copy()
    draw = ImageDraw.Draw(with_line)
    draw.rectangle((40, 200, 390, 218), fill=(220, 220, 220))

    r1 = detector.evaluate(with_line, now=0.5)
    assert r1.state == "stabilizing"
    assert not r1.should_analyze

    # After 3.2s of calm -> triggers cleanly!
    r2 = detector.evaluate(with_line, now=3.8)
    assert r2.state == "trigger"
    assert r2.should_analyze
    assert r2.reason == "change"


def test_detector_periodic_10s_fallback_catches_subtle_edit_and_ignores_identical() -> None:
    detector = ScreenChangeDetector(
        debounce_seconds=3.0, sensitivity="low", periodic_check_seconds=10.0
    )
    base = Image.new("RGB", (1920, 1080), (25, 25, 25))
    detector.mark_analyzed(base, now=0.0)

    # Completely identical screen at t=11s -> must NOT trigger
    r_idle = detector.evaluate(base, now=11.0)
    assert r_idle.state == "idle"
    assert not r_idle.should_analyze

    # Subtle edit below 'low' instant threshold (e.g. a few small characters)
    subtle = base.copy()
    draw = ImageDraw.Draw(subtle)
    draw.rectangle((60, 220, 140, 232), fill=(180, 180, 180))

    # At t=15s (only 4s after last check at t=11s) -> still idle
    r_wait = detector.evaluate(subtle, now=15.0)
    assert not r_wait.should_analyze

    # At t=21.5s (>= 10s since t=11s) -> periodic fallback catches it!
    r_periodic = detector.evaluate(subtle, now=21.5)
    assert r_periodic.state == "trigger"
    assert r_periodic.should_analyze
    assert r_periodic.reason == "periodic"


def test_detector_waits_until_user_finishes_typing_long_sentence() -> None:
    detector = ScreenChangeDetector(
        debounce_seconds=3.5, sensitivity="medium", periodic_check_seconds=10.0
    )
    base = Image.new("RGB", (1920, 1080), (25, 25, 25))
    detector.mark_analyzed(base, now=0.0)

    # User types slowly from t=1s to t=13s (past both 3.5s debounce AND 10s periodic mark!)
    frame = base.copy()
    draw = ImageDraw.Draw(frame)
    for step in range(1, 13):
        # Add a couple characters each second
        x = 40 + step * 16
        draw.rectangle((x, 200, x + 12, 214), fill=(220, 220, 220))
        res = detector.evaluate(frame, now=float(step), input_idle_seconds=0.3)
        assert not res.should_analyze, f"Must not capture mid-sentence at t={step}s"
        assert res.state == "stabilizing"

    # User stops typing at t=12s; at t=14s (only 2s idle < 3.5s) -> still waiting
    r_almost = detector.evaluate(frame, now=14.0, input_idle_seconds=2.0)
    assert not r_almost.should_analyze
    assert r_almost.state == "stabilizing"

    # At t=15.6s (3.6s idle >= 3.5s) -> triggers with complete sentence!
    r_done = detector.evaluate(frame, now=15.6, input_idle_seconds=3.6)
    assert r_done.should_analyze
    assert r_done.state == "trigger"


def test_auto_mode_waits_for_explicit_start_click(monkeypatch, tmp_path: Path) -> None:
    import asyncio
    import app.server as server_mod

    monkeypatch.setattr(server_mod, "save_config", lambda _cfg: None)

    async def run() -> None:
        eng = server_mod.CopilotEngine()
        eng.config.api_key = "AIzaTEST"
        eng.config.auto_mode = False
        eng.config.auto_paused = False

        # Switching Manual -> Auto must keep monitoring paused until user clicks Start
        pub = await eng.apply_config_update(server_mod.ConfigUpdate(auto_mode=True))
        assert pub["auto_mode"] is True
        assert pub["auto_paused"] is True
        assert eng.status["phase"] == "paused"

        # Clicking "Iniciar monitoreo" (auto_paused=False) starts watching
        pub2 = await eng.apply_config_update(server_mod.ConfigUpdate(auto_paused=False))
        assert pub2["auto_mode"] is True
        assert pub2["auto_paused"] is False
        assert eng.status["phase"] == "watching"

    asyncio.run(run())


def test_updater_version_comparison_and_asset_selection() -> None:
    from app.updater import is_newer_version, parse_version, select_installer_asset

    assert parse_version("v1.2.3") == (1, 2, 3)
    assert is_newer_version("v1.0.1", "1.0.0") is True
    assert is_newer_version("1.1.0", "1.0.9") is True
    assert is_newer_version("v1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False

    assets = [
        {"name": "source.zip", "browser_download_url": "https://example.com/source.zip"},
        {
            "name": "DualMind_Setup_1.1.0.exe",
            "browser_download_url": "https://example.com/DualMind_Setup_1.1.0.exe",
        },
    ]
    picked = select_installer_asset(assets)
    assert picked is not None
    assert picked["name"] == "DualMind_Setup_1.1.0.exe"
    assert select_installer_asset([assets[0]]) is None


def test_v121_chart_mermaid_and_quota_endpoints() -> None:
    from app.gemini_client import BASE_SYSTEM_PROMPT
    from app.version import __version__

    assert __version__ == "1.2.1"
    assert "```chart" in BASE_SYSTEM_PROMPT
    assert "```mermaid" in BASE_SYSTEM_PROMPT

    with TestClient(app) as client:
        r_state = client.get("/api/state")
        assert r_state.status_code == 200
        body = r_state.json()
        assert body["version"] == "1.2.1"
        assert "quota" in body
        assert len(body["quota"]["providers"]) == 5

        r_html = client.get("/")
        assert "plotly.min.js" in r_html.text
        assert "mermaid.min.js" in r_html.text
        assert "quotaPill" in r_html.text


def test_backup_provider_two_pass_web_search_and_sources(tmp_path: Path) -> None:
    import asyncio
    from app.providers import QuotaTracker, stream_with_failover

    cfg = AppConfig(
        api_key="",
        openrouter_api_key="sk-or-TEST",
        openrouter_model="openrouter/free",
        web_search=True,
    )
    tracker = QuotaTracker(usage_path=tmp_path / "usage_ws.json")
    sources: list[dict[str, str]] = []
    searched_queries: list[str] = []
    pass_contexts: list[str] = []

    async def fake_openrouter(**kwargs):
        ctx = kwargs.get("web_search_context", "")
        pass_contexts.append(ctx)
        if not ctx:
            # Pass 1: model emits [[BUSCAR: ...]] split across chunks
            yield "[["
            yield "BUSCAR: elecciones Colombia 2026"
            yield "]]"
        else:
            # Pass 2: model receives real web results and answers cleanly
            yield "Según los resultados de 2026, "
            yield "la información actualizada está confirmada."

    async def fake_search(q: str) -> list[dict[str, str]]:
        searched_queries.append(q)
        return [
            {
                "title": "Resultados Elecciones 2026",
                "uri": "https://example.com/elecciones-2026",
                "snippet": "Resumen actualizado de 2026.",
            }
        ]

    async def run() -> None:
        chunks = []
        async for part in stream_with_failover(
            cfg=cfg,
            quota=tracker,
            images=[],
            user_prompt="¿Qué pasó en las elecciones de 2026?",
            sources_out=sources,
            openai_stream_fn=fake_openrouter,
            web_search_fn=fake_search,
        ):
            chunks.append(part)

        full = "".join(chunks)
        assert "BUSCAR" not in full
        assert "información actualizada está confirmada" in full
        assert searched_queries == ["elecciones Colombia 2026"]
        assert len(pass_contexts) == 2
        assert "Resultados Elecciones 2026" in pass_contexts[1]
        assert len(sources) == 1
        assert sources[0]["uri"] == "https://example.com/elecciones-2026"

    asyncio.run(run())


def test_failover_switches_from_gemini_429_to_groq_and_tracks_quota(tmp_path: Path) -> None:
    import asyncio
    from app.gemini_client import QuotaExceededError
    from app.providers import QuotaTracker, stream_with_failover

    cfg = AppConfig(
        api_key="AIzaTEST",
        model="gemini-3.8-flash",
        groq_api_key="gsk_TEST_KEY",
        groq_model="meta-llama/llama-4-scout-17b-16e-instruct",
        auto_failover=True,
        rotate_gemini_models=True,
    )
    tracker = QuotaTracker(usage_path=tmp_path / "usage.json")
    attempts: list[tuple[str, str, bool]] = []

    async def fake_gemini(**kwargs):
        raise QuotaExceededError(
            "gemini",
            kwargs["model"],
            "429 RESOURCE_EXHAUSTED",
            retry_after_seconds=45.0,
            is_daily=False,
        )
        yield ""  # pragma: no cover

    async def fake_openai(**kwargs):
        hdrs = kwargs.get("response_headers_out")
        if hdrs is not None:
            hdrs["x-ratelimit-remaining-requests"] = "28"
            hdrs["x-ratelimit-limit-requests"] = "30"
        yield "Respuesta desde "
        yield "Groq respaldo."

    async def on_attempt(pid: str, model_id: str, is_fb: bool) -> None:
        attempts.append((pid, model_id, is_fb))

    async def run() -> None:
        chunks = []
        async for part in stream_with_failover(
            cfg=cfg,
            quota=tracker,
            images=[],
            user_prompt="Hola",
            gemini_cached_models=["gemini-3.8-flash", "gemini-3.6-flash"],
            on_attempt=on_attempt,
            gemini_stream_fn=fake_gemini,
            openai_stream_fn=fake_openai,
        ):
            chunks.append(part)

        assert "".join(chunks) == "Respuesta desde Groq respaldo."
        # Must try primary Gemini, rotate to alternate Gemini Flash, then failover to Groq
        assert attempts[0] == ("gemini", "gemini-3.8-flash", False)
        assert attempts[1] == ("gemini", "gemini-3.6-flash", True)
        assert attempts[2] == ("groq", "meta-llama/llama-4-scout-17b-16e-instruct", True)

        snap = tracker.get_snapshot(cfg)
        assert snap["summary_state"] == "fallback"
        assert snap["active_provider"] == "groq"
        groq_row = next(p for p in snap["providers"] if p["id"] == "groq")
        assert groq_row["requests_today"] == 1
        assert groq_row["remaining_requests"] == 28
        assert groq_row["limit_requests"] == 30

        # Reset cooldown brings Gemini back to ready
        tracker.reset_cooldowns("gemini")
        snap2 = tracker.get_snapshot(cfg)
        assert snap2["summary_state"] == "ready"
        assert snap2["active_provider"] == "gemini"

    asyncio.run(run())
