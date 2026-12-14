"""Multi-provider vision AI client (Gemini + Groq + OpenRouter + GitHub Models + Mistral)
with automatic quota failover, Gemini model rotation, and live quota tracking.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx

from app.config import AppConfig
from app.gemini_client import (
    BASE_SYSTEM_PROMPT,
    NO_CHANGE_TOKEN,
    QuotaExceededError,
    list_available_models,
    parse_retry_after_seconds,
    pick_best_default_model,
    stream_gemini_analysis,
)
from app.paths import get_user_data_dir
from app.web_search import format_search_results_for_prompt, search_web_free

USAGE_PATH = get_user_data_dir() / "usage.json"
SEARCH_TAG_PREFIX = "[[BUSCAR:"
_SEARCH_TAG_RE = re.compile(r"^\s*`*\[\[\s*BUSCAR\s*:\s*(.+?)\s*\]\]`*", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    display_name: str
    endpoint: str
    signup_url: str
    default_model: str
    supports_web_search: bool = False


PROVIDERS: dict[str, ProviderSpec] = {
    "gemini": ProviderSpec(
        id="gemini",
        display_name="Google Gemini",
        endpoint="https://generativelanguage.googleapis.com/v1beta",
        signup_url="https://aistudio.google.com/apikey",
        default_model="gemini-3.8-flash",
        supports_web_search=True,
    ),
    "groq": ProviderSpec(
        id="groq",
        display_name="Groq",
        endpoint="https://api.groq.com/openai/v1/chat/completions",
        signup_url="https://console.groq.com/keys",
        default_model="meta-llama/llama-4-scout-17b-16e-instruct",
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        display_name="OpenRouter",
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        signup_url="https://openrouter.ai/keys",
        default_model="openrouter/free",
    ),
    "github": ProviderSpec(
        id="github",
        display_name="GitHub Models",
        endpoint="https://models.github.ai/inference/chat/completions",
        signup_url="https://github.com/settings/tokens",
        default_model="openai/gpt-4o-mini",
    ),
    "mistral": ProviderSpec(
        id="mistral",
        display_name="Mistral",
        endpoint="https://api.mistral.ai/v1/chat/completions",
        signup_url="https://console.mistral.ai/api-keys",
        default_model="mistral-small-latest",
    ),
}

PROVIDER_IDS = ("gemini", "groq", "openrouter", "github", "mistral")


@dataclass
class ProviderQuotaState:
    provider_id: str
    requests_today: int = 0
    cooldown_until: float = 0.0
    is_daily_exhausted: bool = False
    remaining_requests: int | None = None
    limit_requests: int | None = None
    last_model: str = ""
    last_error: str = ""
    last_ok_ts: float = 0.0


class QuotaTracker:
    """Tracks per-provider daily usage, real rate-limit headers, and active cooldowns."""

    def __init__(self, usage_path: Path = USAGE_PATH) -> None:
        self._usage_path = usage_path
        self._day = date.today().isoformat()
        self._states: dict[str, ProviderQuotaState] = {
            pid: ProviderQuotaState(provider_id=pid) for pid in PROVIDER_IDS
        }
        self._load_daily_usage()

    def _ensure_today(self) -> None:
        today = date.today().isoformat()
        if today != self._day:
            self._day = today
            for st in self._states.values():
                st.requests_today = 0
                st.is_daily_exhausted = False
                st.cooldown_until = 0.0
                st.last_error = ""
            self._save_daily_usage()

    def _load_daily_usage(self) -> None:
        if not self._usage_path.exists():
            return
        try:
            raw = json.loads(self._usage_path.read_text(encoding="utf-8"))
            if raw.get("day") != self._day:
                return
            counts = raw.get("counts") or {}
            for pid, cnt in counts.items():
                if pid in self._states:
                    self._states[pid].requests_today = max(0, int(cnt))
        except Exception:
            pass

    def _save_daily_usage(self) -> None:
        try:
            self._usage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "day": self._day,
                "counts": {pid: st.requests_today for pid, st in self._states.items()},
            }
            self._usage_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def is_in_cooldown(self, provider_id: str, now: float | None = None) -> bool:
        self._ensure_today()
        st = self._states.get(provider_id)
        if not st:
            return False
        ts = time.time() if now is None else now
        if st.cooldown_until > ts:
            return True
        # Cooldown expired -> clear flags cleanly
        if st.cooldown_until > 0:
            st.cooldown_until = 0.0
            st.is_daily_exhausted = False
        return False

    def cooldown_remaining(self, provider_id: str, now: float | None = None) -> int:
        st = self._states.get(provider_id)
        if not st:
            return 0
        ts = time.time() if now is None else now
        return max(0, int(round(st.cooldown_until - ts)))

    def record_success(
        self,
        provider_id: str,
        model_id: str,
        headers: httpx.Headers | None = None,
    ) -> None:
        self._ensure_today()
        st = self._states.setdefault(provider_id, ProviderQuotaState(provider_id=provider_id))
        st.requests_today += 1
        st.cooldown_until = 0.0
        st.is_daily_exhausted = False
        st.last_model = model_id
        st.last_error = ""
        st.last_ok_ts = time.time()
        if headers is not None:
            rem = headers.get("x-ratelimit-remaining-requests")
            lim = headers.get("x-ratelimit-limit-requests")
            if rem is not None:
                try:
                    st.remaining_requests = int(float(rem))
                except ValueError:
                    pass
            if lim is not None:
                try:
                    st.limit_requests = int(float(lim))
                except ValueError:
                    pass
        self._save_daily_usage()

    def record_quota_exceeded(
        self,
        provider_id: str,
        model_id: str,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        is_daily: bool = False,
        now: float | None = None,
    ) -> None:
        self._ensure_today()
        st = self._states.setdefault(provider_id, ProviderQuotaState(provider_id=provider_id))
        ts = time.time() if now is None else now
        wait_s = retry_after_seconds if retry_after_seconds is not None else (3600.0 if is_daily else 65.0)
        st.cooldown_until = ts + max(10.0, float(wait_s))
        st.is_daily_exhausted = is_daily
        st.last_model = model_id
        st.last_error = message[:220]
        if is_daily:
            st.remaining_requests = 0

    def record_error(self, provider_id: str, model_id: str, message: str) -> None:
        self._ensure_today()
        st = self._states.setdefault(provider_id, ProviderQuotaState(provider_id=provider_id))
        st.last_model = model_id
        st.last_error = message[:220]

    def reset_cooldowns(self, provider_id: str | None = None) -> None:
        targets = [provider_id] if provider_id else list(self._states.keys())
        for pid in targets:
            st = self._states.get(pid)
            if st:
                st.cooldown_until = 0.0
                st.is_daily_exhausted = False
                st.last_error = ""

    def get_snapshot(self, cfg: AppConfig, now: float | None = None) -> dict[str, Any]:
        self._ensure_today()
        ts = time.time() if now is None else now
        items: list[dict[str, Any]] = []
        active_provider: str | None = None
        active_model: str = ""

        ordered_ids = ["gemini"] + [p for p in cfg.fallback_order if p != "gemini"]
        for pid in ordered_ids:
            spec = PROVIDERS[pid]
            st = self._states[pid]
            configured = bool(cfg.get_provider_key(pid))
            in_cd = self.is_in_cooldown(pid, now=ts)
            rem_s = self.cooldown_remaining(pid, now=ts)

            if not configured:
                status = "unconfigured"
                status_text = "Sin clave"
            elif in_cd and st.is_daily_exhausted:
                status = "exhausted"
                status_text = "Cuota agotada"
            elif in_cd:
                status = "cooldown"
                status_text = f"Pausa ({rem_s}s)"
            else:
                status = "ready"
                if st.remaining_requests is not None and st.limit_requests:
                    status_text = f"Disponible ({st.remaining_requests}/{st.limit_requests})"
                elif st.remaining_requests is not None:
                    status_text = f"Disponible ({st.remaining_requests} rest.)"
                else:
                    status_text = "Disponible"

            if active_provider is None and status == "ready":
                active_provider = pid
                active_model = cfg.get_provider_model(pid)

            items.append(
                {
                    "id": pid,
                    "name": spec.display_name,
                    "signup_url": spec.signup_url,
                    "configured": configured,
                    "status": status,
                    "status_text": status_text,
                    "cooldown_seconds": rem_s,
                    "requests_today": st.requests_today,
                    "remaining_requests": st.remaining_requests,
                    "limit_requests": st.limit_requests,
                    "model": cfg.get_provider_model(pid),
                    "last_error": st.last_error,
                    "supports_web_search": spec.supports_web_search,
                }
            )

        any_configured = any(i["configured"] for i in items)
        any_ready = active_provider is not None

        if not any_configured:
            summary_state = "unconfigured"
            summary_label = "Sin API Key"
        elif any_ready and active_provider == "gemini":
            g_cnt = self._states["gemini"].requests_today
            summary_state = "ready"
            summary_label = f"Gemini · {g_cnt} hoy"
        elif any_ready and active_provider is not None:
            spec = PROVIDERS[active_provider]
            g_rem = self.cooldown_remaining("gemini", now=ts)
            summary_state = "fallback"
            suffix = f" · Gemini en {g_rem}s" if 0 < g_rem < 600 else " (respaldo)"
            summary_label = f"{spec.display_name}{suffix}"
        else:
            summary_state = "exhausted"
            g_rem = self.cooldown_remaining("gemini", now=ts)
            summary_label = (
                f"Cuota en pausa ({g_rem}s)" if 0 < g_rem < 600 else "Cuota agotada"
            )

        return {
            "day": self._day,
            "summary_state": summary_state,
            "summary_label": summary_label,
            "active_provider": active_provider,
            "active_model": active_model,
            "providers": items,
        }


def _build_system_and_user_prompt(
    user_context: str,
    user_prompt: str,
    has_images: bool,
    auto_mode_skip: bool,
    allow_web_search_tag: bool = False,
) -> tuple[str, str]:
    today_str = datetime.now().strftime("%Y-%m-%d")
    system_text = f"{BASE_SYSTEM_PROMPT}\n\nFecha actual: {today_str}."
    if allow_web_search_tag:
        system_text += (
            "\n\n### Búsqueda web en tiempo real disponible:\n"
            "Si la pregunta o contenido en pantalla involucra hechos recientes, noticias, elecciones, "
            "gobernantes actuales, premios, resultados deportivos, precios, versiones recientes de software "
            "o cualquier dato de 2025/2026 posterior a tu fecha de corte (o del cual no estés seguro):\n"
            "- NUNCA respondas 'hasta mi fecha de corte' ni asumas que aún no ha ocurrido.\n"
            "- Responde EXCLUSIVAMENTE con una sola línea en este formato exacto:\n"
            "  [[BUSCAR: consulta precisa para buscar en internet]]\n"
            "- DualMind ejecutará la búsqueda web al instante y te entregará los resultados reales para que respondas.\n"
            "- Si la pregunta NO requiere internet (matemáticas, código, traducciones, conceptos generales), "
            "responde directamente sin usar [[BUSCAR: ...]]."
        )
    if user_context.strip():
        system_text += (
            "\n\n### Contexto e instrucciones activas del usuario:\n"
            f"{user_context.strip()}"
        )

    if user_prompt.strip():
        prompt_text = user_prompt.strip()
    elif has_images and auto_mode_skip:
        prompt_text = (
            "[LECTURA AUTOMÁTICA DE PANTALLA]\n"
            "Observa la captura actual y compárala con tus respuestas anteriores en esta sesión:\n"
            "- Si hay preguntas, problemas, errores o contenido NUEVO que aún NO hayas respondido, "
            "responde ÚNICAMENTE a lo nuevo (omite por completo cualquier pregunta que ya respondiste antes).\n"
            f"- Si TODAS las preguntas o el contenido relevante en pantalla ya fueron respondidos anteriormente "
            f"(o no hay nada nuevo que responder), responde EXCLUSIVAMENTE con el token exacto: {NO_CHANGE_TOKEN}"
        )
    elif has_images:
        prompt_text = (
            "Analiza lo que aparece en esta captura/imagen según el contexto activo. "
            "Si ya respondiste algunas de las preguntas visibles en turnos anteriores, "
            "enfócate solo en las preguntas o contenido nuevo."
        )
    else:
        raise ValueError("No hay imagen ni mensaje para analizar.")
    return system_text, prompt_text


async def stream_openai_compatible(
    *,
    provider_id: str,
    endpoint: str,
    api_key: str,
    model: str,
    images: list[tuple[str, str]],
    user_context: str = "",
    user_prompt: str = "",
    history: list[dict[str, Any]] | None = None,
    auto_mode_skip: bool = False,
    allow_web_search_tag: bool = False,
    web_search_context: str = "",
    response_headers_out: dict[str, str] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream multimodal chat completions from Groq, OpenRouter, GitHub Models, or Mistral."""
    key = api_key.strip()
    if not key:
        raise ValueError(f"Falta configurar la API key de {provider_id}.")

    system_text, prompt_text = _build_system_and_user_prompt(
        user_context=user_context,
        user_prompt=user_prompt,
        has_images=bool(images),
        auto_mode_skip=auto_mode_skip,
        allow_web_search_tag=allow_web_search_tag,
    )
    if web_search_context.strip():
        prompt_text = f"{prompt_text}\n\n{web_search_context.strip()}"

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_text}]
    if history:
        for turn in history[-10:]:
            role = "assistant" if turn.get("role") == "model" else "user"
            text = (turn.get("text") or "").strip()
            if text:
                messages.append({"role": role, "content": text[:1600]})

    if images:
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
        for mime_type, b64_data in images:
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{b64_data}"},
                }
            )
        messages.append({"role": "user", "content": content_parts})
    else:
        messages.append({"role": "user", "content": prompt_text})

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if provider_id == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/SkyDrow1455/DualMind"
        headers["X-Title"] = "DualMind"

    body = {
        "model": model.strip(),
        "messages": messages,
        "temperature": 0.3,
        "stream": True,
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=15.0)) as client:
        async with client.stream("POST", endpoint, headers=headers, json=body) as resp:
            if response_headers_out is not None:
                for k, v in resp.headers.items():
                    response_headers_out[k.lower()] = v

            if resp.status_code != 200:
                raw_err = await resp.aread()
                msg = raw_err.decode("utf-8", errors="replace")[:400]
                try:
                    err_json = json.loads(msg)
                    if isinstance(err_json, dict):
                        err_obj = err_json.get("error")
                        if isinstance(err_obj, dict):
                            msg = str(err_obj.get("message") or msg)
                        elif isinstance(err_obj, str):
                            msg = err_obj
                except Exception:
                    pass

                low = msg.lower()
                if resp.status_code in (429, 402) or any(
                    tok in low for tok in ("rate limit", "quota", "too many requests", "credits")
                ):
                    retry_s, is_daily = parse_retry_after_seconds(resp.headers, msg)
                    raise QuotaExceededError(
                        provider_id,
                        model,
                        f"Cuota agotada en {PROVIDERS[provider_id].display_name}: {msg}",
                        retry_after_seconds=retry_s,
                        is_daily=is_daily,
                    )
                raise RuntimeError(
                    f"Error en {PROVIDERS[provider_id].display_name} ({resp.status_code}): {msg}"
                )

            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content")
                    if text:
                        yield text


async def test_provider_connection(
    provider_id: str,
    api_key: str,
    model: str,
) -> dict[str, Any]:
    """Quick lightweight text probe to verify a provider API key & quota status."""
    key = api_key.strip()
    if not key:
        raise ValueError("Ingresa una API key primero.")
    if provider_id not in PROVIDERS:
        raise ValueError(f"Proveedor desconocido: {provider_id}")

    spec = PROVIDERS[provider_id]
    model_id = (model or spec.default_model).strip()

    if provider_id == "gemini":
        models = await list_available_models(key)
        chosen = model_id if model_id else pick_best_default_model(models)
        # Tiny 1-token probe to verify active quota (not just key syntax)
        chunks = []
        async for part in stream_gemini_analysis(
            api_key=key,
            model=chosen,
            images=[],
            user_prompt="Responde solo: OK",
            web_search=False,
        ):
            chunks.append(part)
            if len("".join(chunks)) >= 4:
                break
        return {
            "ok": True,
            "provider": provider_id,
            "model": chosen,
            "message": f"Conectado y con cuota disponible ({chosen})",
        }

    resp_headers: dict[str, str] = {}
    chunks = []
    async for part in stream_openai_compatible(
        provider_id=provider_id,
        endpoint=spec.endpoint,
        api_key=key,
        model=model_id,
        images=[],
        user_prompt="Responde solo: OK",
        response_headers_out=resp_headers,
    ):
        chunks.append(part)
        if len("".join(chunks)) >= 4:
            break

    rem = resp_headers.get("x-ratelimit-remaining-requests")
    lim = resp_headers.get("x-ratelimit-limit-requests")
    extra = f" · cuota restante: {rem}/{lim}" if rem and lim else (f" · restante: {rem}" if rem else "")
    return {
        "ok": True,
        "provider": provider_id,
        "model": model_id,
        "headers": resp_headers,
        "message": f"Conectado y con cuota disponible ({model_id}){extra}",
    }


async def stream_with_failover(
    *,
    cfg: AppConfig,
    quota: QuotaTracker,
    images: list[tuple[str, str]],
    user_context: str = "",
    user_prompt: str = "",
    history: list[dict[str, Any]] | None = None,
    auto_mode_skip: bool = False,
    sources_out: list[dict[str, str]] | None = None,
    gemini_cached_models: list[str] | None = None,
    on_attempt: Callable[[str, str, bool], Awaitable[None]] | None = None,
    on_web_search: Callable[[str], Awaitable[None]] | None = None,
    gemini_stream_fn: Callable[..., AsyncGenerator[str, None]] | None = None,
    openai_stream_fn: Callable[..., AsyncGenerator[str, None]] | None = None,
    web_search_fn: Callable[[str], Awaitable[list[dict[str, str]]]] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Stream response with automatic failover:
    1. Tries Gemini primary model (+ up to 2 alternate Flash/Lite Gemini models if enabled).
    2. On HTTP 429 / QuotaExceededError (before streaming output), records cooldown and
       seamlessly switches to the next configured free vision provider (Groq, OpenRouter,
       GitHub Models, Mistral).
    """
    candidates: list[tuple[str, str, str]] = []  # (provider_id, api_key, model_id)
    cooldown_fallbacks: list[tuple[float, str, str, str]] = []

    # 1. Gemini primary + optional internal Flash/Lite model rotation
    g_key = cfg.get_provider_key("gemini")
    if g_key:
        primary_model = cfg.get_provider_model("gemini") or PROVIDERS["gemini"].default_model
        gemini_models = [primary_model]
        if cfg.rotate_gemini_models and gemini_cached_models:
            for alt in gemini_cached_models:
                if alt not in gemini_models and "flash" in alt.lower():
                    gemini_models.append(alt)
                    if len(gemini_models) >= 3:
                        break
        if not quota.is_in_cooldown("gemini"):
            for m in gemini_models:
                candidates.append(("gemini", g_key, m))
        else:
            cooldown_fallbacks.append(
                (quota.cooldown_remaining("gemini"), "gemini", g_key, primary_model)
            )

    # 2. Backup free vision providers in user's configured priority order
    if cfg.auto_failover or not g_key:
        for pid in cfg.fallback_order:
            key = cfg.get_provider_key(pid)
            if not key:
                continue
            model = cfg.get_provider_model(pid)
            if not quota.is_in_cooldown(pid):
                candidates.append((pid, key, model))
            else:
                cooldown_fallbacks.append((quota.cooldown_remaining(pid), pid, key, model))

    # If every configured provider is in cooldown, try the one closest to recovering
    if not candidates and cooldown_fallbacks:
        cooldown_fallbacks.sort(key=lambda x: x[0])
        _, pid, key, model = cooldown_fallbacks[0]
        candidates.append((pid, key, model))

    if not candidates:
        raise ValueError(
            "Configura al menos una API key (Gemini, Groq, OpenRouter, GitHub Models o Mistral) en Ajustes."
        )

    errors: list[str] = []
    gemini_quota_failures = 0
    gemini_total_attempts = sum(1 for c in candidates if c[0] == "gemini")

    g_stream = gemini_stream_fn or stream_gemini_analysis
    o_stream = openai_stream_fn or stream_openai_compatible
    do_web_search = web_search_fn or search_web_free

    for idx, (pid, key, model_id) in enumerate(candidates):
        is_fallback = idx > 0 or pid != "gemini"
        if on_attempt is not None:
            await on_attempt(pid, model_id, is_fallback)

        yielded_any = False
        resp_headers: dict[str, str] = {}
        try:
            if pid == "gemini":
                async for delta in g_stream(
                    api_key=key,
                    model=model_id,
                    images=images,
                    user_context=user_context,
                    user_prompt=user_prompt,
                    history=history,
                    auto_mode_skip=auto_mode_skip,
                    web_search=cfg.web_search,
                    sources_out=sources_out,
                ):
                    yielded_any = True
                    yield delta
                quota.record_success("gemini", model_id)
                return
            else:
                spec = PROVIDERS[pid]
                enable_backup_search = bool(cfg.web_search)

                if not enable_backup_search:
                    async for delta in o_stream(
                        provider_id=pid,
                        endpoint=spec.endpoint,
                        api_key=key,
                        model=model_id,
                        images=images,
                        user_context=user_context,
                        user_prompt=user_prompt,
                        history=history,
                        auto_mode_skip=auto_mode_skip,
                        response_headers_out=resp_headers,
                    ):
                        yielded_any = True
                        yield delta
                    quota.record_success(
                        pid,
                        model_id,
                        headers=httpx.Headers(resp_headers) if resp_headers else None,
                    )
                    return

                # With web search enabled on backup providers: buffer briefly ONLY while
                # the leading characters could be `[[BUSCAR: ...]]`. Normal answers
                # diverge on the very first chunk and stream immediately!
                prefix_buf = ""
                streaming_direct = False
                search_query: str | None = None

                async for delta in o_stream(
                    provider_id=pid,
                    endpoint=spec.endpoint,
                    api_key=key,
                    model=model_id,
                    images=images,
                    user_context=user_context,
                    user_prompt=user_prompt,
                    history=history,
                    auto_mode_skip=auto_mode_skip,
                    allow_web_search_tag=True,
                    response_headers_out=resp_headers,
                ):
                    if streaming_direct:
                        yielded_any = True
                        yield delta
                        continue

                    prefix_buf += delta
                    cleaned = prefix_buf.lstrip(" \t\r\n`")
                    if not cleaned:
                        continue

                    cleaned_upper = cleaned.upper()
                    # Check if we already have a complete [[BUSCAR: ...]] tag
                    m_search = _SEARCH_TAG_RE.match(prefix_buf)
                    if m_search:
                        search_query = m_search.group(1).strip()
                        break

                    # Still possibly forming `[[BUSCAR: ...`? Keep buffering (cap 220 chars)
                    if (
                        len(cleaned) < 220
                        and (
                            SEARCH_TAG_PREFIX.startswith(cleaned_upper)
                            or cleaned_upper.startswith(SEARCH_TAG_PREFIX)
                        )
                    ):
                        continue

                    # Diverged from [[BUSCAR: -> flush immediately and stream directly!
                    streaming_direct = True
                    yielded_any = True
                    yield prefix_buf
                    prefix_buf = ""

                # If stream ended while buffering, check one last time for search tag
                if not streaming_direct and search_query is None and prefix_buf:
                    m_search = _SEARCH_TAG_RE.match(prefix_buf)
                    if m_search:
                        search_query = m_search.group(1).strip()
                    else:
                        yielded_any = True
                        yield prefix_buf

                # Pass 2: Execute free live web search and stream grounded answer!
                if search_query:
                    if on_web_search is not None:
                        await on_web_search(search_query)
                    web_results = await do_web_search(search_query)
                    if sources_out is not None:
                        seen_u = {s.get("uri") for s in sources_out}
                        for r in web_results:
                            if r["uri"] not in seen_u:
                                seen_u.add(r["uri"])
                                sources_out.append({"title": r["title"], "uri": r["uri"]})

                    web_ctx = format_search_results_for_prompt(search_query, web_results)
                    pass2_headers: dict[str, str] = {}
                    async for delta in o_stream(
                        provider_id=pid,
                        endpoint=spec.endpoint,
                        api_key=key,
                        model=model_id,
                        images=images,
                        user_context=user_context,
                        user_prompt=user_prompt,
                        history=history,
                        auto_mode_skip=False,
                        allow_web_search_tag=False,
                        web_search_context=web_ctx,
                        response_headers_out=pass2_headers,
                    ):
                        yielded_any = True
                        yield delta
                    final_hdrs = pass2_headers or resp_headers
                    quota.record_success(
                        pid,
                        model_id,
                        headers=httpx.Headers(final_hdrs) if final_hdrs else None,
                    )
                    return

                quota.record_success(
                    pid,
                    model_id,
                    headers=httpx.Headers(resp_headers) if resp_headers else None,
                )
                return
        except QuotaExceededError as qerr:
            errors.append(str(qerr))
            if pid == "gemini":
                gemini_quota_failures += 1
                # Only mark Gemini globally in cooldown once all attempted Gemini models hit 429
                if gemini_quota_failures >= gemini_total_attempts:
                    quota.record_quota_exceeded(
                        "gemini",
                        model_id,
                        str(qerr),
                        retry_after_seconds=qerr.retry_after_seconds,
                        is_daily=qerr.is_daily,
                    )
            else:
                quota.record_quota_exceeded(
                    pid,
                    model_id,
                    str(qerr),
                    retry_after_seconds=qerr.retry_after_seconds,
                    is_daily=qerr.is_daily,
                )
            if yielded_any or not cfg.auto_failover:
                raise
            # Seamlessly continue to next candidate in the chain!
            continue
        except Exception as exc:
            quota.record_error(pid, model_id, str(exc))
            errors.append(f"{PROVIDERS[pid].display_name}: {exc}")
            # If we already started streaming text or failover is off, surface error immediately
            if yielded_any or not cfg.auto_failover:
                raise
            # If another backup provider exists, try falling over gracefully
            if idx + 1 < len(candidates):
                continue
            raise

    raise RuntimeError(
        "Todos los proveedores configurados agotaron su cuota o fallaron:\n- "
        + "\n- ".join(errors)
    )
