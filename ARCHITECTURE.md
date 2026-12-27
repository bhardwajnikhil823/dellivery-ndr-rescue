# Architecture

## Scope

Dellivery NDR Rescue helps resolve failed deliveries by collecting a customer’s choice, validating it, and writing accepted actions to the Dellivery TMS sandbox. The Ops dashboard supports human takeover and follow-up.

```mermaid
flowchart LR
    Customer["Customer simulation via API"] --> App["FastAPI conversation flows"]
    Ops["Ops dashboard"] --> App
    App --> TMS["Dellivery TMS sandbox"]
    App --> DB["Neon Postgres"]
```

No SMS or WhatsApp provider is connected. Customer messages are simulated through the API; Ops replies are recorded in the transcript.

## Data model

Neon stores conversations in the `conversations` table:

- `conversation_id` — unique ID for a conversation.
- `payload` — JSON text containing the AWB, NDR reason, state, pending action, timestamps, Ops assignment, and message history.
- The TMS API key comes from the server environment and is not stored in the conversation payload.

The app currently allows multiple open conversations for the same AWB. Preventing that is a known gap.

## Application endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/ops` | Ops dashboard |
| POST | `/api/eval/conversations` | Start a conversation from an AWB |
| POST | `/api/eval/conversations/{conversation_id}/messages` | Submit a simulated customer message |
| GET | `/api/ops/conversations` | List conversations for Ops |
| POST | `/api/ops/conversations/{conversation_id}/takeover` | Assign a conversation to Ops |
| POST | `/api/ops/conversations/{conversation_id}/messages` | Record an Ops reply in the transcript |

## TMS integration

The app reads an NDR and checks pincode serviceability before applicable writes. Recovery writes use idempotency keys.

- `GET /v1/ndr?awb={awb}`
- `GET /v1/pincodes/{pincode}`
- `POST /v1/shipments/{awb}/reattempt`
- `POST /v1/shipments/{awb}/address`
- `POST /v1/shipments/{awb}/payment-mode`
- `POST /v1/shipments/{awb}/rto`
- `POST /v1/shipments/{awb}/opt-out`

Customer confirmation is required before consequential actions such as scheduling a reattempt. STOP is handled deterministically and calls the opt-out endpoint. The dashboard’s recovery-action count reflects accepted TMS writes, not confirmed successful deliveries.

## AI and safety choices

Deterministic rules handle safety-sensitive actions, confirmations, and TMS writes. An optional Cloudflare LLM classifier can interpret ambiguous replies. It is disabled in the hosted demo (`LLM_ENABLED=false`) because PII masking is not implemented. The hosted configuration does not send customer text to the model.

The app does not offer discounts or promise refunds. Reattempt dates follow the TMS constraints: today through three days ahead, excluding Sunday.

## Follow-ups and Ops

A background check runs every 15 seconds. By default, it records one reminder after 30 minutes and hands the conversation to Ops after 90 minutes. Ops replies are stored in the demo transcript; they are not delivered to a customer.

## Validation

- Local dataset evaluation: 300 sample conversations passed, with zero runtime errors.
- Hosted sandbox smoke test: a confirmed reattempt was accepted by TMS.
- Hosted Ops smoke test: takeover, reply recording, and routing a later simulated customer message to Ops worked.
- The sample evaluator uses a fake TMS; transient TMS failures and rate-limit behavior have not been fully exercised against live sandbox failures.

## Trade-offs and next steps

The demo prioritizes predictable, confirmed TMS writes and a usable Ops handoff over a connected messaging channel. A real rollout would add a customer messaging provider, PII redaction before any model use, one-active-conversation-per-AWB enforcement, delivery outcome tracking, and week-one metrics for contact within 30 minutes, reattempt success, RTO rate, median resolution time, and cost per rescue.
