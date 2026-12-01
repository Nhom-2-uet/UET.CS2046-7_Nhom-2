"""Persistent per-category monthly spending limits."""

from datetime import date, datetime
from typing import Any

from services.logic.repositories._db import open_cursor


def _check_positive(value: int, field: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{field} phải là số nguyên dương.")


def _check_month(value: date) -> None:
    if not isinstance(value, date) or isinstance(value, datetime) or value.day != 1:
        raise ValueError("budget_month phải là ngày đầu tiên của tháng.")


def _lock_user_and_get_monthly_budget(cursor: Any, user_id: int) -> int:
    cursor.execute("SELECT user_id FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
    if cursor.fetchone() is None:
        raise ValueError("Không tìm thấy người dùng.")
    cursor.execute(
        "SELECT monthly_budget_vnd FROM budget_settings WHERE user_id = %s",
        (user_id,),
    )
    row = cursor.fetchone()
    monthly_budget = int(row["monthly_budget_vnd"]) if row is not None else 0
    if monthly_budget <= 0:
        raise ValueError("Hãy thiết lập ngân sách tháng trước khi đặt hạn mức theo danh mục.")
    return monthly_budget


def get_category_budgets(user_id: int, budget_month: date) -> list[dict[str, Any]]:
    _check_positive(user_id, "user_id")
    _check_month(budget_month)
    with open_cursor() as cursor:
        cursor.execute(
            """
            SELECT cb.category_budget_id, cb.user_id, cb.category_id,
                   c.name, cb.budget_month, cb.limit_vnd,
                   cb.created_at, cb.updated_at
            FROM category_budgets AS cb
            JOIN categories AS c ON c.category_id = cb.category_id
            WHERE cb.user_id = %s AND cb.budget_month = %s
            ORDER BY c.name
            """,
            (user_id, budget_month),
        )
        return cursor.fetchall()


def save_category_budget(
    user_id: int,
    category_id: int,
    budget_month: date,
    limit_vnd: int,
) -> dict[str, Any]:
    _check_positive(user_id, "user_id")
    _check_positive(category_id, "category_id")
    _check_positive(limit_vnd, "limit_vnd")
    _check_month(budget_month)

    with open_cursor() as cursor:
        monthly_budget = _lock_user_and_get_monthly_budget(cursor, user_id)
        cursor.execute(
            """
            SELECT category_id FROM categories
            WHERE category_id = %s AND type = 'expense' AND is_active = TRUE
            """,
            (category_id,),
        )
        if cursor.fetchone() is None:
            raise ValueError("Danh mục chi tiêu không tồn tại hoặc đã bị khóa.")
        cursor.execute(
            """
            SELECT COALESCE(SUM(limit_vnd), 0) AS allocated_vnd
            FROM category_budgets
            WHERE user_id = %s AND budget_month = %s AND category_id <> %s
            """,
            (user_id, budget_month, category_id),
        )
        allocated = int(cursor.fetchone()["allocated_vnd"] or 0)
        if allocated + limit_vnd > monthly_budget:
            available = max(0, monthly_budget - allocated)
            raise ValueError(
                "Tổng hạn mức các danh mục sẽ vượt ngân sách tháng. "
                f"Các mục khác đã phân bổ {allocated:,} đ; mục này tối đa "
                f"{available:,} đ trong ngân sách {monthly_budget:,} đ."
            )
        cursor.execute(
            """
            INSERT INTO category_budgets (user_id, category_id, budget_month, limit_vnd)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                limit_vnd = VALUES(limit_vnd), updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, category_id, budget_month, limit_vnd),
        )
        cursor.execute(
            """
            SELECT cb.category_budget_id, cb.user_id, cb.category_id,
                   c.name, cb.budget_month, cb.limit_vnd,
                   cb.created_at, cb.updated_at
            FROM category_budgets AS cb
            JOIN categories AS c ON c.category_id = cb.category_id
            WHERE cb.user_id = %s AND cb.category_id = %s AND cb.budget_month = %s
            """,
            (user_id, category_id, budget_month),
        )
        row = cursor.fetchone()
        if row is None:
            raise RuntimeError("Không đọc lại được hạn mức danh mục vừa lưu.")
        return row


def delete_category_budget(user_id: int, category_id: int, budget_month: date) -> bool:
    _check_positive(user_id, "user_id")
    _check_positive(category_id, "category_id")
    _check_month(budget_month)
    with open_cursor() as cursor:
        cursor.execute(
            """
            DELETE FROM category_budgets
            WHERE user_id = %s AND category_id = %s AND budget_month = %s
            """,
            (user_id, category_id, budget_month),
        )
        return cursor.rowcount == 1
