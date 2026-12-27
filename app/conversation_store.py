import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path


DATETIME_FIELDS = {
    "started_at",
    "last_customer_activity_at",
    "reminder_sent_at",
    "ops_handoff_at",
    "ops_assigned_at",
}


def _database_url():
    return os.getenv("DATABASE_URL", "").strip()


def _sqlite_path():
    return Path(
        os.getenv("NDR_CONVERSATION_DB", "data/conversations.sqlite3")
    )


def _ensure_schema(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            conversation_id TEXT PRIMARY KEY,
            payload TEXT NOT NULL
        )
        """
    )


def _serialize(conversation):
    safe_data = {
        key: value
        for key, value in conversation.items()
        if key != "tms_api_key"
    }
    return json.dumps(
        safe_data,
        default=lambda value: value.isoformat()
        if isinstance(value, datetime)
        else str(value),
    )


def _deserialize(payload):
    conversation = json.loads(payload)

    for field in DATETIME_FIELDS:
        value = conversation.get(field)
        if value:
            conversation[field] = datetime.fromisoformat(value)

    # Credentials are loaded from the app environment, never from the database.
    conversation["tms_api_key"] = os.getenv("TMS_API_KEY", "")
    return conversation


def save_conversation(conversation_id, conversation):
    payload = _serialize(conversation)
    database_url = _database_url()

    if database_url:
        import psycopg

        with psycopg.connect(database_url) as connection:
            _ensure_schema(connection)
            connection.execute(
                """
                INSERT INTO conversations (conversation_id, payload)
                VALUES (%s, %s)
                ON CONFLICT (conversation_id)
                DO UPDATE SET payload = EXCLUDED.payload
                """,
                (conversation_id, payload),
            )
        return

    path = _sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        _ensure_schema(connection)
        connection.execute(
            """
            INSERT INTO conversations (conversation_id, payload)
            VALUES (?, ?)
            ON CONFLICT(conversation_id)
            DO UPDATE SET payload = excluded.payload
            """,
            (conversation_id, payload),
        )
        connection.commit()
    finally:
        connection.close()


def load_conversations():
    database_url = _database_url()

    if database_url:
        import psycopg

        with psycopg.connect(database_url) as connection:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT conversation_id, payload FROM conversations"
            ).fetchall()
    else:
        path = _sqlite_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=10)
        try:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT conversation_id, payload FROM conversations"
            ).fetchall()
            connection.commit()
        finally:
            connection.close()

    return {
        conversation_id: _deserialize(payload)
        for conversation_id, payload in rows
    }
