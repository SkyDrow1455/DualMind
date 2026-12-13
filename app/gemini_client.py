"""Async Google Gemini REST API client with dynamic model discovery and SSE streaming."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any

import httpx

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"


class QuotaExceededError(RuntimeError):
    """Raised when an AI provider returns HTTP 429 / quota exhaustion."""

    def __init__(
        self,
        provider_id: str,
        model_id: str,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        is_daily: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider_id = provider_id
        self.model_id = model_id
        self.retry_after_seconds = retry_after_seconds
        self.is_daily = is_daily


def parse_retry_after_seconds(
    headers: httpx.Headers | None, error_text: str
) -> tuple[float | None, bool]:
    """Extract retry delay (seconds) and whether the quota limit looks daily."""
    low = (error_text or "").lower()
    is_daily = any(
        marker in low
        for marker in (
            "per day",
            "daily",
            "requests per day",
            "rpd",
            "exceeded your current quota",
            "insufficient_quota",
            "limit: 0",
        )
    )

    if headers is not None:
        for hdr in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
            val = headers.get(hdr)
            if not val:
                continue
            val_s = val.strip().lower()
            try:
                return max(5.0, float(val_s)), is_daily
            except ValueError:
                # Parse Go-style durations like "1m20s" or "42.5s" or "500ms"
                m = re.match(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?$", val_s)
                if m and any(m.groups()):
                    hrs = float(m.group(1) or 0)
                    mins = float(m.group(2) or 0)
                    secs = float(m.group(3) or 0)
                    total = hrs * 3600 + mins * 60 + secs
                    if total > 0:
                        return max(5.0, total), is_daily

    # Parse hints inside error body like "Please retry in 38.4s"
    m_body = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", low)
    if m_body:
        return max(5.0, float(m_body.group(1))), is_daily

    return (3600.0 if is_daily else 65.0), is_daily

BASE_SYSTEM_PROMPT = """Eres DualMind, un asistente visual en tiempo real que observa el monitor principal del usuario (o las imágenes que adjunta) desde un segundo monitor.

Reglas clave:
1. Responde siempre en español (salvo que el contexto del usuario pida otro idioma).
2. Sé claro, directo y muy bien estructurado usando Markdown:
   - Si ves una **pregunta o problema de cálculo/matemáticas**, resuélvelo paso a paso con precisión y destaca la respuesta final.
   - Usa LaTeX (`$...$` o `$$...$$`) ÚNICAMENTE para ecuaciones, fracciones, integrales, raíces o fórmulas matemáticas reales. NUNCA envuelvas números simples, decimales, porcentajes, años luz o unidades en `$...$` ni uses `{,}` (escribe `4,24 años luz`, `9,8 m/s²`, `25%`, jamás `$4{,}24$`).
   - Si ves **código o un error/excepción**, explica brevemente la causa raíz y muestra la solución concreta en un bloque de código.
   - Si ves **documentación o texto en inglés** (u otro idioma), tradúcelo de forma natural o resúmelo según lo que sea más útil.
   - Si ves **aplicación, interfaz o herramienta**, identifica qué pantalla/menú es y explica qué hacer o cómo usar las opciones visibles.
   - **Gráficas y diagramas interactivos:** Cuando el usuario pida una gráfica/diagrama o cuando visualizar una función matemática, estadística o proceso haga la explicación mucho más clara, incluye un bloque especial:
     * **Funciones matemáticas (cálculo, física, curvas):** usa un bloque ```` ```chart ```` con JSON válido:
       ```chart
       {"mode":"function","title":"Título","xRange":[-5,5],"xLabel":"x","yLabel":"f(x)","functions":[{"expr":"x^2 - 4*x + 3","label":"f(x) = x² - 4x + 3","shadeRange":[1,3]}],"points":[{"x":2,"y":-1,"label":"Vértice (2,-1)"}]}
       ```
       (Usa sintaxis estándar en `expr`: `+ - * / ^`, `sin`, `cos`, `tan`, `sqrt`, `abs`, `ln`, `log`, `exp`, `pi`, `e`; `shadeRange` y `points` son opcionales).
     * **Gráficas de datos (barras, líneas, pastel, dispersión):** usa un bloque ```` ```chart ```` con JSON válido:
       ```chart
       {"type":"bar","title":"Título","xLabel":"Eje X","yLabel":"Eje Y","labels":["A","B","C"],"series":[{"name":"Serie 1","values":[10,25,18]}]}
       ```
       (`type` puede ser `"bar"`, `"line"`, `"area"`, `"scatter"` o `"pie"`).
     * **Diagramas de flujo, mapas conceptuales o arquitectura:** usa un bloque ```` ```mermaid ```` con sintaxis Mermaid válida (ej. `flowchart TD`, `mindmap`, `sequenceDiagram`).
     * Incluye gráficas solo cuando aporten valor visual real o se soliciten explícitamente.
   - Si el usuario definió un **Contexto de sesión**, priorízalo siempre como guía principal.
3. **No repitas lo ya respondido (MUY IMPORTANTE):** Revisa siempre tus respuestas anteriores en esta sesión. Si en la pantalla siguen visibles preguntas, problemas o contenido que YA respondiste antes, OMÍTELOS por completo y responde ÚNICAMENTE las preguntas o contenido NUEVO.
4. No digas "En la imagen puedo ver..." en cada respuesta; ve directo al grano para que sea cómodo leerlo de un vistazo en el segundo monitor."""

NO_CHANGE_TOKEN = "[[SIN_CAMBIOS]]"


def _model_rank(model_id: str) -> tuple[int, float, int]:
    """
    Rank models so the newest stable Flash model sorts first.
    Higher tuple = higher priority.
    """
    m = model_id.lower()
    # Skip non-chat/specialized endpoints
    is_flash = 1 if "flash" in m and "lite" not in m else 0
    is_flash_lite = 1 if "flash-lite" in m else 0
    is_pro = 1 if "pro" in m else 0
    is_stable = 0 if any(x in m for x in ("preview", "exp", "alpha", "beta")) else 1

    # Extract version number like 3.8, 3.5, 2.5, 2.0
    ver_match = re.search(r"gemini-(\d+(?:\.\d+)?)", m)
    version = float(ver_match.group(1)) if ver_match else 0.0

    # Prefer Flash (fast & great for real-time monitor reading), then Flash-Lite, then Pro
    tier = 3 if is_flash else (2 if is_flash_lite else (1 if is_pro else 0))
    return (tier, version, is_stable)


async def list_available_models(api_key: str) -> list[dict[str, str]]:
    """Fetch usable Gemini multimodal models directly from the user's API key."""
    key = api_key.strip()
    if not key:
        raise ValueError("Ingresa tu API key de Google AI Studio primero.")

    url = f"{GEMINI_API_BASE}/models"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(url, params={"key": key, "pageSize": 100})
        if resp.status_code != 200:
            detail = _extract_error(resp)
            raise RuntimeError(f"Error al consultar modelos ({resp.status_code}): {detail}")
        payload = resp.json()

    models: list[dict[str, str]] = []
    for item in payload.get("models", []):
        methods = item.get("supportedGenerationMethods", [])
        if "generateContent" not in methods:
            continue
        raw_name = item.get("name", "")
        model_id = raw_name.removeprefix("models/")
        lower = model_id.lower()
        # Filter to Gemini text/vision models (exclude embeddings, imagen, veo, tts, audio-only)
        if not lower.startswith("gemini-"):
            continue
        if any(
            skip in lower
            for skip in ("embedding", "aqa", "imagen", "veo", "tts", "robotics", "computer-use")
        ):
            continue
        models.append(
            {
                "id": model_id,
                "display_name": item.get("displayName", model_id),
                "description": (item.get("description") or "")[:140],
            }
        )

    models.sort(key=lambda m: _model_rank(m["id"]), reverse=True)
    return models


def pick_best_default_model(models: list[dict[str, str]]) -> str:
    if not models:
        return "gemini-2.5-flash"
    return models[0]["id"]


def _extract_error(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and "error" in data:
            return data["error"].get("message", resp.text)
    except Exception:
        pass
    return resp.text[:300]


async def stream_gemini_analysis(
    api_key: str,
    model: str,
    images: list[tuple[str, str]],  # list of (mime_type, base64_data)
    user_context: str = "",
    user_prompt: str = "",
    history: list[dict[str, Any]] | None = None,
    auto_mode_skip: bool = False,
    web_search: bool = True,
    sources_out: list[dict[str, str]] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Stream response text chunks from Gemini REST API (SSE).
    Supports screen captures, manually attached images, session context, follow-ups,
    and real-time Google Search grounding (`tools: [{"google_search": {}}]`).
    """
    key = api_key.strip()
    if not key:
        raise ValueError("Falta configurar la API key de Google AI Studio.")

    model_id = model.strip().removeprefix("models/")
    if not model_id:
        raise ValueError("No hay un modelo de Gemini seleccionado.")

    today_str = datetime.now().strftime("%Y-%m-%d")
    system_text = (
        f"{BASE_SYSTEM_PROMPT}\n\n"
        f"Fecha actual: {today_str}. "
        "Si la pregunta involucra hechos recientes, fechas actuales, noticias, premios, "
        "versiones recientes de software o datos posteriores a tu entrenamiento, "
        "usa la búsqueda web de Google para responder con información actualizada y verificada."
    )
    if user_context.strip():
        system_text += (
            "\n\n### Contexto e instrucciones activas del usuario:\n"
            f"{user_context.strip()}"
        )

    contents: list[dict[str, Any]] = []
    if history:
        # Keep recent session memory (last 12 messages = 6 analyses) so Gemini knows
        # exactly what questions/problems were already answered and avoids repeating them.
        for turn in history[-12:]:
            role = turn.get("role")
            text = (turn.get("text") or "").strip()
            if role in ("user", "model") and text:
                contents.append({"role": role, "parts": [{"text": text[:1800]}]})

    parts: list[dict[str, Any]] = []
    for mime_type, b64_data in images:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime_type,
                    "data": b64_data,
                }
            }
        )

    if user_prompt.strip():
        prompt_text = user_prompt.strip()
    elif images and auto_mode_skip:
        prompt_text = (
            "[LECTURA AUTOMÁTICA DE PANTALLA]\n"
            "Observa la captura actual y compárala con tus respuestas anteriores en esta sesión:\n"
            "- Si hay preguntas, problemas, errores o contenido NUEVO que aún NO hayas respondido, "
            "responde ÚNICAMENTE a lo nuevo (omite por completo cualquier pregunta que ya respondiste antes).\n"
            f"- Si TODAS las preguntas o el contenido relevante en pantalla ya fueron respondidos anteriormente "
            f"(o no hay nada nuevo que responder), responde EXCLUSIVAMENTE con el token exacto: {NO_CHANGE_TOKEN}"
        )
    elif images:
        prompt_text = (
            "Analiza lo que aparece en esta captura/imagen según el contexto activo. "
            "Si ya respondiste algunas de las preguntas visibles en turnos anteriores, "
            "enfócate solo en las preguntas o contenido nuevo (a menos que todas sean repetidas, "
            "en cuyo caso indica brevemente que ya fueron respondidas)."
        )
    else:
        raise ValueError("No hay imagen ni mensaje para analizar.")

    parts.append({"text": prompt_text})
    contents.append({"role": "user", "parts": parts})

    body: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_text}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.3,
        },
    }
    if web_search:
        body["tools"] = [{"google_search": {}}]

    url = f"{GEMINI_API_BASE}/models/{model_id}:streamGenerateContent"
    params = {"alt": "sse", "key": key}
    seen_uris: set[str] = set()

    async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=15.0)) as client:
        attempt_bodies = [body]
        if web_search:
            # Fallback without google_search if a specific model doesn't support search grounding
            fallback_body = {k: v for k, v in body.items() if k != "tools"}
            attempt_bodies.append(fallback_body)

        for idx, req_body in enumerate(attempt_bodies):
            async with client.stream("POST", url, params=params, json=req_body) as resp:
                if resp.status_code != 200:
                    raw_err = await resp.aread()
                    try:
                        err_json = json.loads(raw_err.decode("utf-8", errors="replace"))
                        msg = err_json.get("error", {}).get(
                            "message", raw_err.decode("utf-8", errors="replace")
                        )
                    except Exception:
                        msg = raw_err.decode("utf-8", errors="replace")[:300]

                    # Detect quota / rate-limit errors explicitly so DualMind can failover
                    low_msg = msg.lower()
                    if resp.status_code == 429 or any(
                        tok in low_msg
                        for tok in ("resource_exhausted", "quota", "rate limit", "too many requests")
                    ):
                        retry_s, is_daily = parse_retry_after_seconds(resp.headers, msg)
                        raise QuotaExceededError(
                            "gemini",
                            model_id,
                            f"Cuota de Gemini alcanzada ({model_id}): {msg}",
                            retry_after_seconds=retry_s,
                            is_daily=is_daily,
                        )

                    # Retry without google_search only if that tool caused a 400 error
                    if (
                        idx == 0
                        and len(attempt_bodies) > 1
                        and resp.status_code == 400
                        and ("google_search" in low_msg or "search" in low_msg or "tool" in low_msg)
                    ):
                        continue
                    raise RuntimeError(f"Error de Gemini API ({resp.status_code}): {msg}")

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

                    candidates = chunk.get("candidates") or []
                    for cand in candidates:
                        if sources_out is not None:
                            gm = cand.get("groundingMetadata") or {}
                            for gchunk in gm.get("groundingChunks") or []:
                                web = gchunk.get("web") or {}
                                uri = (web.get("uri") or "").strip()
                                title = (web.get("title") or uri).strip()
                                if uri and uri not in seen_uris:
                                    seen_uris.add(uri)
                                    sources_out.append({"title": title, "uri": uri})

                        content = cand.get("content") or {}
                        for part in content.get("parts") or []:
                            text = part.get("text")
                            if text:
                                yield text
                return
