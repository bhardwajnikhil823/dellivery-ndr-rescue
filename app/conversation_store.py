import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path


DB_PATH = Path(
    os.getenv("NDR_CONVERSATION_DB", "data/conversations.sqlite3")
)

DATETIME_FIELDS = {
    "started_at",
    "last_customer_activity_at",
    "reminder_sent_at",
    "ops_handoff_at",
    "ops_assigned_at",
}


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            conversation_id TEXT PRIMARY KEY,
            payload TEXT NOT NULL
        )
        """
    )
    return connection


def save_conversation(conversation_id, conversation):
    # Never persist the TMS credential in SQLite.
    safe_data = {
        key: value
        for key, value in conversation.items()
        if key != "tms_api_key"
    }
    payload = json.dumps(
        safe_data,
        default=lambda value: value.isoformat()
        if isinstance(value, datetime)
        else str(value),
    )

    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO conversations (conversation_id, payload)
            VALUES (?, ?)
            ON CONFLICT(conversation_id)
            DO UPDATE SET payload = excluded.payload
            """,
            (conversation_id, payload),
        )


def load_conversations():
    with _connect() as connection:
        records = connection.execute(
            "SELECT conversation_id, payload FROM conversations"
        ).fetchall()

    result = {}
    for conversation_id, payload in records:
        conversation = json.loads(payload)

        for field in DATETIME_FIELDS:
            value = conversation.get(field)
            if value:
                conversation[field] = datetime.fromisoformat(value)

        # The credential comes from .env, never from the SQLite file.
        conversation["tms_api_key"] = os.getenv("TMS_API_KEY", "")
        result[conversation_id] = conversation

    return result
