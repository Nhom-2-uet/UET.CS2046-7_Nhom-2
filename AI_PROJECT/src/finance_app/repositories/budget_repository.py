# ---- (1. IMPORT) ----
from typing import Any

from finance_app.models.budget_settings import BudgetSettings
from finance_app.repositories._db import open_cursor as _open_cursor


# ---- (3. CHUYỂN DÒNG DATABASE THÀNH MODEL PYTHON) ----
def _row_to_budget_settings(row: dict[str, Any]) -> BudgetSettings:
    """Chuyển một dòng database thành model BudgetSettings."""
    return BudgetSettings(
        setting_id=row["setting_id"],
        user_id=row["user_id"],
        monthly_budget_vnd=row["monthly_budget_vnd"],
        weekday_daily_limit_vnd=row["weekday_daily_limit_vnd"],
        weekend_daily_limit_vnd=row["weekend_daily_limit_vnd"],
        payday=row["payday"],
        reserve_rate=row["reserve_rate"],
        updated_at=row["updated_at"],
        monthly_net_income_vnd=row.get("monthly_net_income_vnd"),
        lifestyle_description=row.get("lifestyle_description"),
        income_is_recurring=bool(row.get("income_is_recurring", False)),
        current_reserve_vnd=row.get("current_reserve_vnd", 0),
        wallet_deduction_vnd=row.get("wallet_deduction_vnd", 0),
        monthly_budget_percent=row.get("monthly_budget_percent", 70),
    )


# ---- (4. KIỂM TRA DỮ LIỆU ĐẦU VÀO) ----
def _check_positive(value: int, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} phải là số nguyên dương.")


def _check_non_negative(value: int, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} phải là số nguyên không âm.")


# ---- (5. READ: ĐỌC THIẾT LẬP NGÂN SÁCH) ----
def get_budget_settings(user_id: int) -> BudgetSettings | None:
    """Đọc thiết lập ngân sách của user; trả None nếu chưa có."""
    _check_positive(user_id, "user_id")

    with _open_cursor() as cursor:
        cursor.execute(
            """
            SELECT
                setting_id,
                user_id,
                monthly_budget_vnd,
                weekday_daily_limit_vnd,
                weekend_daily_limit_vnd,
                payday,
                reserve_rate,
                monthly_net_income_vnd,
                current_reserve_vnd,
                wallet_deduction_vnd,
                lifestyle_description,
                income_is_recurring,
                monthly_budget_percent,
                updated_at
            FROM budget_settings
            WHERE user_id = %s
            """,
            (user_id,),
        )
        row = cursor.fetchone()

    return _row_to_budget_settings(row) if row is not None else None


# ---- (6. CREATE / UPDATE: LƯU THIẾT LẬP NGÂN SÁCH) ----
def save_budget_settings(
    user_id: int,
    monthly_budget_vnd: int,
    payday: int | None = None,
    weekday_daily_limit_vnd: int = 0,
    weekend_daily_limit_vnd: int = 0,
    current_reserve_vnd: int = 0,
    monthly_net_income_vnd: int = 0,
    monthly_budget_percent: int = 70,
) -> BudgetSettings:
    """Save wallet funds and derive the spending budget from monthly income."""

    # Kiểm tra mã người dùng và số tiền ngân sách.
    _check_positive(user_id, "user_id")
    _check_non_negative(monthly_budget_vnd, "monthly_budget_vnd")
    _check_non_negative(current_reserve_vnd, "current_reserve_vnd")
    _check_non_negative(monthly_net_income_vnd, "monthly_net_income_vnd")
    if (
        not isinstance(monthly_budget_percent, int)
        or isinstance(monthly_budget_percent, bool)
        or not 0 <= monthly_budget_percent <= 100
    ):
        raise ValueError("Tỷ lệ ngân sách tháng phải nằm trong khoảng từ 0 đến 100%.")
    monthly_budget_vnd = monthly_net_income_vnd * monthly_budget_percent // 100
    _check_non_negative(weekday_daily_limit_vnd, "weekday_daily_limit_vnd")
    _check_non_negative(weekend_daily_limit_vnd, "weekend_daily_limit_vnd")

    # payday có thể để trống; nếu nhập thì phải là ngày 1 đến 31.
    if payday is not None:
        if not isinstance(payday, int) or isinstance(payday, bool) or not 1 <= payday <= 31:
            raise ValueError("payday phải nằm trong khoảng từ 1 đến 31.")

    with _open_cursor() as cursor:
        # Serialize monthly-budget changes with category-budget updates.
        cursor.execute("SELECT user_id FROM users WHERE user_id = %s FOR UPDATE", (user_id,))
        if cursor.fetchone() is None:
            raise ValueError("Không tìm thấy người dùng.")
        if monthly_budget_vnd > 0:
            cursor.execute(
                """
                SELECT budget_month, SUM(limit_vnd) AS allocated_vnd
                FROM category_budgets
                WHERE user_id = %s
                GROUP BY budget_month
                HAVING SUM(limit_vnd) > %s
                LIMIT 1
                """,
                (user_id, monthly_budget_vnd),
            )
            over_allocated = cursor.fetchone()
        else:
            over_allocated = None
        if over_allocated is not None:
            raise ValueError(
                "Ngân sách tháng không thể thấp hơn tổng hạn mức danh mục đã lưu "
                f"cho tháng {over_allocated['budget_month']:%m/%Y} "
                f"({int(over_allocated['allocated_vnd']):,} đ)."
            )
        # user_id là duy nhất trong bảng:
        # chưa có thì thêm dòng, đã có thì cập nhật ngân sách và ngày nhận tiền.
        cursor.execute(
            """
            INSERT INTO budget_settings (
                user_id,
                monthly_budget_vnd,
                weekday_daily_limit_vnd,
                weekend_daily_limit_vnd,
                payday,
                monthly_net_income_vnd,
                current_reserve_vnd,
                monthly_budget_percent
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                monthly_budget_vnd = VALUES(monthly_budget_vnd),
                weekday_daily_limit_vnd = VALUES(weekday_daily_limit_vnd),
                weekend_daily_limit_vnd = VALUES(weekend_daily_limit_vnd),
                payday = VALUES(payday),
                monthly_net_income_vnd = VALUES(monthly_net_income_vnd),
                current_reserve_vnd = VALUES(current_reserve_vnd),
                monthly_budget_percent = VALUES(monthly_budget_percent)
            """,
            (user_id, monthly_budget_vnd, weekday_daily_limit_vnd,
             weekend_daily_limit_vnd, payday, monthly_net_income_vnd,
             current_reserve_vnd, monthly_budget_percent),
        )

        # Đọc lại dòng vừa lưu để trả về model Python.
        cursor.execute(
            """
            SELECT
                setting_id,
                user_id,
                monthly_budget_vnd,
                weekday_daily_limit_vnd,
                weekend_daily_limit_vnd,
                payday,
                reserve_rate,
                monthly_net_income_vnd,
                current_reserve_vnd,
                wallet_deduction_vnd,
                lifestyle_description,
                income_is_recurring,
                monthly_budget_percent,
                updated_at
            FROM budget_settings
            WHERE user_id = %s
            """,
            (user_id,),
        )
        row = cursor.fetchone()

        if row is None:
            raise RuntimeError("Không đọc lại được thiết lập ngân sách vừa lưu.")

        return _row_to_budget_settings(row)
