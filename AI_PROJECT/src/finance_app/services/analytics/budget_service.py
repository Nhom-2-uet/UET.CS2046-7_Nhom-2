from datetime import date, datetime
import unicodedata
from typing import Any
from finance_app.services.analytics.finance_service import FinanceService


def _format_vnd(amount: int | float) -> str:
    return f"{amount:,.0f} đ".replace(",", ".")


class BudgetService:
    @staticmethod
    def analyze_required_expenses(expenses: list[Any]) -> dict[str, Any]:
        """Validate, total, and prioritize required expenses for presentation."""
        valid = [item for item in expenses if getattr(item, "status", None) in {"unpaid", "paid", "cancelled"}]
        invalid_count = len(expenses) - len(valid)
        unpaid_total = sum(
            max(0, int(getattr(item, "amount_vnd", 0) or 0))
            for item in valid if item.status == "unpaid"
        )

        return {
            "valid_expenses": valid,
            "invalid_count": invalid_count,
            "unpaid_total": unpaid_total,
        }

    @staticmethod
    def order_required_expenses(expenses: list[Any]) -> list[Any]:
        """Prioritize housing and travel obligations in the required-expense list."""
        def sort_key(item: Any) -> tuple[int, str, int]:
            name = str(getattr(item, "name", "")).casefold()
            normalized = "".join(
                char for char in unicodedata.normalize("NFKD", name)
                if not unicodedata.combining(char)
            )
            if any(word in normalized for word in ("tien tro", "tien nha", "phong tro", "nha tro")):
                priority = 0
            elif any(word in normalized for word in ("di lai", "di chuyen", "xe om")):
                priority = 1
            elif normalized.strip() in {"khac", "other"}:
                priority = 3
            else:
                priority = 2
            return priority, name, int(getattr(item, "expense_id", 0) or 0)

        ranked = sorted(expenses, key=sort_key)
        rent = [item for item in ranked if sort_key(item)[0] == 0]
        travel = [item for item in ranked if sort_key(item)[0] == 1]
        others = [item for item in ranked if sort_key(item)[0] not in {0, 1}]
        if rent and travel:
            return [rent[0], travel[0], *rent[1:], *travel[1:], *others]
        return ranked

    @staticmethod
    def sum_for_date(expense_rows: list[dict[str, Any]], selected_date: date) -> int:
        return sum(int(row["amount"]) for row in expense_rows if row.get("date") == selected_date)

    @staticmethod
    def daily_limit_for_date(settings: Any, selected_date: date) -> int:
        """Choose the configured weekday or weekend limit for a date."""
        field = "weekend_daily_limit_vnd" if selected_date.weekday() >= 5 else "weekday_daily_limit_vnd"
        value = getattr(settings, field, 0) if settings is not None else 0
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def normalize_expense_transactions(transactions: list[Any]) -> dict[str, Any]:
        """Validate transaction rows and aggregate expense amounts for a period."""
        rows: list[dict[str, Any]] = []
        skipped = 0
        for item in transactions:
            kind = getattr(item, "transaction_type", None)
            if isinstance(item, dict):
                kind = item.get("transaction_type")
            if kind == "income":
                continue
            raw_date = item.get("transaction_date") if isinstance(item, dict) else getattr(item, "transaction_date", None)
            amount = item.get("amount_vnd") if isinstance(item, dict) else getattr(item, "amount_vnd", None)
            category = item.get("category_name") if isinstance(item, dict) else getattr(item, "category_name", None)
            if isinstance(raw_date, datetime):
                raw_date = raw_date.date()
            elif isinstance(raw_date, str):
                try:
                    raw_date = date.fromisoformat(raw_date[:10])
                except ValueError:
                    raw_date = None
            if kind != "expense" or not isinstance(raw_date, date) or isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                skipped += 1
                continue
            rows.append({"date": raw_date, "amount": amount, "category": category})
        return {"expense_rows": rows, "total_expense": sum(row["amount"] for row in rows), "skipped": skipped}

    @staticmethod
    def summarize_categories(expense_rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Aggregate category totals, shares, and unassigned expense amounts."""
        totals: dict[str, int] = {}
        unassigned = 0
        for row in expense_rows:
            category = row.get("category")
            if isinstance(category, str) and category.strip():
                totals[category] = totals.get(category, 0) + int(row["amount"])
            else:
                unassigned += int(row["amount"])
        total = sum(totals.values())
        return {
            "category_totals": totals,
            "total_categorized": total,
            "unassigned_total": unassigned,
            "shares": {name: amount / total if total else 0 for name, amount in totals.items()},
        }

    @classmethod
    def evaluate_monthly_limit(cls, monthly_budget: int | None, spent: int) -> dict[str, Any]:
        """Return monthly budget status and display-independent metrics."""
        if monthly_budget is None or monthly_budget <= 0:
            return {"budget": None, "spent": spent, "remaining": None, "usage": None, "status": "UNSET"}
        result = cls.evaluate_budget_status("Ngân sách tháng", monthly_budget, spent)
        return {
            "budget": monthly_budget,
            "spent": spent,
            "remaining": int(result["remaining_amount"]),
            "usage": result["usage_percentage"] / 100,
            "status": result["status"],
        }

    @classmethod
    def evaluate_daily_limit(cls, daily_limit: int, spent: int) -> dict[str, Any]:
        return cls.evaluate_budget_status("Chi tiêu hôm nay", daily_limit, spent, warning_threshold=80)

    @classmethod
    def evaluate_category_limits(
        cls, category_totals: dict[str, int], limits: dict[str, int]
    ) -> dict[str, dict[str, Any]]:
        """Evaluate draft category limits and their warning bands."""
        results = {}
        for category, raw_limit in limits.items():
            limit = int(raw_limit)
            if limit <= 0:
                continue
            spent = category_totals.get(category, 0)
            usage = spent / limit
            results[category] = {
                "spent": spent,
                "limit": limit,
                "remaining": limit - spent,
                "usage": usage,
                "status": "EXCEEDED" if usage >= 1 else "WARNING" if usage >= 0.7 else "SAFE",
                "band": "EXCEEDED" if usage >= 1 else "WARNING" if usage >= 0.9 else "NEAR" if usage >= 0.7 else "SAFE",
                "progress": min(max(usage, 0), 1),
                "notice": (
                    f"{category}: đã vượt hạn mức {_format_vnd(spent - limit)}."
                    if usage >= 1 else
                    f"{category}: đã dùng {usage:.0%} hạn mức."
                    if usage >= 0.8 else None
                ),
            }
        return results

    @staticmethod
    def summarize_category_budget_allocation(
        monthly_budget: int | None,
        category_budgets: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Compare saved category limits with the user's monthly total budget."""
        allocated = sum(
            max(0, int(item.get("limit_vnd", 0) or 0))
            for item in category_budgets
        )
        total = int(monthly_budget) if monthly_budget and monthly_budget > 0 else None
        remaining = total - allocated if total is not None else None
        return {
            "monthly_budget_vnd": total,
            "allocated_vnd": allocated,
            "remaining_vnd": remaining,
            "over_allocated_vnd": max(0, -remaining) if remaining is not None else 0,
            "is_valid": total is not None and allocated <= total,
        }

    @staticmethod
    def evaluate_budget_status(
        label: str,
        budget_limit: float,
        spent_amount: float,
        warning_threshold: float = 80.0,
    ) -> dict[str, Any]:
        if budget_limit < 0 or spent_amount < 0:
            raise ValueError("Hạn mức ngân sách và số tiền chi tiêu không được âm.")
        if not 0 <= warning_threshold <= 100:
            raise ValueError("warning_threshold phải nằm trong khoảng 0 đến 100.")

        remaining = budget_limit - spent_amount

        if budget_limit > 0:
            usage_percent = round((spent_amount / budget_limit) * 100, 2)
        else:
            usage_percent = 100.0 if spent_amount > 0 else 0.0

        if spent_amount >= budget_limit and spent_amount > 0:
            status = "EXCEEDED"
            threshold_message = "đã vượt" if spent_amount > budget_limit else "đã chạm"
            alert_msg = (
                f"Cảnh báo: '{label}' {threshold_message} ngân sách "
                f"{abs(remaining):,.0f} VNĐ ({usage_percent}%)."
            )
        elif usage_percent >= warning_threshold:
            status = "WARNING"
            alert_msg = (
                f"Lưu ý: '{label}' đã dùng {usage_percent}% ngân sách. "
                f"Chỉ còn {remaining:,.0f} VNĐ."
            )
        else:
            status = "SAFE"
            alert_msg = (
                f"'{label}' đang trong tầm kiểm soát "
                f"(Còn lại {remaining:,.0f} VNĐ)."
            )

        return {
            "label": label,
            "budget_limit": budget_limit,
            "spent_amount": spent_amount,
            "remaining_amount": remaining,
            "usage_percentage": usage_percent,
            "status": status,
            "alert_message": alert_msg,
        }

    @classmethod
    def evaluate_category_budget(
        cls,
        category: str,
        budget_limit: float,
        spent_amount: float,
        warning_threshold: float = 80.0,
    ) -> dict[str, Any]:
        """Tương thích API cũ; dùng chung cách tính trạng thái ngân sách."""
        result = cls.evaluate_budget_status(
            category, budget_limit, spent_amount, warning_threshold
        )
        result["category"] = result.pop("label")
        return result

    @classmethod
    def check_all_budgets(
        cls,
        transactions: list[dict[str, Any]],
        budgets: dict[str, float],
        month: int,
        year: int,
        warning_threshold: float = 80.0,
    ) -> list[dict[str, Any]]:
       
        cat_summary = FinanceService.get_expense_by_category(transactions, month, year)
        spent_map = {
            item["category"]: item["amount"]
            for item in cat_summary.get("categories", [])
        }

        results = []
        for category, limit in budgets.items():
            spent = spent_map.get(category, 0.0)
            results.append(
                cls.evaluate_category_budget(
                    category=category,
                    budget_limit=limit,
                    spent_amount=spent,
                    warning_threshold=warning_threshold,
                )
            )

        return results
