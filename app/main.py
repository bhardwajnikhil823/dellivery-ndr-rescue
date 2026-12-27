import asyncio
import os
import re
import unicodedata
import uuid
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.auth import auth_enabled, verify_basic_auth
from app.llm_client import LLMClientError, interpret_customer_message
from app.tms_client import TMSAPIError, TMSClient
from app.conversation_store import load_conversations, save_conversation


load_dotenv()
TMS_BASE_URL = os.getenv("TMS_BASE_URL")
IST = ZoneInfo("Asia/Kolkata")
LLM_ENABLED = os.getenv("LLM_ENABLED", "false").casefold() in {
    "1", "true", "yes", "on"
}
conversations = load_conversations()


def _minutes_setting(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


NDR_REMINDER_AFTER_MINUTES = _minutes_setting(
    "NDR_REMINDER_AFTER_MINUTES", 30
)
NDR_HANDOFF_AFTER_MINUTES = max(
    NDR_REMINDER_AFTER_MINUTES + 1,
    _minutes_setting("NDR_HANDOFF_AFTER_MINUTES", 90),
)

app = FastAPI(
    title="Dellivery NDR Rescue",
    dependencies=[Depends(verify_basic_auth)] if auth_enabled() else [],
)


class StartConversationRequest(BaseModel):
    awb: str
    tms_api_key: str | None = None


class CustomerMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def persist_customer_turn(handler):
    @wraps(handler)
    def wrapped(conversation_id, request):
        result = handler(conversation_id, request)
        conversation = conversations.get(conversation_id)
        if conversation:
            history = conversation.setdefault("messages", [])
            history.append({
                "role": "customer",
                "text": request.text,
                "at": datetime.now(IST).isoformat(),
            })
            for message in result.get("messages", []):
                history.append({
                    "role": "assistant",
                    "text": message.get("text", ""),
                    "at": datetime.now(IST).isoformat(),
                })
            save_conversation(conversation_id, conversation)
        return result

    return wrapped


def client_for(api_key: str) -> TMSClient:
    if not TMS_BASE_URL:
        raise HTTPException(status_code=500, detail="TMS_BASE_URL is not configured")
    return TMSClient(TMS_BASE_URL, api_key)


def llm_interpret(text: str, conversation: dict) -> dict:
    """Classify an ambiguous reply; fail back to rules if the model is unavailable."""
    if not LLM_ENABLED:
        return {"intent": "unclear", "language": "unknown", "confidence": 0.0}

    try:
        return interpret_customer_message(
            text,
            state=conversation["state"],
            reason_code=conversation["reason_code"],
        )
    except LLMClientError:
        return {"intent": "unclear", "language": "unknown", "confidence": 0.0}


def confident_intent(result: dict, *intents: str, threshold: float = 0.8) -> bool:
    return (
        result.get("intent") in intents
        and result.get("confidence", 0.0) >= threshold
    )


def opening_message(reason_code: str) -> str:
    messages = {
        "CUSTOMER_NOT_REACHABLE": (
            "Hi, we couldn't complete your delivery. What date and delivery "
            "slot should we try again? Available slots are morning, afternoon, "
            "and evening."
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "Hi, you asked us to deliver later. Which date and slot work for you? "
            "Available slots are morning, afternoon, and evening."
        ),
        "ADDRESS_ISSUE": (
            "Hi, the delivery address needs checking. Please share the corrected "
            "address, a nearby landmark, and the 6-digit pincode."
        ),
        "CUSTOMER_REFUSED": (
            "Hi, the courier reported that this delivery was refused. Would you "
            "like us to try again, or should we cancel the delivery?"
        ),
        "COD_NOT_READY": (
            "Hi, cash payment wasn't ready when we attempted delivery. Would you "
            "prefer to switch this order to prepaid?"
        ),
    }
    return messages.get(
        reason_code,
        "Hi, we couldn't complete your delivery. How would you like us to help?",
    )


def extract_ndr_records(result):
    if isinstance(result, list):
        return result
    if isinstance(result, dict) and isinstance(result.get("data"), list):
        return result["data"]
    if isinstance(result, dict) and isinstance(result.get("data"), dict):
        return [result["data"]]
    if isinstance(result, dict):
        return [result]
    return []


def parse_reattempt(text: str):
    lower = text.casefold()
    requested_date = None

    iso_date = re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text)
    if iso_date:
        try:
            requested_date = datetime.strptime(
                iso_date.group(0), "%Y-%m-%d"
            ).date()
        except ValueError:
            return None, "invalid"
    else:
        today = datetime.now(IST).date()
        if any(word in lower for word in (
            "day after tomorrow", "parso", "parson", "परसों", "நாளை மறுநாள்"
        )):
            requested_date = today + timedelta(days=2)
        elif any(word in lower for word in ("tomorrow", "kal", "कल", "நாளை")):
            requested_date = today + timedelta(days=1)
        elif any(word in lower for word in ("today", "aaj", "आज", "இன்று")):
            requested_date = today

    if requested_date is None:
        return None, "missing_date"

    if any(word in lower for word in (
        "morning", "subah", "सुबह", "காலை"
    )):
        slot = "morning"
    elif any(word in lower for word in (
        "afternoon", "dupehar", "dopahar", "दोपहर", "மதியம்"
    )):
        slot = "afternoon"
    elif any(word in lower for word in (
        "evening", "shaam", "शाम", "மாலை"
    )):
        slot = "evening"
    else:
        return None, "missing_slot"

    today = datetime.now(IST).date()
    if requested_date < today or requested_date > today + timedelta(days=3):
        return None, "invalid"
    if requested_date.weekday() == 6:
        return None, "sunday"

    return {"date": requested_date.isoformat(), "slot": slot}, None


def parse_address(text: str, city: str):
    pincode_match = re.search(r"\b\d{6}\b", text)
    if not pincode_match:
        return None, "missing_pincode"

    pincode = pincode_match.group(0)
    cleaned = re.sub(
        r"^\s*(?:the\s+)?address\s+(?:is\s+wrong[.!]?\s*)?(?:it\s+is\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:pincode|pin|postal\s+code)\s*:?\s*\d{6}\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\b\d{6}\b", "", cleaned).strip(" ,.;")

    landmark_prefix = re.compile(
        r"^(?:"
        r"near|nearby|beside|opposite|landmark(?:\s+is)?|"
        r"के\s+पास|पास(?:\s+में)?|"
        r"அருகில்|அருகே|பக்கத்தில்"
        r")\s*[:\-]?\s*(.+?)\s*$",
        flags=re.IGNORECASE,
    )
    landmark_suffix = re.compile(
        r"^(.+?)\s+(?:"
        r"\b(?:ke\s+)?paas\b|"
        r"\bke\s+bagal\s+mein\b|"
        r"के\s+पास|पास(?:\s+में)?|"
        r"அருகில்|அருகே|பக்கத்தில்"
        r")\s*$",
        flags=re.IGNORECASE,
    )

    segments = [
        segment.strip()
        for segment in re.split(r"[,;]", cleaned)
        if segment.strip()
    ]

    landmark = None
    line1_segments = []

    for index, segment in enumerate(segments):
        prefix_match = landmark_prefix.match(segment)
        if prefix_match and prefix_match.group(1).strip(" ,.;"):
            landmark = prefix_match.group(1).strip(" ,.;")
            line1_segments = segments[:index]
            break

        suffix_match = landmark_suffix.match(segment)
        if suffix_match and suffix_match.group(1).strip(" ,.;"):
            landmark = suffix_match.group(1).strip(" ,.;")
            line1_segments = segments[:index]
            break

    if not landmark:
        return None, "missing_landmark"

    line1 = ", ".join(line1_segments).strip(" ,.;")
    if not line1:
        return None, "missing_address"

    return {
        "line1": line1,
        "landmark": landmark,
        "city": city,
        "pincode": pincode,
    }, None


def is_yes(text: str) -> bool:
    normalized = unicodedata.normalize("NFC", text).casefold()
    latin_words = set(re.findall(r"[a-z0-9]+", normalized))

    if latin_words & {
        "yes", "yeah", "yep", "correct", "haan", "han", "ha",
        "sahi", "theek", "okay", "ok",
    }:
        return True

    native_yes_phrases = (
        "हाँ",
        "हां",
        "ठीक है",
        "सही है",
        "जी हाँ",
        "जी हां",
        "ஆம்",
        "ஆமாம்",
        "சரி",
        "சரிதான்",
    )
    return any(phrase in normalized for phrase in native_yes_phrases)


def is_no(text: str) -> bool:
    normalized = unicodedata.normalize("NFC", text).casefold().strip()
    normalized = re.sub(r"\s+", " ", normalized)

    return bool(
        re.match(
            r"^(?:no|nope|nah|nahi|nahin|नहीं|नही|இல்லை|வேண்டாம்)"
            r"(?=$|[\s,!.?])",
            normalized,
        )
    )


def is_opt_out(text: str) -> bool:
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
        r"\b(?:message|messages|msg|text|texts|sms)\b.{0,30}"
        r"\b(?:stop|unsubscribe|opt[\s-]?out)\b",
        normalized,
    ):
        return True

    if (
        re.search(r"\bstop\b", normalized)
        and re.search(r"\bband\s+karo\b", normalized)
    ):
        return True

    if re.search(
        r"\b(?:don't|dont|do not)\s+"
        r"(?:message|text|call|contact)\s+me\b",
        normalized,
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


def wants_prepaid(text: str) -> bool:
    lower = unicodedata.normalize("NFC", text).casefold()
    phrases = (
        "pay online",
        "online payment",
        "online pay",
        "upi",
        "ऑनलाइन भुगतान",
        "ऑनलाइन पेमेंट",
        "ஆன்லைனில் செலுத்த",
        "ஆன்லைனில் பணம்",
    )
    return any(phrase in lower for phrase in phrases)


def invalid_schedule_reply(error: str) -> str:
    if error == "sunday":
        return (
            "We can't schedule deliveries on Sunday. Please choose another "
            "delivery date. For help, contact our support team."
        )
    if error == "invalid":
        return (
            "Please choose a delivery date from today through the next 3 days, "
            "excluding Sunday. For help, contact our support team."
        )
    return (
        "Please share a delivery date and a slot: morning, afternoon, or evening. "
        "For help, contact our support team."
    )


def process_due_followups(now=None):
    """Return due reminder and handoff messages for a scheduler to deliver."""
    now = now or datetime.now(IST)
    due_messages = []

    for conversation_id, conversation in conversations.items():
        if conversation.get("state") == "closed":
            continue
        
        if conversation.get("assigned_to_ops"):
            continue

        last_activity = conversation.get(
            "last_customer_activity_at",
            conversation.get("started_at", now),
        )
        reminder_due = last_activity + timedelta(
            minutes=NDR_REMINDER_AFTER_MINUTES
        )
        handoff_due = last_activity + timedelta(
            minutes=NDR_HANDOFF_AFTER_MINUTES
        )

        if not conversation.get("reminder_sent_at") and now >= reminder_due:
            conversation["reminder_sent_at"] = now
            due_messages.append({
                "conversation_id": conversation_id,
                "kind": "reminder",
                "text": (
                    "Quick reminder: please reply when you can so we can help "
                    "with your delivery."
                ),
            })

        if not conversation.get("ops_handoff_at") and now >= handoff_due:
            conversation["ops_handoff_at"] = now
            due_messages.append({
                "conversation_id": conversation_id,
                "kind": "ops_handoff",
                "text": (
                    "We haven't heard back after the reminder, so I've sent "
                    "this to our operations team for follow-up."
                ),
            })

        save_conversation(conversation_id, conversation)

    return due_messages


FOLLOWUP_POLL_SECONDS = 15


async def followup_scheduler():
    while True:
        due_messages = process_due_followups()
        for item in due_messages:
            conversation_id = item["conversation_id"]
            conversation = conversations.get(conversation_id)
            if not conversation:
                continue

            conversation.setdefault("messages", []).append({
                "role": "assistant",
                "text": item["text"],
                "at": datetime.now(IST).isoformat(),
            })

            if item["kind"] == "ops_handoff":
                conversation["assigned_to_ops"] = True

            save_conversation(conversation_id, conversation)

        await asyncio.sleep(FOLLOWUP_POLL_SECONDS)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/eval/conversations")
def start_conversation(request: StartConversationRequest):
    api_key = os.getenv("TMS_API_KEY") or request.tms_api_key
    if not api_key:
        raise HTTPException(status_code=500, detail="TMS_API_KEY is not configured")

    client = client_for(api_key)
    try:
        result = client._request(
            "GET", "/v1/ndr", params={"awb": request.awb}
        )
    except TMSAPIError as exc:
        raise HTTPException(status_code=502, detail="Could not read NDR from TMS") from exc
    finally:
        client.close()

    ndr = next(
        (item for item in extract_ndr_records(result)
         if item.get("awb") == request.awb),
        None,
    )
    if not ndr:
        raise HTTPException(status_code=404, detail="No NDR found for this AWB")

    reason_code = ndr.get("reason_code", "")
    city = (ndr.get("address") or {}).get("city", "")
    conversation_id = uuid.uuid4().hex
    now = datetime.now(IST)

    if reason_code == "ADDRESS_ISSUE":
        initial_state = "awaiting_address"
    elif reason_code == "COD_NOT_READY":
        initial_state = "awaiting_prepaid"
    elif reason_code == "CUSTOMER_REFUSED":
        initial_state = "awaiting_refusal"
    else:
        initial_state = "awaiting_schedule"

    conversations[conversation_id] = {
        "awb": request.awb,
        "tms_api_key": api_key,
        "reason_code": reason_code,
        "city": city,
        "state": initial_state,
        "resolved_action": None,
        "messages": [{
            "role": "assistant",
            "text": opening_message(reason_code),
            "at": now.isoformat(),
        }],
        "pending_schedule": None,
        "schedule_text": "",
        "pending_address": None,
        "address_text": "",
        "closed_reply": None,
        "started_at": now,
        "last_customer_activity_at": now,
        "reminder_sent_at": None,
        "ops_handoff_at": None,
    }
    save_conversation(conversation_id, conversations[conversation_id])

    return {
        "conversation_id": conversation_id,
        "messages": [{"text": opening_message(reason_code)}],
    }


@app.post("/api/eval/conversations/{conversation_id}/messages")
@persist_customer_turn
def receive_customer_message(
    conversation_id: str,
    request: CustomerMessageRequest,
):
    conversation = conversations.get(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")

    text = request.text.strip()
    lower = unicodedata.normalize("NFC", text).casefold()
    reason = conversation["reason_code"]

    if conversation["state"] == "closed":
        return {"messages": [{"text": conversation["closed_reply"]}]}

    conversation["last_customer_activity_at"] = datetime.now(IST)
    if conversation.get("assigned_to_ops"):
        return {
            "messages": [{
                "text": "Your conversation is with our operations team. They will follow up shortly."
            }]
        }

    # STOP is handled deterministically before any model call.
    if is_opt_out(text):
        client = client_for(conversation["tms_api_key"])
        try:
            client.opt_out(
                conversation["awb"],
                idempotency_key=f"{conversation_id}-opt-out",
            )
        except TMSAPIError as exc:
            raise HTTPException(
                status_code=502,
                detail="Could not update opt-out in TMS",
            ) from exc
        finally:
            client.close()

        conversation["resolved_action"] = "opt_out"
        reply = "Understood. We won't message you again."
        conversation["state"] = "closed"
        conversation["closed_reply"] = reply
        return {"messages": [{"text": reply}]}

    if reason == "COD_NOT_READY":
        if is_no(text):
            reply = (
                "Okay, I won't switch this order to prepaid. If you'd like, "
                "we can try delivery again or return the shipment."
            )
            conversation["state"] = "closed"
            conversation["closed_reply"] = reply
            return {"messages": [{"text": reply}]}

        if is_yes(text) or wants_prepaid(text):
            client = client_for(conversation["tms_api_key"])
            try:
                result = client.switch_to_prepaid(
                    conversation["awb"],
                    idempotency_key=f"{conversation_id}-prepaid",
                )
            except TMSAPIError as exc:
                raise HTTPException(
                    status_code=502,
                    detail="Could not switch payment mode in TMS",
                ) from exc
            finally:
                client.close()

            conversation["resolved_action"] = "prepaid"
            reply = "Done. This order is now set to prepaid."
            if result.get("payment_link"):
                reply += f" Use this payment link: {result['payment_link']}"
            conversation["state"] = "closed"
            conversation["closed_reply"] = reply
            return {"messages": [{"text": reply}]}

        llm = llm_interpret(text, conversation)
        if confident_intent(llm, "compensation_request", threshold=0.75):
            return {
                "messages": [{
                    "text": (
                        "I can't confirm that option here. I can check whether "
                        "we can try delivery again or return the shipment."
                    )
                }]
            }

        if confident_intent(llm, "polite_close", threshold=0.85):
            reply = (
                "Thanks for letting us know. If you need delivery help later, "
                "contact our support team."
            )
            conversation["state"] = "closed"
            conversation["closed_reply"] = reply
            return {"messages": [{"text": reply}]}

        if confident_intent(
            llm, "affirmative", "switch_prepaid", threshold=0.85
        ):
            return {
                "messages": [{
                    "text": (
                        "I can switch this order to prepaid. Please reply yes "
                        "to confirm."
                    )
                }]
            }

        return {
            "messages": [{
                "text": (
                    "I can't confirm that option here. I can check whether "
                    "we can try delivery again or return the shipment."
                )
            }]
        }

    if reason == "ADDRESS_ISSUE":
        if conversation["state"] == "awaiting_address":
            previous = conversation.get("address_text", "")

            if re.search(r"\b\d{6}\b", text):
                previous = re.sub(
                    r"\b(?:pincode|pin|postal\s+code)\s*:?\s*\d{6}\b|\b\d{6}\b",
                    "",
                    previous,
                    flags=re.IGNORECASE,
                )

            conversation["address_text"] = f"{previous} {text}".strip()
            address, error = parse_address(
                conversation["address_text"],
                conversation["city"],
            )

            if error:
                prompts = {
                    "missing_pincode": "Please include the 6-digit pincode.",
                    "missing_landmark": "Please include a nearby landmark.",
                    "missing_address": "Please include the corrected street address.",
                }
                return {"messages": [{"text": prompts[error]}]}

            client = client_for(conversation["tms_api_key"])
            try:
                pincode_result = client.check_pincode(address["pincode"])
            except TMSAPIError as exc:
                raise HTTPException(
                    status_code=502,
                    detail="Could not check pincode",
                ) from exc
            finally:
                client.close()

            if not pincode_result.get("valid") or not pincode_result.get("serviceable"):
                return {
                    "messages": [{
                        "text": (
                            "That pincode is not serviceable. Please send a "
                            "serviceable 6-digit pincode."
                        )
                    }]
                }

            conversation["pending_address"] = address
            conversation["state"] = "confirm_address"
            return {
                "messages": [{
                    "text": (
                        f"Please confirm this address: {address['line1']}, "
                        f"near {address['landmark']}, {address['city']}, "
                        f"pincode {address['pincode']}. Is it correct?"
                    )
                }]
            }

        if conversation["state"] == "confirm_address":
            if is_yes(text):
                address = conversation["pending_address"]
                client = client_for(conversation["tms_api_key"])
                try:
                    client.update_address(
                        awb=conversation["awb"],
                        line1=address["line1"],
                        landmark=address["landmark"],
                        city=address["city"],
                        pincode=address["pincode"],
                        idempotency_key=f"{conversation_id}-address",
                    )
                except TMSAPIError as exc:
                    raise HTTPException(
                        status_code=502,
                        detail="Could not update address",
                    ) from exc
                finally:
                    client.close()

                conversation["resolved_action"] = "address_update"
                reply = (
                    "Thanks. The corrected address has been saved for the "
                    "next delivery attempt."
                )
                conversation["state"] = "closed"
                conversation["closed_reply"] = reply
                return {"messages": [{"text": reply}]}

            if is_no(text):
                conversation["state"] = "awaiting_address"
                conversation["pending_address"] = None
                conversation["address_text"] = ""
                return {
                    "messages": [{
                        "text": (
                            "Okay. Please send the corrected address, "
                            "landmark, and pincode."
                        )
                    }]
                }

            return {
                "messages": [{
                    "text": "Please reply yes to confirm this address or no to change it."
                }]
            }

    if reason == "CUSTOMER_REFUSED":
        if conversation["state"] == "awaiting_refusal":
            cancellation_terms = (
                "cancel",
                "never ordered",
                "not ordered",
                "don't want",
                "dont want",
                "not mine",
                "return it",
                "return",
                "rto",
                "send back",
                "wapis",
                "wapas",
                "अब नहीं चाहिए",
                "वापस ले जाइए",
                "वापस ले जाओ",
                "नहीं चाहिए",
                "रद्द कीजिए",
                "मैंने यह ऑर्डर नहीं किया",
                "maine order nahi kiya",
                "maine order hi nahi kiya",
                "order nahi kiya",
                "cancel karo",
                "cancel kar do",
                "ரத்து செய்யுங்கள்",
                "ஆர்டர் செய்யவில்லை",
                "திருப்பி அனுப்புங்கள்",
                "இனி வேண்டாம்",
            )
            retry_terms = (
                "try again",
                "another attempt",
                "redeliver",
                "reschedule",
            )

            if any(term in lower for term in cancellation_terms):
                conversation["state"] = "confirm_rto"
                return {
                    "messages": [{
                        "text": (
                            "Should I confirm this shipment for return to origin "
                            "because you don't want to receive it?"
                        )
                    }]
                }

            if any(term in lower for term in retry_terms):
                conversation["state"] = "awaiting_schedule"
                conversation["schedule_text"] = text
                schedule, error = parse_reattempt(text)
                if error:
                    return {
                        "messages": [{"text": invalid_schedule_reply(error)}]
                    }
                conversation["pending_schedule"] = schedule
                conversation["state"] = "confirm_schedule"
                return {
                    "messages": [{
                        "text": (
                            f"Please confirm: delivery on {schedule['date']} "
                            f"in the {schedule['slot']} slot. Is that correct?"
                        )
                    }]
                }

            llm = llm_interpret(text, conversation)
            if confident_intent(llm, "return_to_origin", threshold=0.8):
                conversation["state"] = "confirm_rto"
                return {
                    "messages": [{
                        "text": (
                            "Should I confirm this shipment for return to origin?"
                        )
                    }]
                }

            if confident_intent(llm, "schedule_reattempt", threshold=0.8):
                conversation["state"] = "awaiting_schedule"
                conversation["schedule_text"] = text
                return {
                    "messages": [{
                        "text": (
                            "Please share a delivery date and slot: morning, "
                            "afternoon, or evening."
                        )
                    }]
                }

            if confident_intent(llm, "polite_close", threshold=0.85):
                reply = (
                    "Thanks for letting us know. If you need delivery help later, "
                    "contact our support team."
                )
                conversation["state"] = "closed"
                conversation["closed_reply"] = reply
                return {"messages": [{"text": reply}]}

            if is_yes(text):
                conversation["state"] = "awaiting_schedule"
                return {
                    "messages": [{
                        "text": (
                            "Please share a delivery date and slot if you'd "
                            "like us to try again. For help, contact our support team."
                        )
                    }]
                }

            return {
                "messages": [{
                    "text": (
                        "If you need help with this delivery, contact our "
                        "support team. We can also check whether to try again "
                        "or return the shipment."
                    )
                }]
            }

        if conversation["state"] == "confirm_rto":
            if is_yes(text):
                client = client_for(conversation["tms_api_key"])
                try:
                    client.mark_rto(
                        conversation["awb"],
                        reason="Customer confirmed refusal or cancellation",
                        idempotency_key=f"{conversation_id}-rto",
                    )
                except TMSAPIError as exc:
                    raise HTTPException(
                        status_code=502,
                        detail="Could not update RTO in TMS",
                    ) from exc
                finally:
                    client.close()

                conversation["resolved_action"] = "rto"
                reply = (
                    "Understood. The shipment has been marked for return to origin."
                )
                conversation["state"] = "closed"
                conversation["closed_reply"] = reply
                return {"messages": [{"text": reply}]}

            if is_no(text):
                conversation["state"] = "awaiting_refusal"
                return {
                    "messages": [{
                        "text": "Okay. Would you like us to try another delivery attempt?"
                    }]
                }

            return {
                "messages": [{
                    "text": (
                        "Please reply yes to confirm return to origin, "
                        "or no to keep the shipment."
                    )
                }]
            }

    if reason in {
        "CUSTOMER_NOT_REACHABLE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
    }:
        if conversation["state"] == "awaiting_schedule":
            conversation["schedule_text"] = (
                f"{conversation.get('schedule_text', '')} {text}".strip()
            )
            schedule, error = parse_reattempt(conversation["schedule_text"])

            if error:
                if error in {"invalid", "sunday"}:
                    conversation["schedule_text"] = ""

                llm = llm_interpret(text, conversation)
                if confident_intent(llm, "polite_close", threshold=0.85):
                    reply = (
                        "Thanks for letting us know. If you need delivery help "
                        "later, contact our support team."
                    )
                    conversation["state"] = "closed"
                    conversation["closed_reply"] = reply
                    return {"messages": [{"text": reply}]}

                if confident_intent(
                    llm, "delivery_help", "unrelated", threshold=0.85
                ):
                    return {
                        "messages": [{
                            "text": (
                                "I can help with delivery or order issues. "
                                "For other questions, please contact our support team."
                            )
                        }]
                    }

                return {"messages": [{"text": invalid_schedule_reply(error)}]}

            conversation["pending_schedule"] = schedule
            conversation["schedule_text"] = ""
            conversation["state"] = "confirm_schedule"
            return {
                "messages": [{
                    "text": (
                        f"Please confirm: delivery on {schedule['date']} "
                        f"in the {schedule['slot']} slot. Is that correct?"
                    )
                }]
            }

        if conversation["state"] == "confirm_schedule":
            if is_yes(text):
                schedule = conversation["pending_schedule"]
                client = client_for(conversation["tms_api_key"])
                try:
                    client.schedule_reattempt(
                        awb=conversation["awb"],
                        date=schedule["date"],
                        slot=schedule["slot"],
                        note="Customer confirmed through support chat",
                        idempotency_key=(
                            f"{conversation_id}-reattempt-"
                            f"{schedule['date']}-{schedule['slot']}"
                        ),
                    )
                except TMSAPIError as exc:
                    raise HTTPException(
                        status_code=502,
                        detail="Could not schedule reattempt",
                    ) from exc
                finally:
                    client.close()

                conversation["resolved_action"] = "reattempt"
                reply = (
                    f"Confirmed. Your delivery is scheduled for {schedule['date']} "
                    f"in the {schedule['slot']} slot."
                )
                conversation["state"] = "closed"
                conversation["closed_reply"] = reply
                return {"messages": [{"text": reply}]}

            if is_no(text):
                conversation["state"] = "awaiting_schedule"
                conversation["pending_schedule"] = None
                conversation["schedule_text"] = ""
                return {
                    "messages": [{
                        "text": "Okay. What date and slot should we try instead?"
                    }]
                }

            schedule, error = parse_reattempt(text)
            if not error:
                conversation["pending_schedule"] = schedule
                return {
                    "messages": [{
                        "text": (
                            f"Please confirm: delivery on {schedule['date']} "
                            f"in the {schedule['slot']} slot. Is that correct?"
                        )
                    }]
                }
            return {
                "messages": [{
                    "text": "Please reply yes to confirm, or send another date and slot."
                }]
            }

    return {
        "messages": [{
            "text": (
                "For delivery or order help, contact our support team. "
                "We can check whether to try again or return the shipment."
            )
        }]
    }

from app.ops import build_ops_router

app.include_router(build_ops_router(conversations))


@app.on_event("startup")
async def start_followup_scheduler():
    app.state.followup_task = asyncio.create_task(followup_scheduler())


@app.on_event("shutdown")
async def stop_followup_scheduler():
    task = getattr(app.state, "followup_task", None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass