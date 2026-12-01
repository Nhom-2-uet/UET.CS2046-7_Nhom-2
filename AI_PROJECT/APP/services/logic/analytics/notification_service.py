"""Rule-based notification generation from current finance data."""

from datetime import date, datetime
from typing import Any

from services.logic.analytics.budget_service import BudgetService


def _format_vnd(amount: int | float) -> str:
    return f"{amount:,.0f} đ".replace(",", ".")


def _value(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


class NotificationService:
    @staticmethod
    def build_current_alerts(
        snapshot: dict[str, Any],
        month: date,
        category_limits: dict[str, Any] | None = None,
        today: date | None = None,
    ) -> list[dict[str, str]]:
        """Build notices from monthly budgets, category limits, and saving goals."""
        alerts: list[dict[str, str]] = []
        errors = snapshot.get("errors", {})
        start_date = month.replace(day=1)
        if start_date.month == 12:
            next_start = date(start_date.year + 1, 1, 1)
        else:
            next_start = date(start_date.year, start_date.month + 1, 1)
        end_date = date.fromordinal(next_start.toordinal() - 1)
        transactions = snapshot.get("transactions", [])
        matching = [
            item for item in transactions
            if (_as_date(_value(item, "transaction_date")) is not None
                and start_date <= _as_date(_value(item, "transaction_date")) <= end_date)
        ]

        settings = snapshot.get("settings")
        budget = _value(settings, "monthly_budget_vnd") if settings else None
        try:
            budget = int(budget) if budget is not None else None
        except (TypeError, ValueError, OverflowError):
            budget = None
        if budget and budget > 0 and "transactions" not in errors:
            summary = BudgetService.normalize_expense_transactions(matching)
            status = BudgetService.evaluate_monthly_limit(budget, summary["total_expense"])
            usage = status["usage"] or 0
            if status["status"] == "EXCEEDED":
                alerts.append({
                    "icon": "🚨", "title": "Đã vượt ngân sách tháng",
                    "body": f"Đã chi {_format_vnd(status['spent'])} trên ngân sách {_format_vnd(budget)} ({usage:.0%}).",
                    "level": "Cao", "tone": "high", "rank": "0",
                })
            elif usage >= 0.8:
                alerts.append({
                    "icon": "⚠️", "title": "Sắp chạm ngân sách tháng",
                    "body": f"Đã chi {_format_vnd(status['spent'])} trên ngân sách {_format_vnd(budget)} ({usage:.0%}).",
                    "level": "Cần chú ý", "tone": "medium", "rank": "1",
                })

        if "transactions" not in errors and isinstance(category_limits, dict):
            normalized = BudgetService.normalize_expense_transactions(matching)
            category_data = BudgetService.summarize_categories(normalized["expense_rows"])
            evaluations = BudgetService.evaluate_category_limits(
                category_data["category_totals"], category_limits
            )
            for category, result in evaluations.items():
                usage = result["usage"]
                if usage < 0.7:
                    continue
                if result["status"] == "EXCEEDED":
                    title, level, tone, rank = "Đã vượt hạn mức danh mục", "Cao", "high", "0"
                    body = f"{category}: đã chi {_format_vnd(result['spent'])}, vượt {_format_vnd(-result['remaining'])} so với hạn mức {_format_vnd(result['limit'])} ({usage:.0%})."
                elif usage >= 0.9:
                    title, level, tone, rank = "Sắp vượt hạn mức danh mục", "Cần chú ý", "medium", "1"
                    body = f"{category}: đã dùng {usage:.0%} hạn mức ({_format_vnd(result['spent'])} / {_format_vnd(result['limit'])})."
                else:
                    title, level, tone, rank = "Đang tiến gần hạn mức danh mục", "Theo dõi", "low", "2"
                    body = f"{category}: đã dùng {usage:.0%} hạn mức ({_format_vnd(result['spent'])} / {_format_vnd(result['limit'])})."
                alerts.append({"icon": "📊", "title": title, "body": body, "level": level, "tone": tone, "rank": rank})

        current_date = today or date.today()
        if "goals" not in errors:
            for goal in snapshot.get("goals", []):
                status = _value(goal, "status")
                target = _value(goal, "target_amount_vnd")
                progress = _value(goal, "progress_vnd")
                deadline = _as_date(_value(goal, "deadline"))
                name = str(_value(goal, "name", "Mục tiêu tiết kiệm"))
                try:
                    target = int(target) if target is not None else None
                    progress = int(progress) if progress is not None else None
                except (TypeError, ValueError, OverflowError):
                    target = progress = None
                if status == "finished":
                    alerts.append({"icon": "✅", "title": "Mục tiêu đã hoàn thành", "body": f"{name} đã được đánh dấu hoàn thành.", "level": "Thông tin", "tone": "low", "rank": "3"})
                elif status == "active" and target and progress is not None and progress >= target:
                    alerts.append({"icon": "🎯", "title": "Tiến độ đã chạm số tiền mục tiêu", "body": f"{name}: đã tích lũy {_format_vnd(progress)} trên mục tiêu {_format_vnd(target)}. Trạng thái mục tiêu hiện vẫn là đang thực hiện.", "level": "Thông tin", "tone": "low", "rank": "3"})
                elif status == "active" and deadline is not None and deadline < current_date and target is not None and progress is not None and progress < target:
                    alerts.append({"icon": "⏰", "title": "Mục tiêu đã quá hạn", "body": f"{name} quá hạn ngày {deadline:%d/%m/%Y} và tiến độ còn thiếu {_format_vnd(target - progress)}.", "level": "Cần chú ý", "tone": "medium", "rank": "1"})
        return sorted(alerts, key=lambda item: (item["rank"], item["title"]))
