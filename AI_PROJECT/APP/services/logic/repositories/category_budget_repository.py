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


def apply_category_rebalance(
    user_id: int,
    budget_month: date,
    allocations: list[dict[str, int]],
) -> None:
    """Apply a confirmed category reallocation atomically, preserving spent floors."""
    _check_positive(user_id, "user_id")
    _check_month(budget_month)
    if not allocations:
        raise ValueError("Không có hạn mức nào cần điều chỉnh.")
    with open_cursor() as cursor:
        monthly_budget = _lock_user_and_get_monthly_budget(cursor, user_id)
        cursor.execute(
            """SELECT category_id, limit_vnd FROM category_budgets
               WHERE user_id = %s AND budget_month = %s FOR UPDATE""",
            (user_id, budget_month),
        )
        current = {int(row["category_id"]): int(row["limit_vnd"]) for row in cursor.fetchall()}
        proposed = dict(current)
        for item in allocations:
            category_id = int(item["category_id"])
            new_limit = int(item["limit_vnd"])
            if category_id not in current or new_limit < 0:
                raise ValueError("Đề xuất chứa hạn mức danh mục không hợp lệ.")
            proposed[category_id] = new_limit
        if sum(proposed.values()) > monthly_budget:
            raise ValueError("Tổng hạn mức mới vượt ngân sách tháng.")
        for category_id, new_limit in proposed.items():
            if new_limit != current[category_id]:
                cursor.execute(
                    """UPDATE category_budgets SET limit_vnd = %s,
                       updated_at = CURRENT_TIMESTAMP
                       WHERE user_id = %s AND category_id = %s AND budget_month = %s""",
                    (new_limit, user_id, category_id, budget_month),
                )


def save_ai_budget_plan(
    user_id: int,
    budget_month: date,
    monthly_net_income_vnd: int,
    lifestyle_description: str,
    income_is_recurring: bool,
    payday: int | None,
    allocations: list[dict[str, Any]],
    monthly_budget_percent: int = 70,
) -> dict[str, Any]:
    """Atomically save the confirmed monthly budget profile and category limits."""
    _check_positive(user_id, "user_id")
    _check_month(budget_month)
    _check_positive(monthly_net_income_vnd, "monthly_net_income_vnd")
    if not isinstance(lifestyle_description, str) or len(lifestyle_description) > 1000:
        raise ValueError("Mô tả lối sống không hợp lệ hoặc vượt quá 1.000 ký tự.")
    if not isinstance(income_is_recurring, bool):
        raise ValueError("income_is_recurring phải là boolean.")
    if payday is not None and (
        not isinstance(payday, int) or isinstance(payday, bool) or not 1 <= payday <= 31
    ):
        raise ValueError("Ngày nhận lương phải nằm trong khoảng 1 đến 31.")
    if (
        not isinstance(monthly_budget_percent, int)
        or isinstance(monthly_budget_percent, bool)
        or not 0 <= monthly_budget_percent <= 100
    ):
        raise ValueError("Tỷ lệ ngân sách tháng phải nằm trong khoảng 0 đến 100%.")
    spending_cap = monthly_net_income_vnd * monthly_budget_percent // 100
    if spending_cap <= 0:
        raise ValueError("Thu nhập quá nhỏ để tạo hạn mức ngân sách.")

    seen: set[str] = set()
    clean_allocations: list[tuple[str, int]] = []
    for item in allocations:
        category = item.get("category")
        amount = item.get("amount_vnd")
        if not isinstance(category, str) or not category.strip():
            raise ValueError("Mỗi hạn mức cần có danh mục hợp lệ.")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
            raise ValueError("Hạn mức phải là số nguyên không âm.")
        category = category.strip()
        if category in seen:
            raise ValueError(f"Danh mục {category} bị lặp trong kế hoạch.")
        seen.add(category)
        if amount > 0:
            clean_allocations.append((category, amount))
    total_allocated = sum(amount for _, amount in clean_allocations)
    if not clean_allocations:
        raise ValueError("Cần ít nhất một hạn mức dương để lưu kế hoạch.")
    if total_allocated > spending_cap:
        raise ValueError(
            f"Tổng hạn mức {total_allocated:,} đ vượt trần {monthly_budget_percent}% thu nhập "
            f"({spending_cap:,} đ)."
        )

    with open_cursor() as cursor:
        cursor.execute("SELECT user_id FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        if cursor.fetchone() is None:
            raise ValueError("Không tìm thấy người dùng.")
        cursor.execute(
            """
            SELECT budget_month, SUM(limit_vnd) AS allocated_vnd
            FROM category_budgets
            WHERE user_id = %s AND budget_month <> %s
            GROUP BY budget_month
            HAVING SUM(limit_vnd) > %s
            LIMIT 1
            """,
            (user_id, budget_month, spending_cap),
        )
        conflicting_month = cursor.fetchone()
        if conflicting_month is not None:
            raise ValueError(
                "Trần ngân sách mới thấp hơn hạn mức đã lưu cho tháng "
                f"{conflicting_month['budget_month']:%m/%Y}. Hãy điều chỉnh tháng đó trước."
            )

        cursor.execute(
            "SELECT category_id, name FROM categories "
            "WHERE type = 'expense' AND is_active = TRUE"
        )
        category_ids = {row["name"]: row["category_id"] for row in cursor.fetchall()}
        unknown = [name for name, _ in clean_allocations if name not in category_ids]
        if unknown:
            raise ValueError("Danh mục không hợp lệ: " + ", ".join(unknown))

        cursor.execute(
            """
            INSERT INTO budget_settings (
                user_id, monthly_budget_vnd, weekday_daily_limit_vnd,
                weekend_daily_limit_vnd, payday, monthly_net_income_vnd,
                lifestyle_description, income_is_recurring, monthly_budget_percent
            ) VALUES (%s, %s, 0, 0, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                monthly_budget_vnd = VALUES(monthly_budget_vnd),
                payday = VALUES(payday),
                monthly_net_income_vnd = VALUES(monthly_net_income_vnd),
                lifestyle_description = VALUES(lifestyle_description),
                income_is_recurring = VALUES(income_is_recurring),
                monthly_budget_percent = VALUES(monthly_budget_percent)
            """,
            (user_id, spending_cap, payday, monthly_net_income_vnd,
             lifestyle_description.strip(), income_is_recurring, monthly_budget_percent),
        )
        cursor.execute(
            "DELETE FROM category_budgets WHERE user_id = %s AND budget_month = %s",
            (user_id, budget_month),
        )
        for category, amount in clean_allocations:
            cursor.execute(
                """
                INSERT INTO category_budgets (user_id, category_id, budget_month, limit_vnd)
                VALUES (%s, %s, %s, %s)
                """,
                (user_id, category_ids[category], budget_month, amount),
            )
    return {
        "monthly_net_income_vnd": monthly_net_income_vnd,
        "monthly_budget_vnd": spending_cap,
        "allocated_vnd": total_allocated,
        "planned_saving_vnd": monthly_net_income_vnd - total_allocated,
        "budget_month": budget_month,
    }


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
