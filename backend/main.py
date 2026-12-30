"""FastAPI backend for Umang Resume GPT with Groq SSE streaming."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, AsyncIterator

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from groq import APIError, AsyncGroq, AuthenticationError, RateLimitError
from pydantic import BaseModel, Field

from backend.prompts import CANDIDATE_NAME, get_system_prompt

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_INDEX = BASE_DIR / "frontend" / "index.html"
ENV_PATH = BASE_DIR / ".env"

load_dotenv(dotenv_path=ENV_PATH)

DEFAULT_MODEL = "openai/gpt-oss-20b"
MAX_HISTORY_MESSAGES = 60

app = FastAPI(title="Umang Resume GPT", version="1.0.0")

# In-memory multi-turn conversation store keyed by session_id (no exit/quit cutoff).
sessions: dict[str, list[dict[str, str]]] = {}
sessions_lock = asyncio.Lock()


def get_groq_model() -> str:
    """Return the configured Groq model name."""
    return os.getenv("GROQ_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def get_groq_api_key() -> str:
    """Return the configured Groq API key (empty string if unset)."""
    return os.getenv("GROQ_API_KEY", "").strip()


class HistoryMessage(BaseModel):
    role: str
    content: str


class ChatStreamRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=16000)
    history: list[HistoryMessage] | None = None


def _sanitize_history(raw_history: list[HistoryMessage] | None) -> list[dict[str, str]]:
    """Keep only valid user/assistant messages; never accept client system prompts."""
    if not raw_history:
        return []
    cleaned: list[dict[str, str]] = []
    for item in raw_history[-MAX_HISTORY_MESSAGES:]:
        role = item.role.strip().lower()
        content = item.content.strip()
        if role in {"user", "assistant"} and content:
            cleaned.append({"role": role, "content": content})
    return cleaned


def _sse_event(payload: dict[str, Any]) -> str:
    """Format a JSON object as a Server-Sent Event data frame."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.get("/")
async def serve_frontend() -> FileResponse:
    """Serve the single-file chat UI."""
    if not FRONTEND_INDEX.exists():
        raise HTTPException(status_code=404, detail="frontend/index.html not found.")
    return FileResponse(FRONTEND_INDEX)


@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    """Return server status and model configuration without exposing secrets."""
    return {
        "status": "ok",
        "candidate": CANDIDATE_NAME,
        "model": get_groq_model(),
        "api_key_configured": bool(get_groq_api_key()),
        "active_sessions": len(sessions),
    }


@app.post("/api/chat/reset/{session_id}")
async def reset_session(session_id: str) -> dict[str, str]:
    """Clear in-memory conversation history for the given session_id."""
    clean_id = session_id.strip()
    if not clean_id:
        raise HTTPException(status_code=400, detail="session_id cannot be empty.")
    async with sessions_lock:
        sessions.pop(clean_id, None)
    return {"status": "reset", "session_id": clean_id}


@app.post("/api/chat/stream")
async def chat_stream(payload: ChatStreamRequest, request: Request) -> StreamingResponse:
    """Stream an assistant reply over SSE while maintaining multi-turn session history."""
    session_id = payload.session_id.strip()
    user_message = payload.message.strip()

    if not session_id:
        raise HTTPException(status_code=400, detail="session_id cannot be empty.")
    if not user_message:
        raise HTTPException(status_code=400, detail="message cannot be empty.")

    model_name = get_groq_model()
    api_key = get_groq_api_key()

    async def event_generator() -> AsyncIterator[str]:
        if not api_key:
            yield _sse_event(
                {
                    "type": "error",
                    "message": (
                        "GROQ_API_KEY is not set. Add your key to the .env file "
                        "and restart the server."
                    ),
                }
            )
            return

        async with sessions_lock:
            existing = sessions.get(session_id)
            if existing is None:
                existing = _sanitize_history(payload.history)
                sessions[session_id] = existing

            existing.append({"role": "user", "content": user_message})
            if len(existing) > MAX_HISTORY_MESSAGES:
                existing = existing[-MAX_HISTORY_MESSAGES:]
                sessions[session_id] = existing

            messages_to_send = [
                {"role": "system", "content": get_system_prompt()},
                *existing,
            ]

        yield _sse_event({"type": "start", "session_id": session_id, "model": model_name})

        client = AsyncGroq(api_key=api_key)
        assistant_chunks: list[str] = []
        errored = False
        disconnected = False

        try:
            stream = await client.chat.completions.create(
                model=model_name,
                messages=messages_to_send,
                stream=True,
                temperature=0.3,
                max_completion_tokens=2048,
            )

            async for chunk in stream:
                if await request.is_disconnected():
                    disconnected = True
                    break

                if not chunk.choices:
                    continue

                delta = chunk.choices[0].delta
                content = getattr(delta, "content", None)
                if content:
                    assistant_chunks.append(content)
                    yield _sse_event({"type": "delta", "content": content})

        except AuthenticationError:
            errored = True
            yield _sse_event(
                {
                    "type": "error",
                    "message": "Invalid GROQ_API_KEY. Please check your key in .env and restart.",
                }
            )
        except RateLimitError:
            errored = True
            yield _sse_event(
                {
                    "type": "error",
                    "message": "Groq rate limit reached. Please wait a moment and try again.",
                }
            )
        except APIError as exc:
            errored = True
            yield _sse_event(
                {
                    "type": "error",
                    "message": f"Groq API error: {exc.message}",
                }
            )
        except Exception as exc:  # pragma: no cover - defensive SSE error boundary
            errored = True
            yield _sse_event(
                {
                    "type": "error",
                    "message": f"Unexpected server error: {exc}",
                }
            )
        finally:
            full_reply = "".join(assistant_chunks)
            async with sessions_lock:
                session_history = sessions.get(session_id)
                if session_history is not None:
                    if full_reply:
                        session_history.append({"role": "assistant", "content": full_reply})
                        if len(session_history) > MAX_HISTORY_MESSAGES:
                            sessions[session_id] = session_history[-MAX_HISTORY_MESSAGES:]
                    elif errored and session_history and session_history[-1]["role"] == "user":
                        # Remove unanswered user turn on hard error so retry stays clean.
                        session_history.pop()

            await client.close()

        if not errored and not disconnected:
            yield _sse_event({"type": "done", "session_id": session_id})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
