"""Use case layer used by the command router."""

import re
import unicodedata
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from finance_app.services import user_service
from finance_app.schemas.budget_schema import BudgetAdjustmentOperation
from finance_app.services.analytics.finance_service import FinanceService
from finance_app.services.analytics.insight_service import InsightService
from finance_app.services.analytics.notification_service import NotificationService
from finance_app.ai.service import (
    answer_finance_question,
    explain_finance_result,
    extract_with_openai,
    generate_budget_commentary,
    parse_budget_adjustment,
    propose_category_budget,
)
from finance_app.repositories import budget_repository as budgets
from finance_app.repositories import category_budget_repository as category_budgets
from finance_app.repositories import required_expense_repository as expenses
from finance_app.repositories import saving_goal_repository as goals
from finance_app.repositories.transaction_repository import get_categories
from finance_app.services.transaction_service import (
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
_PERCENT_PATTERN = re.compile(r"(?<!\d)(?P<percent>\d{1,3}(?:[.,]\d+)?)\s*%")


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


def _parse_budget_prompt_facts(text: str) -> tuple[int | None, list[dict[str, Any]]]:
    """Read explicit monthly income and fixed costs from a budget description."""
    matches = list(_AMOUNT_PATTERN.finditer(text))
    income = None
    fixed_expenses: list[dict[str, Any]] = []
    previous_end = 0
    for index, match in enumerate(matches):
        segment = text[max(previous_end, match.start() - 70):match.start()]
        amount = _parse_amount_from_question(match.group(0))
        previous_end = match.end()
        if amount is None:
            continue
        next_start = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        following_text = text[match.end():min(next_start, match.end() + 55)]
        normalized = _normalize_command_text(segment)
        following = _normalize_command_text(following_text)
        context = f"{normalized} {following}"
        monthly_context = any(
            cue in context for cue in ("moi thang", "hang thang", "thang")
        )
        if "thu nhap" in normalized and ("thang" in normalized or monthly_context):
            income = amount
            continue
        if any(word in context for word in ("dien nuoc", "tien dien", "tien nuoc")):
            category = "Khác"
            name = "Điện nước"
        elif any(word in context for word in ("thue nha", "tien tro", "nha tro")):
            category = "Tiền trọ"
            name = "Tiền thuê nhà"
        else:
            continue
        fixed_expenses.append({"name": name, "amount_vnd": amount, "category": category})
    return income, fixed_expenses


def _parse_savings_target(text: str) -> int | None:
    """Return an explicitly requested savings amount, if the user gave one."""
    for match in _AMOUNT_PATTERN.finditer(text):
        prefix = _normalize_command_text(text[max(0, match.start() - 70):match.start()])
        if "tiet kiem" in prefix:
            return _parse_amount_from_question(match.group(0))
    return None


def _normalize_command_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    # Vietnamese đ is not decomposed by NFKD, so map it explicitly; otherwise
    # “đều” becomes “đeu” and never matches the “deu” command keywords.
    without_marks = without_marks.replace("đ", "d")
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

    action = _explicit_budget_adjustment_action(normalized)
    if action is None:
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


def _parse_compound_budget_adjustments(
    instruction: str,
    category_names: list[str],
    current: dict[str, dict[str, Any]],
) -> tuple[list[BudgetAdjustmentOperation], str | None] | None:
    """Parse separate amount/action clauses without reusing one action for all amounts."""
    matches = list(_AMOUNT_PATTERN.finditer(instruction))
    if len(matches) < 2:
        return None

    normalized_categories = {
        _normalize_command_text(name): name for name in category_names
    }
    explicitly_named = {
        name for normalized_name, name in normalized_categories.items()
        if normalized_name and normalized_name in _normalize_command_text(instruction)
    }
    operations: list[BudgetAdjustmentOperation] = []
    for index, match in enumerate(matches):
        start = max(0, matches[index - 1].end() if index else match.start() - 100)
        end = min(
            matches[index + 1].start() if index + 1 < len(matches) else len(instruction),
            match.end() + 60,
        )
        clause = instruction[start:end]
        normalized_clause = _normalize_command_text(clause)
        action = _explicit_budget_adjustment_action(normalized_clause)
        amount = _parse_amount_from_question(match.group(0))
        if action is None or amount is None:
            return None

        mentioned = [
            name for normalized_name, name in normalized_categories.items()
            if normalized_name and normalized_name in normalized_clause
        ]
        if len(mentioned) == 1:
            category = mentioned[0]
        elif not mentioned and any(
            phrase in normalized_clause
            for phrase in (
                "muc bat ky", "danh muc bat ky",
                "muc nao cung duoc", "danh muc nao cung duoc",
            )
        ):
            candidates = [
                name for name in category_names
                if name not in explicitly_named
                and int(current.get(name, {}).get("amount_vnd", 0)) >= amount
            ]
            if not candidates:
                return (
                    [],
                    "Không tìm thấy danh mục nào khác có hạn mức đủ để giảm số tiền đã nêu.",
                )
            category = max(
                candidates,
                key=lambda name: int(current.get(name, {}).get("amount_vnd", 0)),
            )
        else:
            return ([], "Bạn hãy nêu rõ danh mục áp dụng cho từng khoản điều chỉnh.")

        operations.append(
            BudgetAdjustmentOperation(
                operation=action,
                category=category,
                amount_vnd=amount,
            )
        )

    return (operations, None)


def _explicit_budget_adjustment_action(normalized: str) -> str | None:
    words = normalized.split()
    if any(phrase in normalized for phrase in ("tang them", "cong them")) or (
        "chinh" in words and "them" in words
    ):
        return "increase"
    if "giam" in words or any(phrase in normalized for phrase in ("giam bot", "bot di")):
        return "decrease"
    if "dat han muc" in normalized:
        return "set"
    if any(verb in words for verb in ("dat", "chinh", "doi", "sua")) and any(
        marker in words for marker in ("thanh", "la", "bang")
    ):
        return "set"
    return None


def _clarify_missing_budget_category(
    instruction: str,
    category_names: list[str],
) -> str | None:
    """Ask deterministically when a clear amount and action omit the category."""
    amount = _parse_amount_from_question(instruction)
    action = _explicit_budget_adjustment_action(_normalize_command_text(instruction))
    if amount is None or action is None:
        return None

    normalized = _normalize_command_text(instruction)
    mentioned = [
        name for name in category_names
        if _normalize_command_text(name) in normalized
    ]
    if len(mentioned) == 1:
        return None

    amount_text = f"{amount:,}".replace(",", ".")
    verb = {"increase": "tăng thêm", "decrease": "giảm", "set": "đặt hạn mức"}[action]
    if action == "set":
        return f"Bạn muốn đặt hạn mức {amount_text} đồng cho danh mục nào?"
    return f"Bạn muốn {verb} {amount_text} đồng cho danh mục nào?"


def _parse_equal_budget_distribution(
    instruction: str,
    category_names: list[str],
) -> set[str] | None:
    """Recognize requests to split the current envelope evenly across categories."""
    normalized = _normalize_command_text(instruction)
    equal_phrases = (
        "chia deu", "phan bo deu", "chia dong deu", "chia bang nhau",
        "phan chia deu", "chia deu tien",
    )
    if not any(phrase in normalized for phrase in equal_phrases):
        return None

    if not _has_equal_split_exclusion_marker(normalized):
        return set()

    matches = {
        name for name in category_names
        if _normalize_command_text(name)
        and _normalize_command_text(name) in normalized
    }
    if not matches:
        return None
    return matches


def _has_equal_split_exclusion_marker(normalized: str) -> bool:
    """Recognize explicit or vague exclusions attached to an equal-split request."""
    exclusion_phrases = (
        "tru ", "ngoai tru ", "khong gom ", "khong tinh ",
        "khong su dung", "khong dung", "khong can", "khong nhu cau",
    )
    return any(phrase in normalized for phrase in exclusion_phrases)


def _parse_budget_generation_preferences(
    description: str,
    category_names: list[str],
) -> tuple[bool, set[str], str | None]:
    """Extract equal-split, exclusive-category, and no-spend preferences."""
    normalized = _normalize_command_text(description)
    equal_split = any(phrase in normalized for phrase in (
        "chia deu", "phan bo deu", "chia dong deu", "chia bang nhau",
        "phan chia deu", "chia deu tien",
    ))
    no_spend_cues = (
        "khong mat tien", "khong chi", "khong tieu", "khong phat sinh",
        "khong can chi", "khong ton tien", "khong dung tien",
    )
    has_exclusion_marker = any(phrase in normalized for phrase in (
        "tru muc ", "tru danh muc ", "ngoai tru ", "khong gom ", "khong tinh ",
    ))
    has_no_spend_cue = any(phrase in normalized for phrase in no_spend_cues)
    mentioned_categories = {
        name for name in category_names
        if _normalize_command_text(name)
        and _normalize_command_text(name) in normalized
    }
    exclusive_cues = (
        "chi danh tien cho ", "chi danh cho ", "chi duy nhat cho ",
        "chi tieu chi cho ", "toan bo tien cho ",
    )
    only_category = (
        next(iter(mentioned_categories))
        if len(mentioned_categories) == 1
        and any(cue in normalized for cue in exclusive_cues)
        else None
    )
    if only_category:
        return False, set(category_names) - {only_category}, only_category

    excluded = mentioned_categories if has_no_spend_cue or has_exclusion_marker else set()
    excluded |= _parse_explicit_no_spend_categories(description, category_names)
    return equal_split, excluded, None


def _parse_percentage_category_allocation(
    instruction: str,
    category_names: list[str],
) -> tuple[Decimal, str, str] | None:
    """Parse a percentage of the spendable monthly budget assigned to a category."""
    matches = list(_PERCENT_PATTERN.finditer(instruction))
    if len(matches) != 1:
        return None
    try:
        percentage = Decimal(matches[0].group("percent").replace(",", "."))
    except InvalidOperation:
        return None
    if not Decimal("0") < percentage <= Decimal("100"):
        return None

    normalized = _normalize_command_text(instruction)
    mentioned = [
        name for name in category_names
        if _normalize_command_text(name)
        and _normalize_command_text(name) in normalized
    ]
    if len(mentioned) != 1:
        return None
    # Category shares always use the configured spendable envelope, i.e. income
    # multiplied by the user's monthly budget percentage, not gross income.
    return percentage, mentioned[0], "monthly_budget"


def _make_percentage_budget_allocations(
    income: int,
    budget_percent: int,
    instruction: str,
    category_names: list[str],
    percentage_request: tuple[Decimal, str, str],
) -> list[dict[str, Any]]:
    """Set the named category's percentage and let AI split the remaining envelope."""
    percentage, target_category, basis = percentage_request
    spending_cap = income * budget_percent // 100
    target_amount = int(Decimal(spending_cap) * percentage / Decimal(100))
    if target_amount > spending_cap:
        raise ValueError(
            f"{percentage}% tương ứng {target_amount:,} đ, vượt ngân sách tháng "
            f"{spending_cap:,} đ. Hãy chọn tỷ lệ thấp hơn hoặc tăng tỷ lệ ngân sách tháng."
        )

    other_categories = [name for name in category_names if name != target_category]
    if not other_categories:
        raise ValueError("Cần ít nhất một danh mục khác để phân bổ phần ngân sách còn lại.")
    proposal = propose_category_budget(
        income, instruction, [], other_categories, budget_percent
    )
    weights = {
        item.category: item.priority_weight
        for item in proposal.allocations
        if item.category in other_categories
    }
    rationales = {
        item.category: item.rationale
        for item in proposal.allocations
        if item.category in other_categories
    }
    for category in other_categories:
        weights.setdefault(category, 1)
        rationales.setdefault(category, "Mức phân bổ cơ bản cho danh mục này.")

    remainder = spending_cap - target_amount
    total_weight = sum(weights.values())
    amounts = {
        category: remainder * weights[category] // total_weight
        for category in other_categories
    }
    rounding = remainder - sum(amounts.values())
    priority_category = max(other_categories, key=lambda name: weights[name])
    amounts[priority_category] += rounding
    amounts[target_category] = target_amount

    return [
        {
            "category": category,
            "amount_vnd": amounts.get(category, 0),
            "rationale": (
                f"Đặt bằng {percentage}% "
                "ngân sách chi tiêu tháng theo yêu cầu."
                if category == target_category
                else rationales.get(category, "Được AI chia phần ngân sách còn lại theo ưu tiên." )
            ),
        }
        for category in category_names
    ]


def _parse_explicit_no_spend_categories(
    instruction: str,
    category_names: list[str],
) -> set[str]:
    """Reliably identify categories named in direct no-spend statements."""
    normalized = _normalize_command_text(instruction)
    rent_category = next(
        (name for name in category_names if _normalize_command_text(name) == "tien tro"),
        None,
    )
    rent_is_not_paid = (
        rent_category is not None
        and any(marker in normalized for marker in (
            "khong tra tien thue nha", "khong phai tra tien thue nha",
            "khong tra tien tro", "khong phai tra tien tro",
            "khong ton tien thue nha", "khong mat tien thue nha",
        ))
    )
    if rent_is_not_paid:
        return {rent_category}
    no_spend_phrases = (
        "khong chi tien cho ", "khong chi cho ",
        "khong tieu tien cho ", "khong ton tien cho ",
        "khong mat tien cho ", "khong phat sinh chi phi cho ",
    )
    if not any(phrase in normalized for phrase in no_spend_phrases):
        return set()
    return {
        name for name in category_names
        if _normalize_command_text(name)
        and _normalize_command_text(name) in normalized
    }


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
        "notification.sync", "notification.list", "notification.resolve",
        "notification.clear",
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
            int(data.get("monthly_budget_vnd", 0)),
            data.get("payday"),
            int(data.get("weekday_daily_limit_vnd", 0)),
            int(data.get("weekend_daily_limit_vnd", 0)),
            int(data.get("current_reserve_vnd", 0)),
            int(data.get("monthly_net_income_vnd", 0)),
            int(data.get("monthly_budget_percent", 70)),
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
        return goals.get_saving_goals(user_id, data.get("status"))
    if command == "goal.create":
        return goals.create_saving_goal(
            user_id, data["name"], int(data["target_amount_vnd"]), data["deadline"],
            data.get("goal_type", "accumulate"),
        )
    if command == "goal.update":
        return goals.update_saving_goal_details(
            user_id, data["goal_id"], int(data["target_amount_vnd"]), data["deadline"]
        )
    if command == "goal.cancel":
        return goals.cancel_saving_goal(user_id, data["goal_id"])
    if command == "goal.complete":
        return goals.complete_saving_goal(
            user_id,
            int(data["goal_id"]),
            bool(data.get("deduct_from_wallet", False)),
        )
    if command == "goal.history":
        return goals.get_daily_progress_history(
            user_id,
            int(data["goal_id"]),
            data.get("start_date"),
            data.get("end_date"),
        )
    if command == "notification.sync":
        return NotificationService.sync_user_events(
            user_id, data.get("month", date.today().replace(day=1))
        )
    if command == "notification.list":
        return NotificationService.list_events(user_id)
    if command == "notification.clear":
        return NotificationService.clear_events(user_id)
    if command == "notification.resolve":
        event_id = int(data["event_id"])
        action = data["action"]
        event = NotificationService.get_event(user_id, event_id)
        if event is None or event["action_state"] != "pending":
            return False
        if event["event_type"] in {"goal_accumulate_ready", "goal_purchase_ready"}:
            if action == "accepted":
                goal = goals.complete_saving_goal(
                    user_id,
                    int(event["entity_id"]),
                    bool(data.get("deduct_from_wallet", False)),
                )
                if goal is None:
                    return False
            elif action != "dismissed":
                raise ValueError("Lựa chọn cho thông báo mục tiêu không hợp lệ.")
        elif event["event_type"] == "category_exhausted":
            if action != "read":
                raise ValueError("Thông báo hạn mức chỉ có thể được đánh dấu đã đọc.")
        elif event["event_type"] == "category_exceeded":
            if action != "read":
                raise ValueError("Thông báo hạn mức chỉ có thể được đánh dấu đã đọc.")
        elif event["event_type"] == "unusual_transaction":
            if action != "read":
                raise ValueError("Thông báo giao dịch bất thường chỉ có thể được đánh dấu đã đọc.")
        elif event["event_type"] == "monthly_budget_exceeded":
            if action != "read":
                raise ValueError("Thông báo vượt ngân sách tháng chỉ có thể được đánh dấu đã đọc.")
        elif event["event_type"] == "category_rebalance":
            if action == "accepted":
                payload = event.get("payload") or {}
                if payload.get("budget_month"):
                    NotificationService.sync_user_events(
                        user_id, date.fromisoformat(payload["budget_month"])
                    )
                    event = NotificationService.get_event(user_id, event_id) or event
                    payload = event.get("payload") or {}
                if not payload.get("feasible") or not payload.get("allocations"):
                    raise ValueError("Đề xuất này không thể áp dụng vì hạn mức các mục còn lại không đủ.")
                recommended = {
                    int(item["category_id"]): item
                    for item in payload["allocations"]
                }
                submitted = data.get("allocations") or payload["allocations"]
                submitted_by_id = {int(item["category_id"]): item for item in submitted}
                if len(submitted_by_id) != len(submitted) or set(submitted_by_id) != set(recommended):
                    raise ValueError("Danh sách danh mục trong đề xuất đã thay đổi. Hãy mở lại bảng chỉnh sửa.")
                total_reduction = 0
                for category_id, item in submitted_by_id.items():
                    new_limit = int(item["limit_vnd"])
                    old_limit = int(recommended[category_id]["old_limit_vnd"])
                    if new_limit < 0 or new_limit > old_limit:
                        raise ValueError("Hạn mức mới phải nằm trong khoảng từ 0 đến hạn mức hiện tại.")
                    total_reduction += old_limit - new_limit
                if total_reduction != int(payload["overrun_vnd"]):
                    raise ValueError(
                        "Tổng phần giảm phải đúng bằng số tiền vượt ngân sách "
                        f"({int(payload['overrun_vnd']):,} đ)."
                    )
                category_budgets.apply_category_rebalance(
                    user_id,
                    date.fromisoformat(payload["budget_month"]),
                    [{"category_id": category_id, "limit_vnd": int(item["limit_vnd"])}
                     for category_id, item in submitted_by_id.items()],
                )
            elif action != "dismissed":
                raise ValueError("Lựa chọn cho đề xuất chia lại ngân sách không hợp lệ.")
        else:
            raise ValueError("Loại thông báo không được hỗ trợ.")
        return NotificationService.resolve_event(user_id, event_id, action)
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
        budget_percent = int(data.get("monthly_budget_percent", 70))
        if not 0 <= budget_percent <= 100:
            raise ValueError("Tỷ lệ ngân sách tháng phải nằm trong khoảng 0 đến 100%.")
        if income < 2:
            raise ValueError("Thu nhập tháng phải lớn hơn 1 VND.")
        categories = get_categories("expense")
        category_names = [item["name"] for item in categories]
        lifestyle_description = str(data.get("lifestyle_description", ""))
        prompt_income, prompt_fixed_expenses = _parse_budget_prompt_facts(lifestyle_description)
        savings_target = _parse_savings_target(lifestyle_description)
        if prompt_income is not None:
            income = prompt_income
        fixed_monthly_expenses = list(data.get("fixed_monthly_expenses", []))
        if prompt_fixed_expenses:
            fixed_monthly_expenses = prompt_fixed_expenses
        percentage_request = _parse_percentage_category_allocation(
            lifestyle_description, category_names
        )
        if percentage_request is not None:
            allocations = _make_percentage_budget_allocations(
                income,
                budget_percent,
                lifestyle_description,
                category_names,
                percentage_request,
            )
            allocated = sum(item["amount_vnd"] for item in allocations)
            percentage, category, basis = percentage_request
            return {
                "monthly_net_income_vnd": income,
                "spending_cap_vnd": income * budget_percent // 100,
                "allocated_vnd": allocated,
                "planned_saving_vnd": income - allocated,
                "allocations": allocations,
                "explanation": (
                    f"Đã dành {percentage}% ngân sách chi tiêu tháng cho {category}; "
                    "AI đã phân bổ phần ngân sách còn lại cho các danh mục khác."
                ),
            }
        equal_split, excluded_categories, only_category = _parse_budget_generation_preferences(
            lifestyle_description, category_names
        )
        normalized_description = _normalize_command_text(lifestyle_description)
        has_exclusion_marker = _has_equal_split_exclusion_marker(normalized_description)
        equal_distribution_exclusions = _parse_equal_budget_distribution(
            lifestyle_description, category_names
        )
        if equal_split and has_exclusion_marker and equal_distribution_exclusions is None:
            return {
                "clarification": (
                    "Bạn muốn bỏ qua danh mục nào vì không sử dụng? Vui lòng chọn danh mục đó "
                    "để tôi chia đều ngân sách cho các mục còn lại."
                )
            }
        if equal_split and equal_distribution_exclusions:
            excluded_categories |= equal_distribution_exclusions
        eligible_categories = [
            category for category in category_names
            if category not in excluded_categories
        ]
        if not eligible_categories:
            raise ValueError("Tất cả danh mục đều bị loại trừ; hãy giữ lại ít nhất một mục để phân bổ.")

        weights: dict[str, int] = {}
        rationales: dict[str, str] = {}
        if only_category:
            # “Chỉ dành tiền cho Mua sắm” is an exclusive allocation request.
            weights = {only_category: 1}
            rationales = {only_category: f"Toàn bộ trần chi tiêu được dành cho {only_category} theo yêu cầu."}
            explanation = f"Chỉ phân bổ ngân sách cho {only_category}; các danh mục còn lại được đặt 0đ."
        elif equal_split:
            # “Chia đều” is a precise arithmetic rule; AI should not turn it into
            # approximate priorities or give excluded categories a minimum share.
            weights = {category: 1 for category in eligible_categories}
            rationales = {
                category: "Được chia đều theo yêu cầu của bạn."
                for category in eligible_categories
            }
            explanation = "Phân bổ đều cho các danh mục được giữ lại sau khi loại trừ mục không phát sinh chi tiêu."
        else:
            proposal = propose_category_budget(
                income,
                lifestyle_description,
                fixed_monthly_expenses,
                eligible_categories,
                budget_percent,
            )
            allowed = set(eligible_categories)
            for item in proposal.allocations:
                if item.category not in allowed or item.category in weights:
                    raise ValueError("AI trả về danh mục không hợp lệ hoặc bị lặp.")
                weights[item.category] = item.priority_weight
                rationales[item.category] = item.rationale

            # Keep a baseline only for eligible categories omitted by the model.
            for category in eligible_categories:
                weights.setdefault(category, 1)
                rationales.setdefault(category, "Mức phân bổ cơ bản cho danh mục này.")
            explanation = proposal.explanation

        spending_cap = income * budget_percent // 100
        if savings_target is not None:
            if savings_target >= income:
                raise ValueError("Mục tiêu tiết kiệm phải nhỏ hơn thu nhập tháng.")
            spending_cap = income - savings_target
        total_weight = sum(weights.values())
        fixed_by_category: dict[str, int] = {}
        for item in fixed_monthly_expenses:
            category = item.get("category")
            amount = int(item.get("amount_vnd", 0))
            if category in category_names and amount > 0:
                fixed_by_category[category] = fixed_by_category.get(category, 0) + amount
        fixed_total = sum(fixed_by_category.values())
        if fixed_total > spending_cap:
            return {
                "invalid_instruction": True,
                "message": "Tổng khoản chi cố định vượt trần ngân sách tháng. Hãy tăng tỷ lệ ngân sách hoặc điều chỉnh các khoản chi.",
            }
        if only_category:
            amounts = {only_category: spending_cap}
        elif equal_split:
            if fixed_by_category:
                split_categories = [
                    category for category in eligible_categories
                    if category not in fixed_by_category
                ]
                amounts = dict(fixed_by_category)
                remainder_amount = spending_cap - fixed_total
                if split_categories:
                    equal_amount, remainder = divmod(remainder_amount, len(split_categories))
                    amounts.update({
                        category: equal_amount + (1 if index < remainder else 0)
                        for index, category in enumerate(split_categories)
                    })
            else:
                equal_amount, remainder = divmod(spending_cap, len(eligible_categories))
                amounts = {
                    category: equal_amount + (1 if index < remainder else 0)
                    for index, category in enumerate(eligible_categories)
                }
        else:
            amounts = dict(fixed_by_category)
            variable_categories = [
                category for category in eligible_categories
                if category not in fixed_by_category
            ]
            remainder = spending_cap - fixed_total
            variable_weight = sum(weights[category] for category in variable_categories)
            if variable_categories and variable_weight:
                for category in variable_categories:
                    amounts[category] = remainder * weights[category] // variable_weight
                amounts[max(variable_categories, key=lambda name: weights[name])] += (
                    remainder - sum(amounts.get(category, 0) for category in variable_categories)
                )
            elif fixed_by_category:
                amounts[next(iter(fixed_by_category))] += remainder
            else:
                amounts = {
                    category: spending_cap * weights[category] // total_weight
                    for category in eligible_categories
                }
                rounding = spending_cap - sum(amounts.values())
                amounts[max(eligible_categories, key=lambda name: weights[name])] += rounding

        allocations = []
        for category in category_names:
            if category in excluded_categories:
                allocations.append({
                    "category": category,
                    "amount_vnd": 0,
                    "rationale": (
                        f"Bạn chỉ dành ngân sách cho {only_category}."
                        if only_category
                        else "Bạn cho biết không phát sinh chi tiêu cho danh mục này."
                    ),
                })
            else:
                allocations.append({
                    "category": category,
                    "amount_vnd": amounts[category],
                    "rationale": rationales[category],
                })
        allocated = sum(item["amount_vnd"] for item in allocations)
        # Spend any weighted-allocation rounding remainder on the highest priority.
        if allocations and not equal_split and not only_category and not fixed_by_category:
            priority_category = max(eligible_categories, key=lambda name: weights[name])
            next(item for item in allocations if item["category"] == priority_category)["amount_vnd"] += spending_cap - allocated
        allocated = sum(item["amount_vnd"] for item in allocations)
        if savings_target is not None:
            savings_text = f"{savings_target:,}".replace(",", ".")
            cap_text = f"{spending_cap:,}".replace(",", ".")
            explanation = (
                f"Giữ lại chính xác {savings_text} đ cho mục tiêu tiết kiệm; "
                f"phân bổ tối đa {cap_text} đ cho chi tiêu. {explanation}"
            )
        return {
            "monthly_net_income_vnd": income,
            "spending_cap_vnd": spending_cap,
            "monthly_budget_percent": budget_percent,
            "savings_target_vnd": savings_target,
            "allocated_vnd": allocated,
            "planned_saving_vnd": income - allocated,
            "allocations": allocations,
            "explanation": explanation,
        }
    if command == "budget.plan.adjust":
        income = int(data["monthly_net_income_vnd"])
        budget_percent = int(data.get("monthly_budget_percent", 70))
        if not 0 <= budget_percent <= 100:
            raise ValueError("Tỷ lệ ngân sách tháng phải nằm trong khoảng 0 đến 100%.")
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
        original_instruction = str(data.get("instruction", "")).strip()
        clarification_answer = str(data.get("clarification_answer", "")).strip()
        instruction = original_instruction
        if clarification_answer:
            instruction = f"{original_instruction}\nNgười dùng làm rõ: {clarification_answer}"
        savings_target = _parse_savings_target(original_instruction)
        if savings_target is not None and savings_target >= income:
            raise ValueError("Mục tiêu tiết kiệm phải nhỏ hơn thu nhập tháng.")
        percentage_request = _parse_percentage_category_allocation(
            instruction, category_names
        )
        if percentage_request is not None:
            allocations = _make_percentage_budget_allocations(
                income, budget_percent, instruction, category_names, percentage_request
            )
            allocated = sum(item["amount_vnd"] for item in allocations)
            percentage, category, basis = percentage_request
            return {
                "monthly_net_income_vnd": income,
                "spending_cap_vnd": income * budget_percent // 100,
                "allocated_vnd": allocated,
                "planned_saving_vnd": income - allocated,
                "allocations": allocations,
                "adjustment_summary": (
                    f"Đã đặt {percentage}% ngân sách chi tiêu tháng cho {category} và chia phần "
                    "ngân sách còn lại cho các mục khác."
                ),
            }
        equal_distribution_exclusions = _parse_equal_budget_distribution(
            instruction, category_names
        )
        normalized_instruction = _normalize_command_text(instruction)
        equal_phrases = ("chia deu", "phan bo deu", "chia dong deu", "chia bang nhau", "phan chia deu")
        has_equal_request = any(phrase in normalized_instruction for phrase in equal_phrases)
        has_exclusion_marker = _has_equal_split_exclusion_marker(normalized_instruction)
        if has_equal_request and has_exclusion_marker and equal_distribution_exclusions is None:
            return {
                "clarification": (
                    "Bạn muốn bỏ qua danh mục nào vì không sử dụng? Vui lòng chọn danh mục đó "
                    "để tôi chia đều ngân sách cho các mục còn lại."
                )
            }

        _, excluded_categories, only_category = _parse_budget_generation_preferences(
            instruction, category_names
        )
        excluded_categories |= _parse_explicit_no_spend_categories(
            instruction, category_names
        )
        total_to_distribute = sum(item["amount_vnd"] for item in current.values())
        _, fixed_expenses_from_prompt = _parse_budget_prompt_facts(original_instruction)
        fixed_by_category: dict[str, int] = {}
        for expense in fixed_expenses_from_prompt:
            category = expense["category"]
            if category in allowed:
                fixed_by_category[category] = (
                    fixed_by_category.get(category, 0) + int(expense["amount_vnd"])
                )
        handled_reallocation = False
        if only_category:
            for name in category_names:
                if name not in current:
                    current[name] = {"category": name, "amount_vnd": 0, "rationale": ""}
                current[name]["amount_vnd"] = total_to_distribute if name == only_category else 0
                current[name]["rationale"] = (
                    f"Toàn bộ hạn mức được dành cho {only_category}." if name == only_category
                    else f"Bạn chỉ dành ngân sách cho {only_category}."
                )
            operations = []
            handled_reallocation = True
            adjustment_summary = f"Đã dành toàn bộ {total_to_distribute:,} đ cho {only_category}; các mục khác về 0 đ."
        elif equal_distribution_exclusions is not None:
            eligible = [
                name for name in category_names
                if name not in equal_distribution_exclusions
                and name not in fixed_by_category
            ]
            if not eligible:
                raise ValueError("Không còn danh mục nào để chia ngân sách.")
            # Explicit fixed expenses are locked at the amounts the user gave.
            # Divide the remaining budget cap after reserving the user's fixed costs.
            spending_envelope = (
                income - savings_target if savings_target is not None
                else income * budget_percent // 100
            )
            variable_total = max(0, spending_envelope - sum(fixed_by_category.values()))
            if not fixed_by_category:
                variable_total = total_to_distribute
            base_amount, remainder = divmod(variable_total, len(eligible))
            for name in category_names:
                if name not in current:
                    current[name] = {
                        "category": name,
                        "amount_vnd": 0,
                        "rationale": "",
                    }
                if name in fixed_by_category:
                    current[name]["amount_vnd"] = fixed_by_category[name]
                    current[name]["rationale"] = "Giữ nguyên khoản chi cố định người dùng đã nêu."
                elif name in equal_distribution_exclusions:
                    current[name]["amount_vnd"] = 0
                    current[name]["rationale"] = "Đã loại khỏi phân bổ theo yêu cầu."
                else:
                    current[name]["amount_vnd"] = base_amount + (1 if remainder > 0 else 0)
                    current[name]["rationale"] = "Được chia đều theo yêu cầu của bạn."
                    remainder = max(0, remainder - 1)
            operations = []
            adjustment_summary = (
                "Đã chia đều ngân sách hiện có cho "
                f"{len(eligible)} danh mục sau khi giữ nguyên {len(fixed_by_category)} khoản cố định."
                if equal_distribution_exclusions
                else f"Đã chia đều phần còn lại cho {len(eligible)} danh mục; giữ nguyên các khoản cố định đã nêu."
            )
            handled_reallocation = True
        elif excluded_categories:
            eligible = [name for name in category_names if name not in excluded_categories]
            if not eligible:
                raise ValueError("Không còn danh mục nào để nhận phần ngân sách được phân bổ lại.")
            for name in category_names:
                if name not in current:
                    current[name] = {"category": name, "amount_vnd": 0, "rationale": ""}
            # Ask AI to rank only the categories the user still spends on;
            # arithmetic and the excluded category's zero limit stay deterministic.
            proposal = propose_category_budget(income, instruction, [], eligible, budget_percent)
            weights: dict[str, int] = {}
            rationales: dict[str, str] = {}
            for item in proposal.allocations:
                if item.category not in eligible or item.category in weights:
                    raise ValueError("AI trả về danh mục không hợp lệ hoặc bị lặp.")
                weights[item.category] = item.priority_weight
                rationales[item.category] = item.rationale
            for name in eligible:
                weights.setdefault(name, 1)
                rationales.setdefault(name, "Mức phân bổ cơ bản cho danh mục này.")
            total_weight = sum(weights.values())
            amounts = {
                name: total_to_distribute * weights[name] // total_weight
                for name in eligible
            }
            remainder = total_to_distribute - sum(amounts.values())
            priority_category = max(eligible, key=lambda name: weights[name])
            amounts[priority_category] += remainder
            for name in category_names:
                current[name]["amount_vnd"] = 0 if name in excluded_categories else amounts[name]
                current[name]["rationale"] = (
                    "Không phát sinh chi tiêu theo yêu cầu của bạn."
                    if name in excluded_categories
                    else rationales[name]
                )
            operations = []
            handled_reallocation = True
            adjustment_summary = (
                "Đã đưa " + ", ".join(sorted(excluded_categories))
                + " về 0 đ và dùng AI phân bổ lại ngân sách cho các mục còn lại theo mức độ cần thiết."
            )
        else:
            compound_result = _parse_compound_budget_adjustments(
                instruction, category_names, current
            )
            if compound_result is not None:
                compound_operations, compound_clarification = compound_result
                if compound_clarification:
                    return {"clarification": compound_clarification}
                direct_operation = None
            else:
                compound_operations = []
                direct_operation = _parse_direct_budget_adjustment(instruction, category_names)
            mentioned_categories = {
                name for name in category_names
                if _normalize_command_text(name) in normalized_instruction
            }
            lifestyle_cues = ("thuong ", "hay ", "can ", "uu tien ", "phan lon ", "muon danh ")
            is_lifestyle_replan = (
                compound_result is None
                and direct_operation is None
                and len(mentioned_categories) >= 2
                and any(cue in normalized_instruction for cue in lifestyle_cues)
                and not _parse_amount_from_question(instruction)
            )
            if is_lifestyle_replan:
                proposal = propose_category_budget(
                    income, instruction, [], category_names, budget_percent
                )
                # This is a separate request from plan generation, so these
                # accumulators must be initialized in the adjustment branch too.
                weights: dict[str, int] = {}
                rationales: dict[str, str] = {}
                for item in proposal.allocations:
                    if item.category not in allowed or item.category in weights:
                        raise ValueError("AI trả về danh mục không hợp lệ hoặc bị lặp.")
                    weights[item.category] = item.priority_weight
                    rationales[item.category] = item.rationale
                for name in category_names:
                    weights.setdefault(name, 1)
                    rationales.setdefault(name, "Mức phân bổ cơ bản cho danh mục này.")
                spending_cap = income * budget_percent // 100
                total_weight = sum(weights.values())
                amounts = {name: spending_cap * weights[name] // total_weight for name in category_names}
                remainder = spending_cap - sum(amounts.values())
                amounts[max(category_names, key=lambda name: weights[name])] += remainder
                for name in category_names:
                    current[name] = {
                        "category": name,
                        "amount_vnd": amounts[name],
                        "rationale": rationales[name],
                    }
                operations = []
                handled_reallocation = True
                adjustment_summary = "Đã tạo lại phân bổ theo các ưu tiên trong mô tả; hãy kiểm tra bản xem trước."
            elif compound_result is not None:
                operations = compound_operations
            elif direct_operation:
                operations = [direct_operation]
            else:
                missing_category_question = _clarify_missing_budget_category(
                    instruction, category_names
                )
                if missing_category_question:
                    return {"clarification": missing_category_question}
                parsed = parse_budget_adjustment(instruction, current_rows, category_names)
                if parsed.clarification:
                    return {"clarification": parsed.clarification}
                operations = parsed.operations
        if not handled_reallocation and not operations:
            return {"clarification": "Mình chưa xác định được danh mục, thao tác hoặc số tiền. Bạn hãy viết rõ hơn."}

        explicit_amount = (
            _parse_amount_from_question(clarification_answer)
            or _parse_amount_from_question(original_instruction)
            if not handled_reallocation and len(operations) == 1 else None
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
        spending_cap = (
            income - savings_target if savings_target is not None
            else income * budget_percent // 100
        )
        allocated = sum(item["amount_vnd"] for item in allocations)
        if allocated > spending_cap:
            raise ValueError(
                f"Tổng hạn mức sau điều chỉnh là {allocated:,} đ, vượt trần "
                f"{budget_percent}% là {spending_cap:,} đ. Hãy giảm mục khác hoặc chọn mức thấp hơn."
            )
        return {
            "monthly_net_income_vnd": income,
            "spending_cap_vnd": spending_cap,
            "monthly_budget_percent": budget_percent,
            "savings_target_vnd": savings_target,
            "allocated_vnd": allocated,
            "planned_saving_vnd": income - allocated,
            "allocations": allocations,
            "adjustment_summary": adjustment_summary if handled_reallocation else f"Đã áp dụng {len(operations)} điều chỉnh vào bản xem trước.",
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
            int(data.get("monthly_budget_percent", 70)),
        )
    raise ValueError(f"Lệnh không được hỗ trợ: {command}")
