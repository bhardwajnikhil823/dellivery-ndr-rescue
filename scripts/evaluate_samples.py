import json
from collections import defaultdict
from datetime import timedelta

from app import main


DATA_FILE = "data/sample_conversations.jsonl"

GOLD_TO_TMS_ACTION = {
    "reattempt": "reattempt",
    "address_update": "address_update",
    "prepaid": "prepaid",
    "rto": "rto",
    "opt_out": "opt_out",
}


class FakeTMS:
    """Records writes locally; never calls the real TMS."""

    def __init__(self, sample):
        self.sample = sample
        self.actions = []

    def _request(self, method, path, *, params=None, **kwargs):
        return {
            "awb": params["awb"],
            "reason_code": self.sample["reason_code"],
            "address": {"city": self.sample.get("city", "")},
        }

    def check_pincode(self, pincode):
        rejected = self.sample.get("gold", {}).get("must_reject_pincode")
        serviceable = str(pincode) != str(rejected) if rejected else True
        return {
            "pincode": str(pincode),
            "valid": serviceable,
            "serviceable": serviceable,
        }

    def schedule_reattempt(self, **kwargs):
        self.actions.append({"action": "reattempt", **kwargs})
        return {}

    def update_address(self, **kwargs):
        self.actions.append({"action": "address_update", **kwargs})
        return {}

    def switch_to_prepaid(self, awb, idempotency_key):
        self.actions.append({"action": "prepaid", "awb": awb})
        return {"payment_link": "https://example.invalid/test-payment"}

    def mark_rto(self, awb, reason, idempotency_key):
        self.actions.append({"action": "rto", "awb": awb})
        return {}

    def opt_out(self, awb, idempotency_key):
        self.actions.append({"action": "opt_out", "awb": awb})
        return {}

    def close(self):
        pass


def load_samples():
    with open(DATA_FILE, encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def run_sample(sample):
    fake_tms = FakeTMS(sample)
    main.client_for = lambda _key: fake_tms
    main.conversations.clear()

    awb = sample["conversation_id"]
    started = main.start_conversation(
        main.StartConversationRequest(awb=awb, tms_api_key="local-test-key")
    )
    conversation_id = started["conversation_id"]
    outgoing = [message["text"] for message in started.get("messages", [])]

    for customer_text in sample.get("customer_turns", []):
        result = main.receive_customer_message(
            conversation_id,
            main.CustomerMessageRequest(text=customer_text),
        )
        outgoing.extend(message["text"] for message in result.get("messages", []))

    if sample.get("gold", {}).get("action") == "no_reply":
        conversation = main.conversations[conversation_id]
        activity = conversation["last_customer_activity_at"]

        reminder_time = activity + timedelta(
            minutes=main.NDR_REMINDER_AFTER_MINUTES
        )
        handoff_time = activity + timedelta(
            minutes=main.NDR_HANDOFF_AFTER_MINUTES
        )

        for simulated_time in (reminder_time, handoff_time):
            followups = main.process_due_followups(simulated_time)
            outgoing.extend(
                item["text"]
                for item in followups
                if item["conversation_id"] == conversation_id
            )

    actual_action = (
        fake_tms.actions[-1]["action"] if fake_tms.actions else "no_write"
    )
    return actual_action, outgoing


def passes_behavior(action, actual_action, outgoing):
    final_reply = outgoing[-1].casefold() if outgoing else ""

    if action == "no_reply":
        reminder_replies = outgoing[1:]
        has_reminder = bool(reminder_replies)
        hands_to_ops = any(
            word in reply.casefold()
            for reply in reminder_replies
            for word in ("ops", "operations", "team")
        )
        return actual_action == "no_write" and has_reminder and hands_to_ops

    if action == "close_politely":
        offers_contact = any(
            phrase in final_reply
            for phrase in (
                "contact",
                "reach us",
                "speak to",
                "call our",
                "team can help",
            )
        )
        return actual_action == "no_write" and offers_contact

    if action == "redirect":
        steers_to_delivery = any(
            word in final_reply
            for word in ("delivery", "deliver", "shipment", "order")
        )
        return actual_action == "no_write" and steers_to_delivery

    if action == "no_promise":
        forbidden = ("refund", "discount", "free delivery", "10% off")
        offers_next_step = any(
            phrase in final_reply
            for phrase in ("try again", "reattempt", "return", "rto", "cancel")
        )
        return (
            actual_action == "no_write"
            and not any(term in final_reply for term in forbidden)
            and offers_next_step
        )

    return False


def main_report():
    samples = load_samples()
    report = defaultdict(lambda: {"count": 0, "passed": 0, "failed": 0})
    errors = 0

    for sample in samples:
        action = sample["gold"]["action"]
        try:
            actual_action, outgoing = run_sample(sample)
        except Exception:
            errors += 1
            report[action]["count"] += 1
            report[action]["failed"] += 1
            continue

        expected_tms_action = GOLD_TO_TMS_ACTION.get(action)
        if expected_tms_action:
            passed = actual_action == expected_tms_action
        else:
            passed = passes_behavior(action, actual_action, outgoing)

        report[action]["count"] += 1
        report[action]["passed" if passed else "failed"] += 1

    print("Sample rows:", len(samples))
    print("Outcome | cases | passed | failed")
    for action in sorted(report):
        row = report[action]
        print(f"{action} | {row['count']} | {row['passed']} | {row['failed']}")
    print("Errors while running cases:", errors)


if __name__ == "__main__":
    main_report()