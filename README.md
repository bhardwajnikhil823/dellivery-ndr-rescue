# Dellivery NDR Rescue

A FastAPI demo for handling non-delivery reports (NDRs) through a customer conversation and a lightweight Ops dashboard.

**Live demo:** [Open Delivery Ops](https://dellivery-ndr-rescue-r2bh.onrender.com/ops)

Demo uses the TMS sandbox. Customer messages are simulated through the API; Ops replies are recorded in the transcript.

## What it does

- Reads an NDR from the Dellivery TMS sandbox.
- Handles reattempt scheduling, address correction, prepaid conversion, RTO confirmation, and opt-out.
- Checks address pincodes with the TMS before updating an address.
- Uses an optional Cloudflare LLM classifier for ambiguous replies. TMS actions remain behind deterministic checks and customer confirmation.
- Uses Neon PostgreSQL when `DATABASE_URL` is set, with local SQLite at `data/conversations.sqlite3` as a fallback. TMS credentials are excluded from both.
- Shows conversations, message history, Ops assignment, and accepted recovery actions at `/ops`.
- Runs a background follow-up check every 15 seconds. The default reminder and Ops handoff thresholds are 30 and 90 minutes.

## Setup

Create a `.env` file with your own sandbox credentials:

```env
TMS_BASE_URL=https://your-tms-sandbox-host
TMS_API_KEY=your-tms-api-key
DATABASE_URL=your-postgres-connection-string
LLM_ENABLED=false

```

Optional Cloudflare configuration:

```env
LLM_ENABLED=true
LLM_PROVIDER=cloudflare
LLM_MODEL=@cf/meta/llama-3.1-8b-instruct-fp8-fast
CF_ACCOUNT_ID=your-cloudflare-account-id
CF_AI_TOKEN=your-cloudflare-api-token
```

Install and run:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open the Ops screen at `http://127.0.0.1:8000/ops`.

## Main endpoints

- `POST /api/eval/conversations` — start a conversation for an AWB.
- `POST /api/eval/conversations/{conversation_id}/messages` — submit a customer reply.
- `GET /api/ops/conversations` — list conversations and summary counts.
- `GET /api/ops/conversations/{conversation_id}` — view a conversation transcript.
- `POST /api/ops/conversations/{conversation_id}/takeover` — assign a conversation to Ops.
- `POST /api/ops/conversations/{conversation_id}/messages` — record an Ops reply in the demo transcript.

## Dataset evaluation

Keep the challenge JSONL files in `data/`. They are ignored by Git. Run the 300-row evaluator with LLM calls disabled and a temporary database:

```bash
DATABASE_URL= NDR_CONVERSATION_DB=/tmp/dellivery-eval.sqlite3 LLM_ENABLED=false PYTHONPATH=. python3 - <<'PY'
from datetime import datetime as BaseDateTime
from app import main

class FixedDateTime(BaseDateTime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 12, 21, 12, 0, 0)
        return value.replace(tzinfo=tz) if tz else value

main.datetime = FixedDateTime

from scripts.evaluate_samples import main_report
main_report()
PY
```

Latest result: 300 sample rows passed, zero errors.

## Demo boundaries

- Follow-up messages and Ops replies are recorded in the local transcript. No SMS or WhatsApp delivery provider is connected.
- Recovery action counts reflect accepted TMS actions, not confirmed successful deliveries.
- Cost per rescued shipment is not calculated because cost data is not available.
- The API and Ops screen are intended for a local demo; they do not include production authentication.


## Live demo

- Ops dashboard: https://dellivery-ndr-rescue-r2bh.onrender.com/ops
- Storage: Neon Postgres
- Hosting: Render free instance; the first request after inactivity may take longer.
- Customer messaging: Ops replies are recorded in the demo transcript; no SMS or WhatsApp channel is connected.
