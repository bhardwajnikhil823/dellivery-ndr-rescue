import json
import os
import re
import unicodedata

import httpx


ALLOWED_INTENTS = {
    "affirmative",
    "negative",
    "schedule_reattempt",
    "address_update",
    "switch_prepaid",
    "return_to_origin",
    "opt_out",
    "polite_close",
    "delivery_help",
    "compensation_request",
    "unrelated",
    "unclear",
}

ALLOWED_LANGUAGES = {"en", "hi", "hinglish", "ta", "unknown"}


class LLMClientError(RuntimeError):
    pass


def redact_for_llm(text: str) -> str:
    """Remove customer IDs, phone numbers, and pincodes before cloud inference."""
    redacted = re.sub(r"\b(?:DLV|NDR)[A-Z0-9-]{6,}\b", "[ID]", text, flags=re.I)
    redacted = re.sub(
        r"(?<!\w)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\w)",
        "[PHONE]",
        redacted,
    )
    redacted = re.sub(r"\b\d{6}\b", "[PIN]", redacted)
    return redacted


def _explicit_opt_out(text: str) -> bool:
    normalized = unicodedata.normalize("NFC", text).casefold().strip()

    if re.fullmatch(
        r"(?:please\s+)?(?:stop|unsubscribe|opt[\s-]?out)[.! ]*",
        normalized,
    ):
        return True

    if re.search(
        r"\b(?:stop|unsubscribe|opt[\s-]?out)\s+"
        r"(?:messaging|messages|texting|texts|calling|calls|"
        r"contacting|sending messages|sending texts)\b",
        normalized,
    ):
        return True

    if re.search(
        r"\b(?:don't|dont|do not)\s+"
        r"(?:message|text|call|contact)\s+me\b",
        normalized,
    ):
        return True

    if (
        re.search(r"\bstop\b", normalized)
        and re.search(r"\bband\s+karo\b", normalized)
    ):
        return True

    return any(phrase in normalized for phrase in (
        "message mat bhejo",
        "message mat bhejna",
        "msg mat bhejo",
        "msg mat bhejna",
        "text mat bhejo",
        "संदेश मत भेजें",
        "मैसेज मत भेजो",
        "செய்தி அனுப்ப வேண்டாம்",
    ))


def _parse_model_result(raw):
    if isinstance(raw, dict):
        return raw

    if not isinstance(raw, str):
        return None

    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end < start:
        return None

    try:
        parsed = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None

    return parsed if isinstance(parsed, dict) else None


def interpret_customer_message(
    text: str,
    *,
    state: str,
    reason_code: str,
) -> dict:
    account_id = os.environ.get("CF_ACCOUNT_ID")
    token = os.environ.get("CF_AI_TOKEN")
    model = os.environ.get(
        "LLM_MODEL",
        "@cf/meta/llama-3.1-8b-instruct-fp8-fast",
    )

    if not account_id or not token:
        raise LLMClientError("Cloudflare Workers AI credentials are not configured")

    safe_text = redact_for_llm(text)
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
        f"/ai/run/{model}"
    )

    system_prompt = """
Classify the customer's latest message for a delivery-support conversation.
Do not take actions, promise outcomes, or call any tools.

Choose exactly one intent:
affirmative, negative, schedule_reattempt, address_update, switch_prepaid,
return_to_origin, opt_out, polite_close, delivery_help,
compensation_request, unrelated, unclear.

Important distinctions:
- opt_out means a clear request to stop future messages or calls, such as
  "stop messaging me" or "unsubscribe".
- "No thanks", "not now", and "I'll contact support later" are polite_close,
  not opt_out.
- compensation_request means the customer asks for a refund, discount,
  cashback, or free delivery.
- return_to_origin means they want the shipment returned or cancelled.
- schedule_reattempt means they want another delivery attempt.

Examples:
"Please stop messaging me, ab band karo" -> opt_out
"No thanks, I'll contact support later" -> polite_close
"Mujhe discount chahiye" -> compensation_request
"RTO kar do" -> return_to_origin

Return only a JSON object with intent, language
(en, hi, hinglish, ta, or unknown), and confidence (0 to 1).
""".strip()

    user_prompt = f"""
Conversation state: {state}
NDR reason code: {reason_code}
Latest customer message: {safe_text}
""".strip()

    try:
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0,
                "max_tokens": 120,
            },
            timeout=45,
        )
        response.raise_for_status()
        raw = response.json().get("result", {}).get("response")
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMClientError("Cloudflare Workers AI request failed") from exc

    result = _parse_model_result(raw)
    if result is None:
        return {"intent": "unclear", "language": "unknown", "confidence": 0.0}

    intent = result.get("intent")
    language = result.get("language")
    try:
        confidence = float(result.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0

    if intent not in ALLOWED_INTENTS:
        intent = "unclear"

    # The model cannot create an opt-out from a polite refusal.
    if intent == "opt_out" and not _explicit_opt_out(text):
        normalized = unicodedata.normalize("NFC", text).casefold()
        if any(phrase in normalized for phrase in (
            "no thanks",
            "thank you",
            "thanks",
            "later",
            "contact support",
        )):
            intent = "polite_close"
        else:
            intent = "unclear"

    return {
        "intent": intent,
        "language": language if language in ALLOWED_LANGUAGES else "unknown",
        "confidence": max(0.0, min(1.0, confidence)),
    }