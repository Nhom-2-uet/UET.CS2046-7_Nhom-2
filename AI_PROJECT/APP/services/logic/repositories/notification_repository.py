"""Database access for durable in-app notification events."""

import json
from typing import Any

from services.logic.repositories._db import open_cursor

MAX_STORED_NOTIFICATIONS = 5


def _prune_old_events(cursor: Any, user_id: int) -> None:
    """Keep only the five newest notification rows for this account."""
    cursor.execute(
        """
        DELETE FROM notification_events
        WHERE user_id = %s
          AND event_id NOT IN (
              SELECT event_id FROM (
                  SELECT event_id
                  FROM notification_events
                  WHERE user_id = %s
                  ORDER BY created_at DESC, event_id DESC
                  LIMIT %s
              ) AS recent_events
          )
        """,
        (user_id, user_id, MAX_STORED_NOTIFICATIONS),
    )


def create_once(
    user_id: int,
    event_key: str,
    event_type: str,
    entity_id: int,
    title: str,
    body: str,
    tone: str,
    payload: dict[str, Any] | None = None,
) -> None:
    with open_cursor() as cursor:
        cursor.execute(
            """
            INSERT IGNORE INTO notification_events
                (user_id, event_key, event_type, entity_id, title, body, payload, tone)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (user_id, event_key, event_type, entity_id, title, body,
             json.dumps(payload, ensure_ascii=False) if payload is not None else None, tone),
        )
        _prune_old_events(cursor, user_id)


def upsert_category_limit(
    user_id: int,
    event_key: str,
    category_id: int,
    event_type: str,
    title: str,
    body: str,
    tone: str = "high",
) -> None:
    """Create/update the category alert, upgrading exhausted to exceeded."""
    with open_cursor() as cursor:
        cursor.execute(
            """
            SELECT event_id, event_type, action_state
            FROM notification_events
            WHERE user_id = %s AND event_key = %s
            """,
            (user_id, event_key),
        )
        existing = cursor.fetchone()
        if existing is None:
            cursor.execute(
                """
                INSERT INTO notification_events
                    (user_id, event_key, event_type, entity_id, title, body, tone)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (user_id, event_key, event_type, category_id, title, body, tone),
            )
        else:
            upgrade = (
                existing["event_type"] == "category_exhausted"
                and event_type == "category_exceeded"
            )
            cursor.execute(
                """
                UPDATE notification_events
                SET event_type = %s, title = %s, body = %s, tone = %s,
                    action_state = IF(%s, 'pending', action_state),
                    resolved_at = IF(%s, NULL, resolved_at)
                WHERE event_id = %s
                """,
                (
                    event_type,
                    title,
                    body,
                    tone,
                    upgrade,
                    upgrade,
                    existing["event_id"],
                ),
            )
        _prune_old_events(cursor, user_id)


def list_recent(user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    with open_cursor() as cursor:
        _prune_old_events(cursor, user_id)
        cursor.execute(
            """
            SELECT event_id, event_key, event_type, entity_id, title, body, payload,
                   tone, action_state, created_at
            FROM notification_events
            WHERE user_id = %s
            ORDER BY created_at DESC, event_id DESC
            LIMIT %s
            """,
            (user_id, min(max(1, limit), MAX_STORED_NOTIFICATIONS)),
        )
        rows = cursor.fetchall()
        for row in rows:
            if isinstance(row.get("payload"), str):
                try:
                    row["payload"] = json.loads(row["payload"])
                except json.JSONDecodeError:
                    row["payload"] = None
        return rows


def delete_all(user_id: int) -> int:
    """Delete every stored notification for one account."""
    with open_cursor() as cursor:
        cursor.execute(
            "DELETE FROM notification_events WHERE user_id = %s",
            (user_id,),
        )
        return int(cursor.rowcount)


def get_event(user_id: int, event_id: int) -> dict[str, Any] | None:
    with open_cursor() as cursor:
        cursor.execute(
            """
            SELECT event_id, event_type, entity_id, action_state, payload
            FROM notification_events
            WHERE user_id = %s AND event_id = %s
            """,
            (user_id, event_id),
        )
        row = cursor.fetchone()
        if row and isinstance(row.get("payload"), str):
            try:
                row["payload"] = json.loads(row["payload"])
            except json.JSONDecodeError:
                row["payload"] = None
        return row


def update_event_payload(user_id: int, event_key: str, payload: dict[str, Any]) -> None:
    with open_cursor() as cursor:
        cursor.execute(
            """UPDATE notification_events SET payload = %s
               WHERE user_id = %s AND event_key = %s AND action_state = 'pending'""",
            (json.dumps(payload, ensure_ascii=False), user_id, event_key),
        )


def event_exists(user_id: int, event_key: str) -> bool:
    with open_cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM notification_events WHERE user_id = %s AND event_key = %s",
            (user_id, event_key),
        )
        return cursor.fetchone() is not None


def get_event_by_key(user_id: int, event_key: str) -> dict[str, Any] | None:
    with open_cursor() as cursor:
        cursor.execute(
            """SELECT event_id, action_state FROM notification_events
               WHERE user_id = %s AND event_key = %s""",
            (user_id, event_key),
        )
        return cursor.fetchone()


def update_pending_proposal(
    user_id: int,
    event_id: int,
    title: str,
    body: str,
    payload: dict[str, Any],
) -> None:
    with open_cursor() as cursor:
        cursor.execute(
            """UPDATE notification_events
               SET title = %s, body = %s, payload = %s
               WHERE user_id = %s AND event_id = %s AND action_state = 'pending'""",
            (title, body, json.dumps(payload, ensure_ascii=False), user_id, event_id),
        )


def create_category_rebalance_once(
    user_id: int,
    category_id: int,
    budget_month: Any,
    event_key: str,
    title: str,
    body: str,
    payload: dict[str, Any],
    tone: str = "high",
) -> bool:
    """Persist the first over-threshold prompt, independent of event retention/deletion."""
    with open_cursor() as cursor:
        cursor.execute(
            """INSERT IGNORE INTO category_threshold_prompts
               (user_id, category_id, budget_month) VALUES (%s, %s, %s)""",
            (user_id, category_id, budget_month),
        )
        if cursor.rowcount != 1:
            return False
        cursor.execute(
            """INSERT IGNORE INTO notification_events
               (user_id, event_key, event_type, entity_id, title, body, payload, tone)
               VALUES (%s, %s, 'category_rebalance', %s, %s, %s, %s, %s)""",
            (user_id, event_key, category_id, title, body,
             json.dumps(payload, ensure_ascii=False), tone),
        )
        inserted = cursor.rowcount == 1
        if not inserted:
            return False
        _prune_old_events(cursor, user_id)
        return True


def resolve_event(user_id: int, event_id: int, action_state: str) -> bool:
    if action_state not in {"accepted", "dismissed", "read"}:
        raise ValueError("Trạng thái xử lý thông báo không hợp lệ.")
    with open_cursor() as cursor:
        cursor.execute(
            """
            UPDATE notification_events
            SET action_state = %s, resolved_at = CURRENT_TIMESTAMP
            WHERE user_id = %s AND event_id = %s AND action_state = 'pending'
            """,
            (action_state, user_id, event_id),
        )
        return cursor.rowcount == 1
