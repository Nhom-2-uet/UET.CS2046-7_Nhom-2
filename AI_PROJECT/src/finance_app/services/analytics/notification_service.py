"""Rule-based notification generation from current finance data."""

from datetime import date, datetime
from typing import Any

from finance_app.services.analytics.budget_service import BudgetService
from finance_app.repositories import (
    budget_repository,
    category_budget_repository,
    notification_repository,
    saving_goal_repository,
    transaction_repository,
)
from finance_app.ai.service import (
    generate_budget_commentary,
    generate_unusual_transaction_advice,
)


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
    def _equal_rebalance(
        amount: int, others: list[dict[str, Any]], spent_by_id: dict[int, int]
    ) -> list[dict[str, int]] | None:
        """Split a reduction evenly among eligible categories, flooring limits at zero."""
        remaining = amount
        reductions = {int(row["category_id"]): 0 for row in others}
        capacity = {
            int(row["category_id"]): max(
                0,
                int(row["limit_vnd"]) - int(spent_by_id.get(int(row["category_id"]), 0)),
            )
            for row in others
        }
        active = list(reductions)
        while remaining and active:
            share, extra = divmod(remaining, len(active))
            distributed = 0
            next_active = []
            for index, category_id in enumerate(active):
                wanted = (
                    (1 if index < extra else 0)
                    if share == 0
                    else share + (1 if extra and index < extra else 0)
                )
                if wanted == 0:
                    next_active.append(category_id)
                    continue
                take = min(wanted, capacity[category_id])
                reductions[category_id] += take
                capacity[category_id] -= take
                distributed += take
                if capacity[category_id] > 0:
                    next_active.append(category_id)
            if distributed == 0:
                break
            remaining -= distributed
            active = next_active
        if remaining:
            return None
        return [
            {"category_id": int(row["category_id"]),
             "name": str(row.get("name") or "Danh mục"),
             "old_limit_vnd": int(row["limit_vnd"]),
             "limit_vnd": int(row["limit_vnd"]) - reductions[int(row["category_id"])]}
            for row in others
        ]

    @staticmethod
    def sync_user_events(user_id: int, month: date | None = None) -> list[dict[str, Any]]:
        """Persist goal, category-limit, and single-transaction alert events."""
        selected_month = (month or date.today()).replace(day=1)
        if selected_month.month == 12:
            next_month = date(selected_month.year + 1, 1, 1)
        else:
            next_month = date(selected_month.year, selected_month.month + 1, 1)
        end_date = date.fromordinal(next_month.toordinal() - 1)

        settings = budget_repository.get_budget_settings(user_id)
        category_budgets = category_budget_repository.get_category_budgets(
            user_id, selected_month
        )
        transactions = transaction_repository.get_transactions_for_logic(
            user_id, selected_month, end_date
        )
        # Compare each expense with the wallet balance immediately before it.
        wallet_total = 0
        if settings is not None:
            wallet_total = max(
                0,
                int(settings.current_reserve_vnd or 0)
                + int(settings.monthly_net_income_vnd or 0)
                - int(settings.wallet_deduction_vnd or 0),
            )
        wallet_balance = wallet_total
        chronological_transactions = sorted(
            transactions,
            key=lambda row: (
                _as_date(row.get("date")) or date.min,
                int(row.get("transaction_id") or 0),
            ),
        )
        for transaction in chronological_transactions:
            if transaction.get("type") == "income":
                try:
                    wallet_balance += max(0, int(transaction.get("amount") or 0))
                except (TypeError, ValueError, OverflowError):
                    pass
                continue
            if transaction.get("type") != "expense":
                continue
            try:
                amount = int(transaction.get("amount") or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if amount <= 0:
                continue
            balance_before_transaction = wallet_balance
            if balance_before_transaction > 0 and amount * 100 > balance_before_transaction * 80:
                try:
                    transaction_id = int(transaction.get("transaction_id"))
                except (TypeError, ValueError, OverflowError):
                    transaction_id = 0
                if transaction_id > 0:
                    event_key = f"unusual-expense:{transaction_id}"
                    if not notification_repository.event_exists(user_id, event_key):
                        percent = amount * 100 / balance_before_transaction
                        category = str(transaction.get("category") or "Chi tiêu")
                        description = str(transaction.get("description") or "").strip()
                        context = {
                            "transaction_amount_vnd": amount,
                            "wallet_balance_before_vnd": balance_before_transaction,
                            "wallet_share_percent": round(percent, 1),
                            "category": category,
                            "description": description[:300],
                            "transaction_date": str(transaction.get("date") or ""),
                        }
                        try:
                            advice = generate_unusual_transaction_advice(context)
                        except Exception:
                            advice = (
                                "Giao dịch này chiếm phần lớn số tiền hiện có. Hãy kiểm tra giao dịch có "
                                "đúng và cần thiết không, đồng thời cân nhắc các khoản chi sắp tới."
                            )
                        body = (
                            f"Một giao dịch {category} trị giá {_format_vnd(amount)} chiếm "
                            f"{percent:.1f}% số dư ví trước giao dịch "
                            f"({_format_vnd(balance_before_transaction)}).\n\n"
                            f"Lời khuyên AI: {advice}"
                        )
                        notification_repository.create_once(
                            user_id,
                            event_key,
                            "unusual_transaction",
                            transaction_id,
                            "Giao dịch chi tiêu bất thường",
                            body,
                            "high",
                            payload={
                                "transaction_id": transaction_id,
                                "amount_vnd": amount,
                                "wallet_total_vnd": balance_before_transaction,
                                "usage_percent": round(percent, 1),
                            },
                        )
            wallet_balance = max(0, wallet_balance - amount)

        totals: dict[int, int] = {}
        monthly_total_spent = 0
        monthly_total_income = 0
        for transaction in transactions:
            if transaction.get("type") == "income":
                try:
                    monthly_total_income += max(0, int(transaction.get("amount") or 0))
                except (TypeError, ValueError, OverflowError):
                    pass
                continue
            if transaction.get("type") != "expense":
                continue
            try:
                amount = max(0, int(transaction.get("amount") or 0))
            except (TypeError, ValueError, OverflowError):
                continue
            monthly_total_spent += amount
            try:
                category_id = int(transaction.get("category_id"))
            except (TypeError, ValueError, OverflowError):
                continue
            totals[category_id] = totals.get(category_id, 0) + amount

        available_savings = max(
            0,
            wallet_total + monthly_total_income - monthly_total_spent
            - int(settings.monthly_budget_vnd or 0),
        ) if settings is not None else 0
        for goal in saving_goal_repository.get_saving_goals(user_id, status="active"):
            if available_savings < int(goal.target_amount_vnd):
                continue
            goal_type = getattr(goal, "goal_type", "accumulate")
            event_type = (
                "goal_purchase_ready" if goal_type == "purchase"
                else "goal_accumulate_ready"
            )
            notification_repository.create_once(
                user_id,
                f"goal-ready:{goal.goal_id}",
                event_type,
                goal.goal_id,
                "Đã đủ tiền cho mục tiêu tiết kiệm",
                f"Bạn đã đủ {_format_vnd(goal.target_amount_vnd)} cho mục tiêu “{goal.name}”. Bạn muốn hoàn thành mục tiêu này không?",
                "medium",
            )

        category_names = {int(row["category_id"]): str(row.get("name") or "Danh mục") for row in category_budgets}
        for item in category_budgets:
            limit = int(item.get("limit_vnd") or 0)
            category = str(item.get("name") or "Danh mục")
            category_id = int(item["category_id"])
            spent = totals.get(category_id, 0)
            if limit <= 0 or spent < limit:
                continue
            exceeded = spent > limit
            event_type = "category_exceeded" if exceeded else "category_exhausted"
            title = "Đã vượt định mức danh mục" if exceeded else "Đã dùng hết định mức danh mục"
            body = (
                f"Bạn đã chi {_format_vnd(spent)} cho {category}, "
                f"vượt {_format_vnd(spent - limit)} so với định mức {_format_vnd(limit)}."
                if exceeded else
                f"Bạn đã dùng hết định mức {category}: đã chi {_format_vnd(spent)} / {_format_vnd(limit)}."
            )
            notification_repository.upsert_category_limit(
                user_id,
                f"category-limit:{selected_month:%Y-%m}:{item['category_id']}",
                int(item["category_id"]),
                event_type,
                title,
                body,
            )
            if spent * 100 > limit * 150:
                proposal_key = f"category-rebalance:{selected_month:%Y-%m}:{category_id}"
                existing_proposal = notification_repository.get_event_by_key(user_id, proposal_key)
                if existing_proposal and existing_proposal["action_state"] != "pending":
                    continue
                others = [
                    row for row in category_budgets
                    if int(row["category_id"]) != category_id
                    and totals.get(int(row["category_id"]), 0) < int(row["limit_vnd"])
                ]
                proposed = NotificationService._equal_rebalance(spent - limit, others, totals)
                pct = spent * 100 / limit
                if proposed is None:
                    title = f"{category} đã vượt ngưỡng 150%"
                    advice = (
                        "Không thể chia toàn bộ phần vượt vì các danh mục khác không còn "
                        "đủ hạn mức chưa sử dụng. Bạn có thể tự điều chỉnh lại kế hoạch."
                    )
                    message = (
                        f"Bạn đã chi {_format_vnd(spent)} ({pct:.0f}% hạn mức), vượt "
                        f"{_format_vnd(spent - limit)}. {advice}"
                    )
                    payload = {"budget_month": selected_month.isoformat(), "allocations": [], "feasible": False}
                    if existing_proposal:
                        notification_repository.update_pending_proposal(
                            user_id, int(existing_proposal["event_id"]), title, message, payload
                        )
                    else:
                        notification_repository.create_category_rebalance_once(
                            user_id, category_id, selected_month, proposal_key,
                            title, message, payload,
                        )
                    continue

                proposed_by_id = {row["category_id"]: row["limit_vnd"] for row in proposed}
                context = {
                    "category": category,
                    "spent_vnd": spent,
                    "limit_vnd": limit,
                    "usage_percent": round(pct, 1),
                    "overrun_vnd": spent - limit,
                    "redistribution": "Chia đều phần vượt cho các danh mục đang dưới 100%",
                    "new_limits": [
                        {"category": category_names[int(row["category_id"])],
                         "old_limit_vnd": int(row["limit_vnd"]),
                         "new_limit_vnd": proposed_by_id[int(row["category_id"])]}
                        for row in others
                    ],
                }
                try:
                    advice = generate_budget_commentary(context)
                except Exception:
                    advice = (
                        f"Bạn đã chi vượt {_format_vnd(spent - limit)}. Đề xuất chia đều "
                        "phần vượt cho các danh mục đang dưới 100%; mục nhận tiền có thể vượt 100%."
                    )
                title = f"{category} đã vượt ngưỡng 150%"
                message = (
                    f"Bạn đã chi {_format_vnd(spent)} ({pct:.0f}% hạn mức { _format_vnd(limit) }), "
                    f"vượt {_format_vnd(spent - limit)}.\n\nLời khuyên AI: {advice}\n\n"
                    "Bạn muốn chia đều phần vượt cho các danh mục hiện dưới 100% không?"
                )
                payload = {"budget_month": selected_month.isoformat(), "allocations": proposed,
                           "feasible": True, "overrun_vnd": spent - limit}
                if existing_proposal:
                    notification_repository.update_pending_proposal(
                        user_id, int(existing_proposal["event_id"]), title, message, payload
                    )
                else:
                    notification_repository.create_category_rebalance_once(
                        user_id, category_id, selected_month, proposal_key,
                        title, message, payload,
                    )

        # Create the monthly overrun event last so the five-notification retention
        # policy does not immediately prune this month-level warning.
        monthly_budget = int(settings.monthly_budget_vnd or 0) if settings is not None else 0
        if monthly_budget > 0 and monthly_total_spent > monthly_budget:
            event_key = f"monthly-budget-exceeded:{selected_month:%Y-%m}"
            if not notification_repository.event_exists(user_id, event_key):
                overrun = monthly_total_spent - monthly_budget
                usage_percent = monthly_total_spent * 100 / monthly_budget
                context = {
                    "month": selected_month.strftime("%m/%Y"),
                    "monthly_budget_vnd": monthly_budget,
                    "total_expenses_vnd": monthly_total_spent,
                    "over_budget_vnd": overrun,
                    "usage_percent": round(usage_percent, 1),
                }
                try:
                    advice = generate_budget_commentary(context)
                except Exception:
                    advice = (
                        "Bạn đã chi vượt ngân sách tháng. Hãy xem lại các khoản chi còn lại, "
                        "ưu tiên nhu cầu thiết yếu và cân nhắc điều chỉnh kế hoạch cho phần "
                        "thời gian còn lại trong tháng."
                    )
                body = (
                    f"Bạn đã chi {_format_vnd(monthly_total_spent)} trên ngân sách tháng "
                    f"{_format_vnd(monthly_budget)} ({usage_percent:.1f}%), vượt "
                    f"{_format_vnd(overrun)}.\n\nLời khuyên: {advice[:600]}"
                )
                notification_repository.create_once(
                    user_id,
                    event_key,
                    "monthly_budget_exceeded",
                    0,
                    "Đã vượt ngân sách tháng",
                    body,
                    "high",
                    payload={
                        "budget_month": selected_month.isoformat(),
                        "monthly_budget_vnd": monthly_budget,
                        "total_expenses_vnd": monthly_total_spent,
                        "over_budget_vnd": overrun,
                        "usage_percent": round(usage_percent, 1),
                    },
                )
        return notification_repository.list_recent(user_id)

    @staticmethod
    def list_events(user_id: int) -> list[dict[str, Any]]:
        return notification_repository.list_recent(user_id)

    @staticmethod
    def clear_events(user_id: int) -> int:
        return notification_repository.delete_all(user_id)

    @staticmethod
    def get_event(user_id: int, event_id: int) -> dict[str, Any] | None:
        return notification_repository.get_event(user_id, event_id)

    @staticmethod
    def resolve_event(user_id: int, event_id: int, action_state: str) -> bool:
        return notification_repository.resolve_event(user_id, event_id, action_state)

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
                if result["status"] == "EXCEEDED":
                    continue  # The durable exhaustion event is rendered separately.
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
                if status == "active" and deadline is not None and deadline < current_date and target is not None and progress is not None and progress < target:
                    alerts.append({"icon": "⏰", "title": "Mục tiêu đã quá hạn", "body": f"{name} quá hạn ngày {deadline:%d/%m/%Y} và tiến độ còn thiếu {_format_vnd(target - progress)}.", "level": "Cần chú ý", "tone": "medium", "rank": "1"})
        return sorted(alerts, key=lambda item: (item["rank"], item["title"]))
