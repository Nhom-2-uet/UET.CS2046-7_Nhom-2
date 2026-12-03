"""Use case layer used by the command router."""

import re
import unicodedata
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from APP.services import user_service
from APP.schemas.budget_schema import BudgetAdjustmentOperation
from services.logic.analytics.finance_service import FinanceService
from services.logic.analytics.insight_service import InsightService
from services.ai_service import (
    answer_finance_question,
    explain_finance_result,
    extract_with_openai,
    generate_budget_commentary,
    parse_budget_adjustment,
    propose_category_budget,
)
from services.logic.analytics.finance_service import FinanceService
from services.logic.repositories import budget_repository as budgets
from services.logic.repositories import category_budget_repository as category_budgets
from services.logic.repositories import required_expense_repository as expenses
from services.logic.repositories import saving_goal_repository as goals
from services.logic.repositories.transaction_repository import get_categories
from services.transaction_service import (
    list_transactions,
    remove_transaction,
    save_transaction,
    save_transactions,
)
_AMOUNT_PATTERN = re.compile(
    r"(?<![\w])(?P<number>\d+(?:[.,]\d+)*)(?P<space>\s*)"
    r"(?P<unit>tỷ|tỉ|triệu|tr|củ|nghìn|ngàn|k|vnd|đồng|đ)\b",
    re.IGNORECASE,
)


def _parse_amount_from_question(question: str) -> int | None:
    """Parse an explicitly currency-marked amount; never infer a bare number."""
    matches = list(_AMOUNT_PATTERN.finditer(question))
    if not matches:
        return None

    # Prefer the first explicit amount. A bare count such as "2 tháng" is not
    # considered an amount because it has no currency unit.
    match = matches[0]
    raw_number = match.group("number")
    unit = match.group("unit").casefold()
    if "." in raw_number and "," in raw_number:
        decimal_separator = "." if raw_number.rfind(".") > raw_number.rfind(",") else ","
        integer_part, fractional_part = raw_number.rsplit(decimal_separator, 1)
        raw_number = integer_part.replace(".", "").replace(",", "") + "." + fractional_part
    elif "." in raw_number or "," in raw_number:
        separator = "." if "." in raw_number else ","
        parts = raw_number.split(separator)
        if len(parts) > 2 and all(len(part) == 3 for part in parts[1:]):
            raw_number = "".join(parts)
        elif len(parts) == 2 and len(parts[1]) == 3:
            raw_number = "".join(parts)
        else:
            raw_number = raw_number.replace(separator, ".")

    try:
        amount = Decimal(raw_number)
    except InvalidOperation:
        return None

    multiplier = {
        "k": 1_000,
        "nghìn": 1_000,
        "ngàn": 1_000,
        "tr": 1_000_000,
        "triệu": 1_000_000,
        "củ": 1_000_000,
        "tỷ": 1_000_000_000,
        "tỉ": 1_000_000_000,
    }.get(unit, 1)
    value = int(amount * multiplier)
    return value if value > 0 else None


def _normalize_command_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", without_marks).strip()


def _parse_direct_budget_adjustment(
    instruction: str,
    category_names: list[str],
) -> BudgetAdjustmentOperation | None:
    """Deterministically parse a single explicit category and money amount."""
    normalized = _normalize_command_text(instruction)
    amount = _parse_amount_from_question(instruction)
    if amount is None:
        return None

    if any(phrase in normalized for phrase in ("tang them", "cong them")):
        action = "increase"
    elif any(phrase in normalized for phrase in ("giam them", "giam bot", "bot di")):
        action = "decrease"
    elif any(verb in normalized.split() for verb in ("dat", "chinh", "doi", "sua")) and any(
        marker in normalized.split() for marker in ("thanh", "la", "bang", "muc")
    ):
        action = "set"
    else:
        return None

    normalized_categories = {
        _normalize_command_text(name): name for name in category_names
    }
    matches = [
        name for normalized_name, name in normalized_categories.items()
        if normalized_name and normalized_name in normalized
    ]
    if not matches:
        # Common English spellings for the Vietnamese coffee category.
        coffee_category = normalized_categories.get("ca phe")
        if coffee_category and re.search(r"\b(coffee|cafe)\b", normalized):
            matches = [coffee_category]
    if len(set(matches)) != 1:
        return None
    return BudgetAdjustmentOperation(
        operation=action,
        category=matches[0],
        amount_vnd=amount,
    )


def _build_finance_answer(question: str, user_id: int) -> dict[str, Any]:
    """Compute trusted personal finance context, then ask AIS to advise."""
    today = date.today()
    if today.month == 1:
        previous_year, previous_month = today.year - 1, 12
    else:
        previous_year, previous_month = today.year, today.month - 1
    previous_start = date(previous_year, previous_month, 1)
    previous_end = date(
        previous_year,
        previous_month,
        min(today.day, monthrange(previous_year, previous_month)[1]),
    )
    month_end = date(today.year, today.month, monthrange(today.year, today.month)[1])

    all_transactions = list_transactions(
        user_id, start_date=previous_start, end_date=today
    )
    current_transactions = [
        item for item in all_transactions
        if item.transaction_date.year == today.year
        and item.transaction_date.month == today.month
    ]
    previous_transactions = [
        item for item in all_transactions
        if item.transaction_date.year == previous_year
        and item.transaction_date.month == previous_month
        and item.transaction_date <= previous_end
    ]

    def totals(transactions: list[Any]) -> tuple[int, int]:
        income = sum(
            item.amount_vnd for item in transactions
            if item.transaction_type == "income"
        )
        expense = sum(
            item.amount_vnd for item in transactions
            if item.transaction_type == "expense"
        )
        return income, expense

    current_income, current_expense = totals(current_transactions)
    previous_income, previous_expense = totals(previous_transactions)
    category_totals: dict[str, int] = {}
    for item in current_transactions:
        if item.transaction_type == "expense":
            category_totals[item.category_name] = (
                category_totals.get(item.category_name, 0) + item.amount_vnd
            )
    sorted_categories = sorted(
        category_totals.items(), key=lambda pair: pair[1], reverse=True
    )

    budget = budgets.get_budget_settings(user_id)
    if budget is not None:
        budget_limit_value = int(budget.monthly_budget_vnd)
        budget_limit: int | None = budget_limit_value
        reserve_amount: int | None = int(
            Decimal(budget_limit_value) * Decimal(str(budget.reserve_rate))
        )
    else:
        budget_limit = None
        reserve_amount = None
    remaining_budget = budget_limit - current_expense if budget_limit is not None else None

    unpaid_expenses = expenses.get_required_expenses(user_id, status="unpaid")
    upcoming_expenses = [
        item for item in unpaid_expenses
        if today <= item.due_date <= month_end
    ]
    upcoming_required_amount = sum(item.amount_vnd for item in upcoming_expenses)
    discretionary_budget = (
        max(0, remaining_budget - reserve_amount - upcoming_required_amount)
        if remaining_budget is not None and reserve_amount is not None
        else None
    )

    active_goals = goals.get_saving_goals(user_id, status="active")
    goal_context = [
        {
            "name": item.name,
            "remaining_vnd": max(0, item.target_amount_vnd - item.progress_vnd),
            "deadline": item.deadline.isoformat(),
        }
        for item in active_goals
    ]

    purchase_amount = _parse_amount_from_question(question)
    purchase_assessment = None
    if purchase_amount is not None:
        if discretionary_budget is None:
            purchase_assessment = {
                "amount_vnd": purchase_amount,
                "needs_amount_confirmation": purchase_amount >= 1_000_000_000,
                "can_fit_monthly_plan": None,
                "reason": "Chưa thiết lập ngân sách tháng nên chưa thể đánh giá theo hạn mức.",
            }
        else:
            purchase_assessment = {
                "amount_vnd": purchase_amount,
                "needs_amount_confirmation": purchase_amount >= 1_000_000_000,
                "discretionary_budget_before_purchase_vnd": discretionary_budget,
                "remaining_after_purchase_vnd": discretionary_budget - purchase_amount,
                "can_fit_monthly_plan": purchase_amount <= discretionary_budget,
                "reason": (
                    "Khoản mua nằm trong phần ngân sách linh hoạt ước tính còn lại."
                    if purchase_amount <= discretionary_budget
                    else "Khoản mua vượt phần ngân sách linh hoạt ước tính còn lại."
                ),
            }

    context = {
        "period": today.strftime("%Y-%m"),
        "period_scope": "Từ đầu tháng đến hôm nay",
        "transaction_count": len(current_transactions),
        "income_vnd": current_income,
        "expense_vnd": current_expense,
        "net_cash_flow_vnd": current_income - current_expense,
        "saving_rate_percent": round(
            (current_income - current_expense) / current_income * 100, 1
        ) if current_income > 0 else None,
        "top_expense_categories": [
            {"category": name, "amount_vnd": amount,
             "share_percent": round(amount / current_expense * 100, 1) if current_expense else 0}
            for name, amount in sorted_categories[:5]
        ],
        "same_days_previous_month": {
            "period": f"{previous_year:04d}-{previous_month:02d}-01 to {previous_end.isoformat()}",
            "income_vnd": previous_income,
            "expense_vnd": previous_expense,
            "expense_change_vnd": current_expense - previous_expense,
            "expense_change_percent": round(
                (current_expense - previous_expense) / previous_expense * 100, 1
            ) if previous_expense > 0 else None,
        },
        "monthly_budget_vnd": budget_limit,
        "budget_used_percent": round(current_expense / budget_limit * 100, 1)
            if budget_limit and budget_limit > 0 else None,
        "budget_remaining_vnd": remaining_budget,
        "reserve_target_vnd": reserve_amount,
        "upcoming_unpaid_required_expenses_this_month": [
            {"name": item.name, "amount_vnd": item.amount_vnd,
             "due_date": item.due_date.isoformat()}
            for item in upcoming_expenses
        ],
        "upcoming_required_total_vnd": upcoming_required_amount,
        "estimated_discretionary_budget_vnd": discretionary_budget,
        "active_saving_goals": goal_context,
        "purchase_assessment": purchase_assessment,
    }

    answer = answer_finance_question(question, financial_context=context)
    summary = {
        "period": today.strftime("%m/%Y"),
        "income_vnd": current_income,
        "expense_vnd": current_expense,
        "budget_remaining_vnd": remaining_budget,
        "top_category": sorted_categories[0][0] if sorted_categories else None,
        "purchase_assessment": purchase_assessment,
        "has_transactions": bool(current_transactions),
    }
    return {"answer": answer, "summary": summary}


def execute(command: str, data: dict[str, Any]) -> Any:
    if command == "auth.login":
        user = user_service.authenticate_user(data["username"], data["password"])
        if user is None:
            raise ValueError("Tên đăng nhập hoặc mật khẩu không đúng.")
        return user
    if command == "auth.register":
        return user_service.create_user(
            data["username"], data["password"], data["display_name"]
        )
    if command == "profile.update_name":
        return user_service.update_display_name(
            int(data["user_id"]), data["display_name"]
        )
    if command == "profile.change_password":
        return user_service.change_password(
            int(data["user_id"]), data["old_password"], data["new_password"]
        )
    if command == "ai.extract":
        return extract_with_openai(data["text"])
    if command == "ai.explain":
        return explain_finance_result(data["result"])

    user_commands = {
        "transaction.categories", "transaction.list", "transaction.create",
        "transaction.create_many", "transaction.update", "transaction.delete",
        "budget.get", "budget.save", "budget.category.list",
        "budget.category.save", "budget.category.delete",
        "budget.plan.generate", "budget.plan.adjust", "budget.plan.save",
        "expense.list", "expense.create",
        "expense.update", "expense.delete", "goal.list", "goal.create",
        "goal.update", "goal.cancel", "goal.complete", "goal.history",
        "finance.ask", "finance.summary", "finance.budget_insight",
    }
    if command not in user_commands:
        raise ValueError(f"Lệnh không được hỗ trợ: {command}")

    raw_user_id = data.get("user_id")
    if raw_user_id is None:
        raise ValueError("Vui lòng đăng nhập để thực hiện thao tác này.")
    user_id: int = int(raw_user_id)

    if command == "transaction.categories":
        return get_categories(data.get("transaction_type"))
    if command == "transaction.list":
        return list_transactions(
            user_id, data.get("start_date"), data.get("end_date")
        )
    if command == "transaction.create":
        return save_transaction(user_id, data)
    if command == "transaction.create_many":
        return save_transactions(user_id, data.get("transactions", []))
    if command == "transaction.update":
        return save_transaction(user_id, data, data["transaction_id"])
    if command == "transaction.delete":
        return remove_transaction(user_id, data["transaction_id"])
    if command == "budget.get":
        return budgets.get_budget_settings(user_id)
    if command == "budget.save":
        return budgets.save_budget_settings(
            user_id,
            int(data["monthly_budget_vnd"]),
            data.get("payday"),
            int(data.get("weekday_daily_limit_vnd", 0)),
            int(data.get("weekend_daily_limit_vnd", 0)),
        )
    if command == "budget.category.list":
        return category_budgets.get_category_budgets(
            user_id, data["budget_month"]
        )
    if command == "budget.category.save":
        return category_budgets.save_category_budget(
            user_id,
            int(data["category_id"]),
            data["budget_month"],
            int(data["limit_vnd"]),
        )
    if command == "budget.category.delete":
        return category_budgets.delete_category_budget(
            user_id, int(data["category_id"]), data["budget_month"]
        )
    if command == "expense.list":
        return expenses.get_required_expenses(user_id, data.get("status"))
    if command == "expense.create":
        return expenses.create_required_expense(
            user_id, data["name"], int(data["amount_vnd"]), data["due_date"]
        )
    if command == "expense.update":
        return expenses.update_required_expense(
            user_id, data["expense_id"], data["name"],
            int(data["amount_vnd"]), data["due_date"]
        )
    if command == "expense.delete":
        return expenses.delete_required_expense(user_id, data["expense_id"])
    if command == "goal.list":
        # Goal hết hạn được tự hoàn thành khi số dư thực tế (thu trừ chi)
        # lớn hơn mục tiêu. Lấy toàn bộ giao dịch để tính số dư ngân hàng.
        all_goals = goals.get_saving_goals(user_id)
        active_expired = [
            goal for goal in all_goals
            if goal.status == "active" and goal.deadline <= date.today()
        ]
        if active_expired:
            balance = FinanceService.summarize_transactions(
                list_transactions(user_id, None, None)
            )["summary"]["net_balance"]
            for goal in active_expired:
                if balance > goal.target_amount_vnd:
                    goals.complete_saving_goal(user_id, goal.goal_id, int(balance))
        return goals.get_saving_goals(user_id, data.get("status"))
    if command == "goal.create":
        return goals.create_saving_goal(
            user_id, data["name"], int(data["target_amount_vnd"]), data["deadline"]
        )
    if command == "goal.update":
        return goals.update_saving_goal_details(
            user_id, data["goal_id"], int(data["target_amount_vnd"]), data["deadline"]
        )
    if command == "goal.cancel":
        return goals.cancel_saving_goal(user_id, data["goal_id"])
    if command == "goal.complete":
        balance = FinanceService.summarize_transactions(
            list_transactions(user_id, None, None)
        )["summary"]["net_balance"]
        return goals.complete_saving_goal(
            user_id, int(data["goal_id"]), int(balance)
        )
    if command == "goal.history":
        return goals.get_daily_progress_history(
            user_id,
            int(data["goal_id"]),
            data.get("start_date"),
            data.get("end_date"),
        )
    if command == "finance.ask":
        return _build_finance_answer(data["question"], user_id)
    if command == "finance.summary":
        start_date = data.get("start_date")
        end_date = data.get("end_date")
        records = list_transactions(user_id, start_date, end_date)
        summary = FinanceService.summarize_transactions(records)
        return {"transactions": records, **summary}
    if command == "finance.budget_insight":
        month = int(data["month"])
        year = int(data["year"])
        if not 1 <= month <= 12 or year < 1:
            raise ValueError("Tháng hoặc năm không hợp lệ.")
        start = date(year, month, 1)
        end = date(year + (month == 12), month % 12 + 1, 1)
        records = list_transactions(user_id, start, date.fromordinal(end.toordinal() - 1))
        settings = budgets.get_budget_settings(user_id)
        configured_budget = int(settings.monthly_budget_vnd) if settings else 0
        result = InsightService.analyze_monthly_budget(
            records, configured_budget, month, year
        )
        period_end = date(year + (month == 12), month % 12 + 1, 1)
        period_start = date(year, month, 1)
        unpaid = expenses.get_required_expenses(user_id, status="unpaid")
        due_in_period = [
            item for item in unpaid
            if period_start <= item.due_date < period_end
        ]
        result["upcoming_required_expenses"] = [
            {"name": item.name, "amount_vnd": item.amount_vnd,
             "due_date": item.due_date.isoformat()}
            for item in due_in_period
        ]
        result["upcoming_required_total_vnd"] = sum(
            item.amount_vnd for item in due_in_period
        )
        try:
            result["ai_commentary"] = generate_budget_commentary(result)
            result["ai_commentary_available"] = True
        except Exception:
            # Keep deterministic insights available when AI is not configured or unreachable.
            result["ai_commentary"] = None
            result["ai_commentary_available"] = False
        return result

    if command == "budget.plan.generate":
        income = int(data["monthly_net_income_vnd"])
        if income < 2:
            raise ValueError("Thu nhập tháng phải lớn hơn 1 VND.")
        categories = get_categories("expense")
        category_names = [item["name"] for item in categories]
        proposal = propose_category_budget(
            income,
            str(data.get("lifestyle_description", "")),
            data.get("fixed_monthly_expenses", []),
            category_names,
        )
        allowed = set(category_names)
        weights: dict[str, int] = {}
        rationales: dict[str, str] = {}
        for item in proposal.allocations:
            if item.category not in allowed or item.category in weights:
                raise ValueError("AI trả về danh mục không hợp lệ hoặc bị lặp.")
            weights[item.category] = item.priority_weight
            rationales[item.category] = item.rationale

        # Preserve complete category coverage even if the model omits a row.
        for category in category_names:
            weights.setdefault(category, 1)
            rationales.setdefault(category, "Mức phân bổ cơ bản để giữ hạn mức cho danh mục này.")

        spending_cap = income * 80 // 100
        total_weight = sum(weights.values())
        allocations = [
            {
                "category": category,
                "amount_vnd": spending_cap * weights[category] // total_weight,
                "rationale": rationales[category],
            }
            for category in category_names
        ]
        allocated = sum(item["amount_vnd"] for item in allocations)
        # Distribute integer-rounding remainder to the highest-priority category.
        if allocations:
            priority_category = max(category_names, key=lambda name: weights[name])
            next(item for item in allocations if item["category"] == priority_category)["amount_vnd"] += spending_cap - allocated
        allocated = sum(item["amount_vnd"] for item in allocations)
        return {
            "monthly_net_income_vnd": income,
            "spending_cap_vnd": spending_cap,
            "allocated_vnd": allocated,
            "planned_saving_vnd": income - allocated,
            "allocations": allocations,
            "explanation": proposal.explanation,
        }
    if command == "budget.plan.adjust":
        income = int(data["monthly_net_income_vnd"])
        if income <= 0:
            raise ValueError("Thu nhập tháng phải lớn hơn 0.")
        categories = get_categories("expense")
        category_names = [item["name"] for item in categories]
        allowed = set(category_names)
        current_rows = data.get("allocations", [])
        current: dict[str, dict[str, Any]] = {}
        for item in current_rows:
            name = item.get("category")
            amount = item.get("amount_vnd")
            if name not in allowed or name in current:
                raise ValueError("Bản hạn mức hiện tại có danh mục không hợp lệ hoặc bị lặp.")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                raise ValueError("Hạn mức hiện tại không hợp lệ.")
            current[name] = {
                "category": name,
                "amount_vnd": amount,
                "rationale": str(item.get("rationale", "")),
            }
        current_rows = [current[name] for name in category_names if name in current]
        instruction = str(data.get("instruction", ""))
        direct_operation = _parse_direct_budget_adjustment(instruction, category_names)
        if direct_operation:
            # Explicit commands such as “chỉnh hạn mức cà phê thành 800k” are
            # deterministic: do not let the language model reinterpret them.
            operations = [direct_operation]
        else:
            parsed = parse_budget_adjustment(instruction, current_rows, category_names)
            if parsed.clarification:
                return {"clarification": parsed.clarification}
            operations = parsed.operations
        if not operations:
            return {"clarification": "Mình chưa xác định được danh mục, thao tác hoặc số tiền. Bạn hãy viết rõ hơn."}

        explicit_amount = (
            _parse_amount_from_question(instruction)
            if len(operations) == 1 else None
        )
        for operation in operations:
            if operation.category not in allowed:
                raise ValueError(
                    f"Không tìm thấy danh mục '{operation.category}'. Hãy dùng tên danh mục đang hiển thị."
                )
            if operation.category not in current:
                current[operation.category] = {
                    "category": operation.category,
                    "amount_vnd": 0,
                    "rationale": "",
                }
            row = current[operation.category]
            if operation.operation == "set":
                row["amount_vnd"] = explicit_amount or operation.amount_vnd
            elif operation.operation == "increase":
                row["amount_vnd"] += explicit_amount or operation.amount_vnd
            else:
                new_amount = row["amount_vnd"] - (explicit_amount or operation.amount_vnd)
                if new_amount < 0:
                    raise ValueError(
                        f"Không thể giảm {operation.amount_vnd:,} đ vì hạn mức "
                        f"{operation.category} hiện chỉ là {row['amount_vnd']:,} đ."
                    )
                row["amount_vnd"] = new_amount
            row["rationale"] = "Đã điều chỉnh theo yêu cầu của bạn."

        allocations = [current[name] for name in category_names if name in current]
        spending_cap = income * 80 // 100
        allocated = sum(item["amount_vnd"] for item in allocations)
        if allocated > spending_cap:
            raise ValueError(
                f"Tổng hạn mức sau điều chỉnh là {allocated:,} đ, vượt trần "
                f"80% là {spending_cap:,} đ. Hãy giảm mục khác hoặc chọn mức thấp hơn."
            )
        return {
            "monthly_net_income_vnd": income,
            "spending_cap_vnd": spending_cap,
            "allocated_vnd": allocated,
            "planned_saving_vnd": income - allocated,
            "allocations": allocations,
            "adjustment_summary": f"Đã áp dụng {len(operations)} điều chỉnh vào bản xem trước.",
        }
    if command == "budget.plan.save":
        recurring = data.get("income_is_recurring", False)
        if not isinstance(recurring, bool):
            raise ValueError("income_is_recurring phải là boolean.")
        return category_budgets.save_ai_budget_plan(
            user_id,
            data["budget_month"],
            int(data["monthly_net_income_vnd"]),
            data.get("lifestyle_description", ""),
            recurring,
            data.get("payday"),
            data.get("allocations", []),
        )
    raise ValueError(f"Lệnh không được hỗ trợ: {command}")
