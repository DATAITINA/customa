# CLAUDE.md — Customa

Customa gives every Nigerian food stand a friendly AI mascot ("character"). Customers scan the
stand's QR code, the character greets them, counts their plate, and every 6th plate earns a
**jara** (a free extra portion). Vendors get a live dashboard. Built on **MSFLib** for the
KodeHauz Decennium Sprint. Users are on cheap Android phones in Uyo; many speak light Pidgin.

`README.md` has the full product guide, and `docs/` has one doc per feature. Read the relevant
feature doc before changing a feature.

## Repo layout

```
backend/    FastAPI + MSFLib (Python 3.11, Poetry). All commands below run from here.
frontend/   React 18 + Vite + TypeScript PWA (pnpm, Node 20+)
docs/       one markdown doc per feature: how it works, setup, acceptance criteria
.github/workflows/plan-reminders.yml   cron (every 15 min) that calls the API with CRON_SECRET
backend/.github/workflows/             pytest, ruff, flake8 CI (template workflows)
marketing-out/                         generated marketing assets; not app code
```

## Backend commands (run in `backend/`)

```bash
poetry install
poetry run uvicorn app.main:app --reload            # http://localhost:8000/docs
poetry run python -m app.initial_data               # create tables + first vendor
poetry run pytest app/tests/services/test_bisi.py   # one file: fast, use this while iterating
poetry run pytest -n auto app/tests                 # full suite in parallel (serial takes ~6 min)
poetry run ruff check app && poetry run ruff format app
poetry run flake8
poetry run python app/services/eval.py              # Bisi chat golden eval (see "AI" below)
```

- Tests use SQLite files in `backend/tmp/` (one per xdist worker). No Postgres needed.
- `app/tests/conftest.py` imports `app.main`, so **every** test needs the whole app to import.
- `py-vapid` and `pywebpush` are imported by `app/services/alerts.py` and pinned in
  `requirements.txt`, but are **not in `pyproject.toml`**. After a fresh `poetry install`, run
  `poetry run pip install py-vapid==1.9.4 pywebpush==2.0.3` or the test suite can't load.
- MSFLib (`msflib*` Python packages, `@msflib/*` npm packages) comes from private repos. Never
  replace it with a public package of a similar name.

## Frontend commands (run in `frontend/`)

```bash
pnpm install          # needs NPM_TOKEN for @msflib/* from GitHub Packages
pnpm dev              # http://localhost:5173, set VITE_API_URL=http://localhost:8000/api/v1
pnpm tsc --noEmit     # typecheck
pnpm build            # tsc -b && vite build
```

Routes: customer page `/s/{slug}`, printable QR sign `/qr/{slug}`, vendor dashboard `/vendor`.

## Backend architecture: keep the layers

| Layer | Where | Rule |
|---|---|---|
| Routers | `app/api/api_v1/endpoints/` | Thin: HTTP in and out only. `public.py` = customer (no login), `stands.py` = vendor (member check). |
| Services | `app/services/` | All business rules live here. |
| Actions | `app/actions/` | MSFLib `ModelAction`s. **Every database write goes through an action.** |
| Models | `app/models/` | MSFLib `ModelBase` tables, one file per feature. |
| Event bus | `app/eventbus/` | The jara is issued by a `visit-create-pre-commit` listener, in the same transaction as the plate. |
| Settings | `app/core/config.py` | `CustomaSettings` (namespace `CUSTOMA`): defaults for all stands, overridable per stand via msflib-workspace-config. |

- **Use MSFLib before writing your own.** Check what MSFLib modules provide (auth, workspaces,
  tiered settings, event bus, ai-core, ai-api, conversation, drivelink) and follow the README's
  "How MSFLib carries the app" table. Where MSFLib has no module, build from its pieces
  (`ModelBase`, `ModelAction`, workspace-config), as payments and card recovery do.
- A stand is an MSFLib **workspace**. Vendor routes must check the signed-in account is a member
  of that stand.
- New per-stand switches go in `CustomaSettings` with a comment explaining them, and are read
  through the stand's resolved settings, not hard-coded.

## Database migrations

Production is Neon Postgres. Schema changes do **not** go through alembic autogenerate:
- Add a hand-written SQL file in `backend/scripts/migrations/` named `YYYY-MM-DD_<feature>.sql`.
- New tables/columns only, written so it is **safe to run twice** (`IF NOT EXISTS`,
  `DO $$ ... EXCEPTION WHEN duplicate_object`). Start with a comment saying what it adds.
- It is run on Neon **before** the backend deploy. Never edit a migration that has already shipped.

## AI (`app/services/bisi.py`, `stand_assistant.py`)

- The model comes from `msflib-ai-core` (`get_ai_dependencies(settings).get_llm()`), set by the
  `AI_CORE` settings / `LLM_*` env vars (OpenAI via the Vercel AI gateway). Count tokens with
  `TokenUsageCallback`. LLM calls have a hard timeout (`AI_TIMEOUT_SECONDS`).
- **Everything AI must have a no-AI fallback.** With no `LLM_API_KEY`, or on timeout/error, chat
  uses `quick_answer()` from the stand's own menu, and character suggestion uses
  `default_suggestion()`. The stand must keep working when the model is down.
- Guardrails for the character: 1–3 short sentences, warm, light Pidgin; **never invent menu
  items, prices, discounts or hours**; never ask for phone numbers, addresses or payment details;
  no health/money/family/religion/politics topics.
- Menu items are `{"item": str, "price": int | None}`. **A price can be missing or `None`**
  (vendor hasn't set it): check with `_has_price()`, never format or sort `m["price"]` directly.
  Unpriced items say the vendor can tell them the price.
- Structured LLM output is validated with a Pydantic schema, retried once, then a safe default.
- **Eval:** `app/services/eval.py` runs `chat_reply()` over the 30 cases in
  `app/services/golden_dataset.json`. It checks for invented prices, replies over 3 sentences,
  leaked `FOLLOWUP:` text and PII requests, and also tests `split_follow_up()`. Run it after any
  change to prompts, `quick_answer()` or reply parsing. With an LLM key set it makes real (paid,
  non-deterministic) model calls; without one every case uses the quick path.

## Security and privacy rules (don't weaken these)

- **One plate per window**, enforced with a DB row lock. A plate counts only with the QR's secret
  scan code. Card recovery never grants an extra plate.
- **Customers are anonymous** (a random key on their phone). Vendors never see phone numbers,
  chats or customer keys.
- **Phone numbers are never stored in plain text**: HMAC-SHA256 hash + masked form. PINs and codes
  are bcrypt-hashed (MSFLib security helpers). Unknown numbers must look exactly like wrong PINs.
- **Payments are Paystack test mode only.** Live keys are refused. Prices come from the server's
  menu, never the client. A payment is paid only after Paystack's verify call; the webhook is
  HMAC-SHA512 signed; mark paid exactly once.
- "Delete my data" must also cover any new per-customer table you add.
- Secrets live only in Vercel env vars. Never commit `.env` or keys; `SECRET_KEY` must never change
  (it keys the card-recovery hashes).
- Optional integrations (LLM, VAPID push, Termii SMS, Paystack, Cloudinary) must switch
  themselves off cleanly when their env vars are unset.

## Code style

- Python: line length 100 (ruff + flake8). Type hints on new functions. Short docstrings that say
  *why*, in plain English.
- Frontend: each feature lives in `frontend/src/features/<feature>/` with its own API module,
  components and CSS. API calls go through `@msflib/core`'s `configuredApiClient`
  (`src/api.ts`). Design for 360 px wide screens, big tap targets, small payloads, and both
  light and dark themes.
- User-facing copy is short, warm, plain English; the character may use light Pidgin.

## Tests

- API tests: `app/tests/api/api_v1/test_<feature>.py`, using the `session` and `client`
  fixtures, a `stand` fixture built with `create_stand(...)`, and external services
  (Paystack, Termii, push) replaced with fakes. Never call real external APIs from tests.
- Pure logic (no DB): `app/tests/services/test_<module>.py`, using `monkeypatch` for
  date/time helpers such as `today_in_nigeria`.
- `test_msflib_depth.py` tests against the real MSFLib packages (ai-api, access checks,
  drivelink). Keep it passing when touching those integrations.
- Every bug fix gets a regression test that fails before the fix.

## Deploy

Both apps run on Vercel with Neon Postgres. Order: run new SQL migrations on Neon, then
`cd backend && vercel --prod`, then `cd frontend && vercel --prod`. Vercel can't read the
private MSFLib repo, so the backend deploy uploads MSFLib wheels built locally into
`backend/vendor-wheels/` (not committed). Don't deploy unless asked.

## Windows / shell notes

- The dev machine is Windows (PowerShell + Git Bash). Piping a heredoc into
  `poetry run python -` hangs in PowerShell: write the script to a file and run that instead.
- Set `PYTHONIOENCODING=utf-8` when running scripts that print `₦` or emoji.
