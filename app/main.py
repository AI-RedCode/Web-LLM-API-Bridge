from __future__ import annotations

import hmac
import json
import os
import subprocess
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.browser_engine import BrowserEngine
from app.models import ChatCompletionRequest, ChatMessage, ProviderCreateRequest
from app.provider_store import ProviderStore
from app.settings import (
    BASE_DIR,
    COMMON_TIMEZONES,
    USER_AGENT_PLATFORM_MAP,
    USER_AGENT_PRESETS,
    BrowserFingerprintSettings,
    load_browser_fingerprint_settings,
    save_browser_fingerprint_settings,
    settings,
)

store = ProviderStore()
engine = BrowserEngine(store)
DASHBOARD_PATH = BASE_DIR / "app" / "dashboard.html"
NOVNC_PATH = BASE_DIR / "novnc"
VNC_SETUP_PATH = BASE_DIR / "app" / "vnc_setup.sh"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    os.environ.setdefault("DISPLAY", ":99")
    _start_vnc()
    await engine.start()
    # Auto-restore saved sessions
    from app.settings import SESSIONS_DIR
    for p in store.list():
        if not p.enabled:
            continue
        session_file = SESSIONS_DIR / f"{p.name}.json"
        if session_file.exists():
            try:
                await engine.login(p.name)
            except Exception:  # noqa: S110, BLE001 - session may be stale, user can re-open
                pass
    try:
        yield
    finally:
        await engine.stop()


app = FastAPI(title="Web LLM API Bridge", version="1.0.0", lifespan=lifespan)
app.mount("/novnc", StaticFiles(directory=NOVNC_PATH), name="novnc")


async def require_api_key(request: Request) -> None:
    if not settings.api_key:
        return
    authorization = request.headers.get("authorization", "")
    if not hmac.compare_digest(
        authorization.encode("latin-1"),
        f"Bearer {settings.api_key}".encode(),
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


protected = [Depends(require_api_key)]


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> HTMLResponse:
    return HTMLResponse(DASHBOARD_PATH.read_text(encoding="utf-8"))


@app.get("/api/providers", dependencies=protected)
async def list_providers() -> dict[str, Any]:
    return {
        "providers": [
            provider.model_dump(mode="json")
            for provider in await engine.list_runtimes()
        ],
        "settings": {
            "port": settings.port,
            "default_model": settings.default_model,
        },
    }


@app.post("/api/providers", dependencies=protected)
async def add_provider(request: ProviderCreateRequest) -> dict[str, Any]:
    provider = store.upsert(request)
    return {"provider": provider.model_dump(mode="json")}


@app.post("/api/providers/{provider_name}/login", dependencies=protected)
async def login_provider(provider_name: str) -> dict[str, Any]:
    if not store.exists(provider_name):
        raise HTTPException(status_code=404, detail="Unknown provider")
    runtime = await engine.login(provider_name)
    return {"provider": runtime.model_dump(mode="json")}


@app.post("/api/providers/{provider_name}/session", dependencies=protected)
async def save_provider_session(provider_name: str) -> dict[str, Any]:
    if not store.exists(provider_name):
        raise HTTPException(status_code=404, detail="Unknown provider")
    runtime = await engine.save_session(provider_name)
    return {"provider": runtime.model_dump(mode="json")}


@app.post("/api/providers/{provider_name}/toggle", dependencies=protected)
async def toggle_provider(provider_name: str) -> dict[str, Any]:
    if not store.exists(provider_name):
        raise HTTPException(status_code=404, detail="Unknown provider")
    provider = store.toggle(provider_name)
    return {"provider": provider.model_dump(mode="json")}


@app.post("/api/providers/{provider_name}/delete", dependencies=protected)
async def delete_provider(provider_name: str) -> dict[str, Any]:
    if not store.exists(provider_name):
        raise HTTPException(status_code=404, detail="Unknown provider")
    store.delete(provider_name)
    return {"deleted": True}


@app.get("/api/settings/browser", dependencies=protected)
async def get_browser_settings() -> dict[str, Any]:
    return {
        "settings": load_browser_fingerprint_settings().model_dump(mode="json"),
        "options": {
            "timezones": list(COMMON_TIMEZONES),
            "user_agents": [
                {"label": label, "value": value}
                for label, value in USER_AGENT_PRESETS.items()
            ],
            "user_agent_platforms": USER_AGENT_PLATFORM_MAP,
        },
    }


@app.post("/api/settings/browser", dependencies=protected)
async def update_browser_settings(request: BrowserFingerprintSettings) -> dict[str, Any]:
    browser_settings = save_browser_fingerprint_settings(request)
    return {"settings": browser_settings.model_dump(mode="json")}


@app.get("/v1/models", dependencies=protected)
async def list_models() -> dict[str, Any]:
    providers = await engine.list_runtimes()
    return {
        "object": "list",
        "data": [
            {
                "id": provider.name,
                "object": "model",
                "created": 0,
                "owned_by": "Web-LLM-Bridge",
                "status": provider.status,
            }
            for provider in providers
            if provider.enabled
        ],
    }


@app.post("/v1/chat/completions", dependencies=protected)
async def chat_completions(request: ChatCompletionRequest):
    model = request.model or settings.default_model
    if not store.exists(model):
        raise HTTPException(status_code=404, detail=f"Unknown model/provider: {model}")
    if not store.load(model).enabled:
        raise HTTPException(status_code=404, detail=f"Unknown model/provider: {model}")

    if request.stream:
        return StreamingResponse(
            _stream_openai_events(model, request.messages),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    content = await engine.complete(model, request.messages)
    created = int(time.time())
    return JSONResponse(
        {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        }
    )


async def _stream_openai_events(
    model: str, messages: list[ChatMessage]
) -> AsyncIterator[str]:
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    initial = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }
    yield _sse(initial)
    try:
        async for chunk in engine.stream(model, messages):
            if not chunk:
                continue
            payload = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}],
            }
            yield _sse(payload)
        final = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield _sse(final)
        yield "data: [DONE]\n\n"
    except Exception as exc:  # noqa: BLE001 - stream errors need to reach clients.
        yield _sse({"error": {"message": str(exc), "type": "llm_bridge_error"}})
        yield "data: [DONE]\n\n"


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _start_vnc() -> None:
    if not VNC_SETUP_PATH.exists():
        raise RuntimeError(f"VNC setup script not found: {VNC_SETUP_PATH}")
    subprocess.run([str(VNC_SETUP_PATH)], cwd=str(BASE_DIR), check=True)
