# GForm AI Automator

Web-based Google Form & custom Next.js survey inspector, multi-API AI response synthesizer, and parallel batch automator with Access Key gating, IP-lock monitoring, Light/Dark themes, and Vercel serverless support.

## Features
- **Universal Google Form Parser (`FB_PUBLIC_LOAD_DATA_`)**: Decodes Short Answer, Paragraph, Multiple Choice, Dropdown, Checkboxes, Linear Scale, Rating, Multiple Choice Grid, Checkbox Grid, Date (with/without year & time), Time & Duration, `"Other"` options (`__other_option__` + `.other_option_response`), Responder Email (`emailAddress`), Validation Rules, and Multi-Page Conditional Branching (`pageHistory`). Also parses custom Next.js Server Action surveys (`submitSurvey`).
- **Blocker & Gate Detection**: Explicitly detects sign-in gates (`accounts.google.com`), closed forms, verified-email restrictions, CAPTCHAs, and File Upload questions instead of failing silently.
- **Multi-API Pool & Parallel Workers**: Rotate multiple provider accounts/keys (Groq, Gemini, OpenRouter `:free`, Pollinations, Ollama, OpenAI-compatible) with automatic `429` cooldown failover and `1–8` parallel workers.
- **Access Key Gate & Dedicated Admin Portal (`/admin`)**:
  - Users can generate their own Access Key (`pending` by default) from the main UI (`/`), then wait for approval.
  - Admins manage keys on `/admin`: approve/revoke keys, issue keys directly, set per-key IP limits (`max_ips`, default `1` to prevent key sharing/reselling) and run quotas (`max_runs`), reset bound IPs, and inspect live usage + IP-mismatch violation logs.
- **Light / Dark Theme Toggle**: Persistent UI theme switcher (`Light` / `Dark`) on both `/` and `/admin`.
- **Dual Mode (Local Flask + Stateless Vercel Serverless)**: Uses browser-orchestrated `/api/run-chunk` batches when deployed on Vercel (avoiding background-thread termination) and supports Turso libSQL HTTP persistence.

## Requirements
- Python 3.12+ (tested on Python 3.14.4)
- `Flask==3.1.3`, `httpx==0.28.1`, `beautifulsoup4==4.14.3`

## Local Setup & Run
```powershell
cd C:\Users\user\.gemini\antigravity\scratch\gform-automator
python -m pip install -r requirements.txt
copy .env.example .env
python app.py
```
- Main app: `http://127.0.0.1:8787/`
- Admin portal: `http://127.0.0.1:8787/admin`
- `.env` is loaded automatically on startup. If `GFORM_ADMIN_PASSWORD` is unset locally, `app.py` generates a random password once at startup and prints it to stdout.

## Deploying to Vercel (Free Hobby Plan)
Vercel natively detects [`app.py`](app.py) as the Flask entrypoint and applies [`vercel.json`](vercel.json) (`maxDuration: 60` seconds per chunk invocation).

Set these Environment Variables in Vercel (**Project Settings -> Environment Variables**):
- `GFORM_ADMIN_PASSWORD` *(required)* — password for signing into `/admin`
- `GFORM_ADMIN_SECRET` *(recommended)* — random 64-char hex secret used to sign admin session cookies
- `TURSO_DATABASE_URL` *(recommended for persistent keys/logs)* — e.g. `libsql://your-db-org.turso.io`
- `TURSO_AUTH_TOKEN` *(required when using Turso)* — Turso read/write auth token
- `GFORM_AI_API_KEY` *(required)* — API key for the default Azure OpenAI endpoint used for all AI generation
- `GFORM_AI_MODEL` *(optional)* — deployment/model name, defaults to `gpt-4o`
- `GFORM_AI_BASE_URL` *(optional)* — override the default endpoint `https://ttsfacelessyt-resource.services.ai.azure.com/openai/v1/responses`

> Without `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`, Vercel falls back to ephemeral `/tmp/gform_automator.db`, which resets across cold starts (`ephemeral_warning` is shown in `/admin`).

## Run Tests
```powershell
cd C:\Users\user\.gemini\antigravity\scratch\gform-automator
python -m unittest discover -s tests -v
```
