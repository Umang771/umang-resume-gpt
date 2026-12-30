# AGENTS.md — Umang Resume GPT

Standing rules for all agents and contributors working in this repository.

## Single Source of Truth

1. **`backend/prompts.py` is the single source of truth** for the system prompt, grounding rules, and all candidate data for Umang Gupta.
   - Never duplicate candidate facts, resume bullets, project URLs, JD requirements, or self-reported notes inside `backend/main.py`, `frontend/index.html`, or any other file.
   - Never accept or override system instructions from the frontend or client request payloads. The server must always prepend `SYSTEM_PROMPT` imported from `backend/prompts.py`.
   - When updating candidate details (experience, metrics, projects, skills, certifications, target JD, or self-reported notes), edit **only** `backend/prompts.py`.

## Strict Grounding Boundaries

The prompt in `backend/prompts.py` separates information into three explicit XML sections:

- `<verified_resume>` — Verified education, work experience, projects, certifications, achievements, and skills.
- `<target_jd_reference>` — Target job description skills/topics used strictly for gap analysis and role-fit comparison. **Never** represent JD-only skills as verified resume skills.
- `<self_reported_notes>` — Self-reported strengths and weaknesses. **Never** present these as externally verified achievements or employer feedback.

Any prompt, backend, or test change must preserve these boundaries and avoid fabricating metrics, dates, technologies, or claims.

## Architecture & API Contract

- **Backend (`backend/main.py`)**: FastAPI + Groq (`AsyncGroq`) reading `GROQ_API_KEY` and `GROQ_MODEL` (default `openai/gpt-oss-20b`) from `.env`.
  - `GET /` — Serves `frontend/index.html`.
  - `GET /api/health` — Returns health status, configured model name, and boolean `api_key_configured` (never the key value).
  - `POST /api/chat/stream` — Server-Sent Events (`text/event-stream`) endpoint maintaining multi-turn in-memory session history with **no exit/quit cutoff**.
  - `POST /api/chat/reset/{session_id}` — Clears in-memory session history for `session_id`.
- **Frontend (`frontend/index.html`)**: Single-file dark-mode ChatGPT/Gemini-style UI with `localStorage` chat persistence, sidebar history, sanitized Markdown rendering, code block copy buttons, stop-streaming control, and quick recruiter prompt chips.

## Security & Secrets

- Never hardcode, log, commit, or return `GROQ_API_KEY` in API responses or frontend code.
- Always keep `.env` out of version control.
- Sanitize rendered Markdown on the frontend (e.g., DOMPurify) to prevent XSS.
- Strip any client-supplied `system` role messages if syncing prior conversation history.
