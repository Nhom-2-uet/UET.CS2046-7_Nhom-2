"""Budget overview and existing budget/required-expense workflows."""

from datetime import date, timedelta
from html import escape
from typing import Any
import unicodedata

import pandas as pd
import plotly.express as px
import streamlit as st

from finance_app.frontend.api_client import request
from finance_app.frontend.user_state import get_user_id
from finance_app.services.analytics.budget_service import BudgetService
from finance_app.services.analytics.finance_service import FinanceService
from finance_app.frontend.components.design_system import (
    render_empty_state,
    render_error_state,
    render_page_header,
    section_container,
)
from finance_app.frontend.utils.formatting import format_date, format_vnd


EXPENSE_STATUS_LABELS = {
    "unpaid": "Chưa thanh toán",
    "paid": "Đã thanh toán",
    "cancelled": "Đã hủy",
}

_BUDGET_STYLES = """
<style>
.budget-period-note { color: #8491a3; font-size: .88rem; margin: -.2rem 0 1rem; }
.budget-section-title { margin: 1.55rem 0 .18rem; color: #202938; font-size: 1.1rem; font-weight: 700; }
.budget-section-caption { margin: 0 0 .8rem; color: #8491a3; font-size: .86rem; }
.budget-status { display: inline-block; border-radius: 999px; padding: .22rem .65rem; font-size: .77rem; font-weight: 650; }
.budget-status-ok { background: #e8f7ef; color: #168451; }
.budget-status-warning { background: #fff3e4; color: #bd6900; }
.budget-status-danger { background: #fff0ef; color: #cf3e37; }
.budget-status-neutral { background: #eef2f7; color: #64748b; }
.budget-expense-total { color: #d96516; background: #fff3e6; border-radius: 999px; padding: .3rem .7rem; font-size: .8rem; font-weight: 700; text-align: center; }
.budget-fixed-caption { max-width: 58rem; margin: -.25rem 0 1rem; color: #64748b; font-size: .86rem; line-height: 1.55; }
[class*="st-key-budget-fixed-expense-"] { min-height: 4.8rem; }
.budget-category-heading { display: flex; align-items: center; gap: .55rem; min-height: 2rem; margin-bottom: .35rem; color: #202938; font-size: 1rem; font-weight: 720; overflow-wrap: anywhere; }
.budget-category-icon { display: grid; flex: 0 0 2rem; width: 2rem; height: 2rem; place-items: center; border-radius: .65rem; background: #eef5ff; color: #3984e8; }
[class*="st-key-budget-category-card-"] { min-height: 15rem; }
[data-testid="stMetricLabel"] p { color: #8491a3; font-size: .82rem; font-weight: 600; }
[data-testid="stMetricValue"] { color: #202938; font-size: clamp(1.2rem, 2vw, 1.65rem); }
@media (max-width: 700px) {
    .budget-section-title { margin-top: 1.15rem; }
    [data-testid="stMetricValue"] { font-size: 1.15rem; }
}
</style>
"""


def _month_shift(value: date, offset: int) -> date:
    month_index = value.year * 12 + value.month - 1 + offset
    year, month_index = divmod(month_index, 12)
    return date(year, month_index + 1, 1)


def _shift_selected_month(offset: int) -> None:
    selected = st.session_state.get("budget_month", date.today().replace(day=1))
    st.session_state["budget_month"] = _month_shift(selected, offset)


def _toggle_settings() -> None:
    st.session_state["budget_settings_open"] = not st.session_state.get(
        "budget_settings_open", False
    )


def _amount(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= 0 else None


def _status_presentation(status: str) -> tuple[str, str, str]:
    """Map business status codes to screen labels and CSS classes."""
    return {
        "UNSET": ("Chưa thiết lập ngân sách", "budget-status-neutral", "Chưa có hạn mức tháng"),
        "EXCEEDED": ("Đã vượt ngân sách", "budget-status-danger", "Chi tiêu đã vượt hạn mức"),
        "WARNING": ("Sắp chạm hạn mức", "budget-status-warning", "Chi tiêu đang gần hạn mức"),
        "SAFE": ("Trong ngân sách", "budget-status-ok", "Chi tiêu đang trong mức cho phép"),
    }.get(status, ("Không xác định", "budget-status-neutral", ""))


def _render_settings(settings: Any) -> None:
    """Render existing monthly and daily limit settings without changing payloads."""
    current_reserve = _amount(getattr(settings, "current_reserve_vnd", 0)) or 0
    current_income = _amount(getattr(settings, "monthly_net_income_vnd", 0)) or 0
    current_budget_percent = _amount(getattr(settings, "monthly_budget_percent", 70))
    if current_budget_percent is None:
        current_budget_percent = 70
    current_weekday = _amount(getattr(settings, "weekday_daily_limit_vnd", 0)) or 0
    current_weekend = _amount(getattr(settings, "weekend_daily_limit_vnd", 0)) or 0
    current_payday = getattr(settings, "payday", None)

    with st.expander(
        "Thiết lập tiền hiện có",
        expanded=st.session_state.get("budget_settings_open", False),
    ):
        st.caption("Tiền dự trữ là số dư bạn đang có. Ngân sách tháng chỉ được trích từ thu nhập hàng tháng theo tỷ lệ bạn chọn (mặc định 70%).")
        with st.form("monthly_budget_settings_form"):
            reserve = st.number_input(
                "Dự trữ tiền hiện có (VND)",
                min_value=0,
                step=100_000,
                value=current_reserve,
            )
            income = st.number_input(
                "Thu nhập hàng tháng (VND)",
                min_value=0,
                step=100_000,
                value=current_income,
            )
            budget_percent = st.number_input(
                "Tỷ lệ thu nhập dùng làm ngân sách tháng (%)",
                min_value=0,
                max_value=100,
                step=1,
                value=current_budget_percent,
                help="Ngân sách tháng = thu nhập hàng tháng × tỷ lệ này. Tiền dự trữ không được cộng vào ngân sách tháng.",
            )
            st.caption(f"Ngân sách tháng dự kiến: {format_vnd(int(income * budget_percent / 100))}")
            st.caption(f"Tổng tiền trước khi trừ các giao dịch: {format_vnd(int(reserve + income))}")
            weekday_limit = st.number_input(
                "Hạn mức ngày thường (VND · 0 = không giới hạn)",
                min_value=0,
                step=10_000,
                value=current_weekday,
            )
            weekend_limit = st.number_input(
                "Hạn mức cuối tuần (VND · 0 = không giới hạn)",
                min_value=0,
                step=10_000,
                value=current_weekend,
            )
            payday_options = [None, *range(1, 32)]
            payday = st.selectbox(
                "Ngày nhận tiền",
                payday_options,
                index=payday_options.index(current_payday)
                if current_payday in payday_options
                else 0,
                format_func=lambda value: "Chưa thiết lập" if value is None else f"Ngày {value}",
            )
            submitted = st.form_submit_button(
                "Lưu thiết lập", type="primary", use_container_width=True
            )

        if submitted:
            values = (reserve, income, weekday_limit, weekend_limit)
            if any(value < 0 for value in values):
                render_error_state("Các hạn mức phải là số tiền không âm.")
            else:
                try:
                    with st.spinner("Đang lưu thiết lập..."):
                        request(
                            "budget.save",
                            {
                                "current_reserve_vnd": int(reserve),
                                "monthly_net_income_vnd": int(income),
                                "monthly_budget_percent": int(budget_percent),
                                "weekday_daily_limit_vnd": int(weekday_limit),
                                "weekend_daily_limit_vnd": int(weekend_limit),
                                "payday": int(payday) if payday is not None else None,
                            },
                        )
                    st.session_state["budget_settings_open"] = False
                    st.success("Đã lưu dự trữ và thu nhập hàng tháng.")
                    st.rerun()
                except Exception as error:
                    render_error_state(f"Không thể lưu ngân sách: {error}")


def _category_budget_state_key(user_id: int | None, selected_month: date) -> str:
    return f"category_budget_ui:{user_id or 'anonymous'}:{selected_month:%Y-%m}"


def _category_icon(name: str) -> str:
    normalized = "".join(
        char for char in unicodedata.normalize("NFKD", name.casefold())
        if not unicodedata.combining(char)
    )
    for keywords, icon in (
        (("an uong", "thuc an", "food"), "🍜"),
        (("mua sam", "shopping", "quan ao"), "🛍️"),
        (("giai tri", "entertainment"), "🎬"),
        (("di lai", "di chuyen", "transport", "travel"), "🚌"),
        (("nha o", "rent", "tien tro"), "🏠"),
        (("hoc", "education", "sach"), "📚"),
        (("suc khoe", "health", "y te"), "💊"),
    ):
        if any(keyword in normalized for keyword in keywords):
            return icon
    return "◉"


def _render_category_budget_editor(
    name: str,
    category_id: int | None,
    selected_month: date,
    current_limit: int | None,
    editor_key: str,
    delete_key: str,
) -> None:
    """Create or update a persistent monthly category limit."""
    with section_container():
        st.markdown(f"**Thiết lập hạn mức · {escape(name)}**")
        if current_limit is not None:
            st.caption(f"Hạn mức hiện tại: {format_vnd(current_limit)}")
        with st.form(f"category_budget_form_{editor_key}"):
            limit = st.number_input(
                "Hạn mức chi tiêu (VND)",
                min_value=1,
                step=100_000,
                value=max(1, current_limit or 1),
                key=f"category_budget_input_{editor_key}",
            )
            save = st.form_submit_button("Lưu hạn mức", type="primary")
        cancel_col, delete_col = st.columns(2)
        with cancel_col:
            cancel = st.button("Hủy", key=f"category_budget_cancel_{editor_key}")
        with delete_col:
            delete = st.button(
                "Xóa hạn mức",
                key=f"category_budget_delete_{editor_key}",
                disabled=current_limit is None,
            )
        if save:
            if category_id is None:
                st.error("Không xác định được mã danh mục để lưu hạn mức.")
            else:
                try:
                    request("budget.category.save", {
                        "category_id": category_id,
                        "budget_month": selected_month,
                        "limit_vnd": int(limit),
                    })
                    st.session_state[editor_key] = None
                    st.success("Đã lưu hạn mức cho tháng này.")
                    st.rerun()
                except Exception as error:
                    st.error(f"Không lưu được hạn mức: {error}")
        if cancel:
            st.session_state[editor_key] = None
            st.rerun()
        if delete:
            st.session_state[delete_key] = name
            st.rerun()


def _render_category_budget_confirmation(
    name: str,
    category_id: int,
    selected_month: date,
    editor_key: str,
    delete_key: str,
) -> None:
    st.warning(f"Xóa hạn mức tháng này của danh mục **{name}**?")
    confirm_col, cancel_col = st.columns(2)
    with confirm_col:
        confirmed = st.button(
            "Xác nhận xóa", type="primary", key=f"{delete_key}_confirm"
        )
    with cancel_col:
        cancelled = st.button("Hủy", key=f"{delete_key}_cancel")
    if confirmed:
        try:
            deleted = request("budget.category.delete", {
                "category_id": category_id,
                "budget_month": selected_month,
            })
            if not deleted:
                st.error("Không tìm thấy hạn mức để xóa.")
            else:
                st.session_state[delete_key] = None
                st.session_state[editor_key] = None
                st.success("Đã xóa hạn mức.")
                st.rerun()
        except Exception as error:
            st.error(f"Không xóa được hạn mức: {error}")
    if cancelled:
        st.session_state[delete_key] = None
        st.rerun()


def _render_required_expenses(all_expenses: list[Any]) -> None:
    st.markdown(
        '<div class="budget-section-title">Khoản chi cố định</div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="budget-fixed-caption">Các khoản cần thanh toán hoặc nghĩa vụ tài chính đã lên kế hoạch, ví dụ tiền trọ, học phí và khoản định kỳ.</div>',
        unsafe_allow_html=True,
    )

    expense_summary = BudgetService.analyze_required_expenses(all_expenses)
    valid_expenses = expense_summary["valid_expenses"]
    if expense_summary["invalid_count"]:
        st.warning("Một số khoản chi bị ẩn vì dữ liệu trạng thái không hợp lệ hoặc còn thiếu.")
    unpaid_total = expense_summary["unpaid_total"]
    header, total_col, expand_col = st.columns([4, 1.5, 1])
    with header:
        st.markdown("**🗓️  Khoản chi cố định**")
    with total_col:
        st.markdown(
            f'<div class="budget-expense-total">Chưa thanh toán: {format_vnd(unpaid_total)}</div>',
            unsafe_allow_html=True,
        )
    with expand_col:
        add_open = st.button("＋ Thêm khoản chi", key="required_expense_add_open")

    if add_open:
        st.session_state["required_expense_create_open"] = not st.session_state.get(
            "required_expense_create_open", False
        )
    if st.session_state.get("required_expense_create_open", False):
        with section_container():
            st.markdown("**Thêm khoản chi**")
            with st.form("required_expense_create_form", clear_on_submit=True):
                name = st.text_input("Tên khoản chi", max_chars=150)
                amount = st.number_input("Số tiền (VND)", min_value=1, step=10_000)
                due_date = st.date_input("Ngày đến hạn", value=date.today())
                add = st.form_submit_button("Tạo khoản chi", type="primary")
            if add:
                if not name.strip() or amount <= 0:
                    render_error_state("Vui lòng nhập tên khoản chi và số tiền lớn hơn 0.")
                else:
                    try:
                        with st.spinner("Đang thêm khoản chi..."):
                            request(
                                "expense.create",
                                {"name": name.strip(), "amount_vnd": int(amount), "due_date": due_date},
                            )
                        st.session_state["required_expense_create_open"] = False
                        st.success("Đã thêm khoản chi bắt buộc.")
                        st.rerun()
                    except Exception as error:
                        render_error_state(f"Không thể thêm khoản chi: {error}")

    if not valid_expenses:
        render_empty_state("Chưa có khoản chi bắt buộc.")
        return

    status_filter = st.selectbox(
        "Trạng thái khoản chi",
        ["Tất cả", *EXPENSE_STATUS_LABELS.values()],
        label_visibility="collapsed",
        key="required_expense_status_filter",
    )
    status_by_label = {label: status for status, label in EXPENSE_STATUS_LABELS.items()}
    visible_expenses = [
        item
        for item in valid_expenses
        if status_filter == "Tất cả" or item.status == status_by_label[status_filter]
    ]
    if not visible_expenses:
        render_empty_state("Không có khoản chi phù hợp với trạng thái đã chọn.")
        return

    ordered_expenses = BudgetService.order_required_expenses(visible_expenses)
    expense_columns = st.columns(2, gap="medium")
    for index, item in enumerate(ordered_expenses):
        due_date = getattr(item, "due_date", None)
        due_label = format_date(due_date) if isinstance(due_date, date) else "Chưa có ngày"
        amount = _amount(getattr(item, "amount_vnd", None))
        amount_label = format_vnd(amount) if amount is not None else "Số tiền chưa rõ"
        name = escape(str(getattr(item, "name", "Khoản chi")))
        status = item.status
        expense_id = getattr(item, "expense_id", index)
        with expense_columns[index % 2], st.container(
            key=f"budget-fixed-expense-{expense_id}"
        ), st.expander(
            f"📅  {name}  ·  {amount_label}  ·  {EXPENSE_STATUS_LABELS[status]}"
        ):
            detail_cols = st.columns([1, 1, 1.5])
            detail_cols[0].caption("Ngày đến hạn")
            detail_cols[0].write(due_label)
            detail_cols[1].caption("Số tiền")
            detail_cols[1].write(amount_label)
            detail_cols[2].caption("Trạng thái")
            detail_cols[2].write(EXPENSE_STATUS_LABELS[status])
            paid_transaction_id = getattr(item, "paid_transaction_id", None)
            if paid_transaction_id:
                st.caption(f"Đã liên kết với giao dịch #{paid_transaction_id}.")
            if status != "unpaid":
                st.caption("Chỉ khoản chưa thanh toán mới có thể chỉnh sửa hoặc xóa.")
                continue

            edit_col, delete_col = st.columns([2, 1])
            with edit_col:
                with st.form(f"expense_edit_{item.expense_id}"):
                    edit_name = st.text_input(
                        "Tên khoản chi", value=getattr(item, "name", ""),
                        key=f"expense_name_{item.expense_id}",
                    )
                    edit_amount = st.number_input(
                        "Số tiền (VND)", min_value=1,
                        value=max(1, amount or 1), step=10_000,
                        key=f"expense_amount_{item.expense_id}",
                    )
                    edit_due = st.date_input(
                        "Ngày đến hạn", value=due_date if isinstance(due_date, date) else date.today(),
                        key=f"expense_due_{item.expense_id}",
                    )
                    save = st.form_submit_button("Lưu thay đổi")
                if save:
                    if not edit_name.strip() or edit_amount <= 0:
                        render_error_state("Vui lòng nhập tên khoản chi và số tiền lớn hơn 0.")
                    else:
                        try:
                            updated = request(
                                "expense.update",
                                {
                                    "expense_id": item.expense_id,
                                    "name": edit_name.strip(),
                                    "amount_vnd": int(edit_amount),
                                    "due_date": edit_due,
                                },
                            )
                            if updated is None:
                                render_error_state("Khoản chi không còn ở trạng thái có thể sửa.")
                            else:
                                st.success("Đã cập nhật khoản chi.")
                                st.rerun()
                        except Exception as error:
                            render_error_state(f"Không thể cập nhật khoản chi: {error}")
            with delete_col:
                if st.button(
                    "Xóa khoản chi",
                    key=f"expense_delete_{item.expense_id}",
                    type="secondary",
                    use_container_width=True,
                ):
                    try:
                        deleted = request("expense.delete", {"expense_id": item.expense_id})
                        if deleted:
                            st.success("Đã xóa khoản chi.")
                            st.rerun()
                        else:
                            render_error_state("Chỉ có thể xóa khoản chi chưa thanh toán.")
                    except Exception as error:
                        render_error_state(f"Không thể xóa khoản chi: {error}")


def render_budget() -> None:
    st.markdown(_BUDGET_STYLES, unsafe_allow_html=True)

    if "budget_month" not in st.session_state:
        st.session_state["budget_month"] = date.today().replace(day=1)
    if "budget_settings_open" not in st.session_state:
        st.session_state["budget_settings_open"] = False

    heading, controls = st.columns([2.2, 1.8])
    with heading:
        render_page_header(
            "Ngân sách",
            "Theo dõi chi tiêu và lên kế hoạch tài chính theo tháng.",
        )
    with controls:
        previous_col, month_col, next_col = st.columns([1, 3, 1])
        previous_col.button("‹", help="Tháng trước", on_click=_shift_selected_month, args=(-1,))
        now = date.today().replace(day=1)
        month_options = [_month_shift(now, offset) for offset in range(-24, 13)]
        selected_month = month_col.selectbox(
            "Tháng",
            month_options,
            key="budget_month",
            format_func=lambda value: f"Tháng {value.month:02d}/{value.year}",
            label_visibility="collapsed",
        )
        next_col.button("›", help="Tháng tiếp theo", on_click=_shift_selected_month, args=(1,))
        st.button(
            "⚙  Thiết lập ngân sách",
            on_click=_toggle_settings,
            type="primary",
            use_container_width=True,
        )

    period_start = selected_month
    period_end = _month_shift(selected_month, 1) - timedelta(days=1)
    st.markdown(
        f'<div class="budget-period-note">Tổng hợp giao dịch từ {format_date(period_start)} đến {format_date(period_end)}</div>',
        unsafe_allow_html=True,
    )

    errors: dict[str, Exception] = {}
    settings = None
    all_expenses: list[Any] = []
    transactions: list[Any] = []
    categories: list[Any] = []
    category_budgets: list[Any] = []
    with st.spinner("Đang tải dữ liệu ngân sách..."):
        try:
            settings = request("budget.get")
        except Exception as error:
            errors["settings"] = error
        try:
            all_expenses = request("expense.list") or []
            if not isinstance(all_expenses, list):
                all_expenses = []
                raise TypeError("API expense.list không trả về danh sách.")
        except Exception as error:
            errors["expenses"] = error
        try:
            transactions = request(
                "transaction.list",
                {"start_date": period_start, "end_date": period_end},
            ) or []
            if not isinstance(transactions, list):
                transactions = []
                raise TypeError("API transaction.list không trả về danh sách.")
        except Exception as error:
            errors["transactions"] = error
        try:
            categories = request("transaction.categories", {"transaction_type": "expense"}) or []
            if not isinstance(categories, list):
                categories = []
                raise TypeError("API transaction.categories không trả về danh sách.")
        except Exception as error:
            errors["categories"] = error
        try:
            category_budgets = request(
                "budget.category.list", {"budget_month": selected_month}
            ) or []
            if not isinstance(category_budgets, list):
                category_budgets = []
                raise TypeError("API budget.category.list không trả về danh sách.")
        except Exception as error:
            errors["category_budgets"] = error

    notification_sources: dict[str, Any] = {
        "user_id": get_user_id(),
        "month": selected_month,
        "errors": {
            source: error
            for source, error in errors.items()
            if source in {"transactions", "settings", "category_budgets"}
        },
    }
    if "transactions" not in errors:
        notification_sources["transactions"] = transactions
    if "settings" not in errors:
        notification_sources["settings"] = settings
    if "category_budgets" not in errors:
        notification_sources["category_budgets"] = category_budgets
    st.session_state["_notification_run_sources"] = notification_sources

    if "settings" in errors:
        render_error_state(f"Không tải được thiết lập ngân sách: {errors['settings']}")
    if "transactions" in errors:
        render_error_state(f"Không tải được giao dịch tháng này: {errors['transactions']}")
    if "expenses" in errors:
        render_error_state(f"Không tải được khoản chi bắt buộc: {errors['expenses']}")
    if "categories" in errors:
        st.caption(f"Không tải được danh mục chi tiêu: {errors['categories']}")
    if "category_budgets" in errors:
        render_error_state(f"Không tải được hạn mức theo danh mục: {errors['category_budgets']}")

    if "settings" not in errors:
        _render_settings(settings)

    transaction_summary = BudgetService.normalize_expense_transactions(transactions)
    monthly_spending = transaction_summary["total_expense"]
    recorded_income = sum(
        _amount(getattr(item, "amount_vnd", 0)) or 0
        for item in transactions
        if getattr(item, "transaction_type", None) == "income"
    )
    expense_rows = transaction_summary["expense_rows"]
    skipped_transactions = transaction_summary["skipped"]
    if skipped_transactions and "transactions" not in errors:
        st.warning(
            f"Đã bỏ qua {skipped_transactions} giao dịch chi thiếu ngày, loại hoặc số tiền hợp lệ."
        )
    raw_budget = _amount(getattr(settings, "monthly_budget_vnd", None)) if settings else None
    configured_budget = raw_budget if raw_budget and raw_budget > 0 else None
    monthly_limit = BudgetService.evaluate_monthly_limit(configured_budget, monthly_spending)
    remaining = monthly_limit["remaining"]
    usage = monthly_limit["usage"]
    if "settings" in errors:
        status_label, status_class, status_message = (
            "Không tải được thiết lập", "budget-status-neutral", ""
        )
    elif "transactions" in errors:
        status_label, status_class, status_message = (
            "Không tải được giao dịch", "budget-status-neutral", ""
        )
    else:
        status_label, status_class, status_message = _status_presentation(monthly_limit["status"])

    st.markdown(
        '<div class="budget-section-title">Tổng quan ngân sách tháng</div>',
        unsafe_allow_html=True,
    )
    if "settings" in errors:
        st.info("Chưa thể xác định trạng thái ngân sách vì không tải được thiết lập.")
    elif configured_budget is None:
        st.info("Chưa thiết lập ngân sách tháng. Mở phần thiết lập để nhập hạn mức của bạn.")
    overview_col, chart_col = st.columns([1.1, 1])
    with overview_col:
        with section_container():
            st.markdown("**▣  Tình hình ngân sách**")
            st.markdown(
                f'<span class="budget-status {status_class}">{status_label}</span>',
                unsafe_allow_html=True,
            )
            reserve = _amount(getattr(settings, "current_reserve_vnd", 0)) or 0
            income = _amount(getattr(settings, "monthly_net_income_vnd", 0)) or 0
            wallet_total = max(
                0,
                reserve + income
                - (_amount(getattr(settings, "wallet_deduction_vnd", 0)) or 0)
                + recorded_income
                - monthly_spending,
            )
            savings_available = max(0, wallet_total - (configured_budget or 0))
            metrics = st.columns(3)
            metrics[0].metric(
                "Ngân sách tháng",
                (
                    format_vnd(configured_budget)
                    if configured_budget is not None
                    else "Lỗi tải" if "settings" in errors else "Chưa đặt"
                ),
            )
            metrics[1].metric(
                "Đã chi",
                format_vnd(monthly_spending) if "transactions" not in errors else "—",
            )
            metrics[2].metric(
                "Còn lại",
                format_vnd(remaining)
                if remaining is not None and "transactions" not in errors
                else "—",
            )
            extra_metrics = st.columns(2)
            extra_metrics[0].metric(
                "Tổng tiền trong ví",
                format_vnd(wallet_total) if "transactions" not in errors else "—",
            )
            extra_metrics[1].metric(
                "Tiền dành cho tiết kiệm",
                format_vnd(savings_available) if "transactions" not in errors else "—",
            )
            st.caption(
                "Số dư ví đã cộng thu nhập giao dịch và trừ chi tiêu trong tháng. "
                "Tiền tiết kiệm khả dụng = số dư ví − ngân sách tháng; không hiển thị số âm."
            )
            if configured_budget is not None and "transactions" not in errors:
                progress = min(max(usage or 0, 0), 1)
                st.progress(progress, text=f"Đã sử dụng {usage * 100:.1f}%")
            if "transactions" in errors:
                st.caption("Chưa thể tính tỷ lệ sử dụng vì không tải được giao dịch.")
            else:
                st.caption(status_message)

            today = date.today()
            if settings and "transactions" not in errors and selected_month == today.replace(day=1):
                today_limit = BudgetService.daily_limit_for_date(settings, today)
                today_spending = BudgetService.sum_for_date(expense_rows, today)
                if today_limit > 0:
                    daily_limit = BudgetService.evaluate_daily_limit(today_limit, today_spending)
                    st.caption(
                        f"Hôm nay: {format_vnd(today_spending)} / {format_vnd(today_limit)}"
                    )
                    st.progress(min(daily_limit["usage_percentage"] / 100, 1.0))
                    if daily_limit["status"] == "EXCEEDED":
                        st.warning("Chi tiêu hôm nay đã chạm hoặc vượt hạn mức.")
                    elif daily_limit["status"] == "WARNING":
                        st.warning("Chi tiêu hôm nay đang gần hạn mức.")
                else:
                    st.caption("Chưa đặt hạn mức chi tiêu ngày cho hôm nay.")

    with chart_col:
        with section_container():
            st.markdown("**▥  Chi tiêu theo thời gian**")
            if "transactions" in errors:
                render_empty_state("Biểu đồ chưa khả dụng do không tải được giao dịch.")
            elif not expense_rows:
                render_empty_state("Chưa có giao dịch chi tiêu trong tháng đã chọn.")
            else:
                daily = pd.DataFrame(FinanceService.daily_expense_totals(expense_rows))
                chart = px.bar(
                    daily,
                    x="date",
                    y="amount",
                    labels={"date": "Ngày", "amount": "Chi tiêu (VND)"},
                    color_discrete_sequence=["#3984E8"],
                )
                chart.update_layout(
                    height=275,
                    margin=dict(l=8, r=8, t=12, b=8),
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    showlegend=False,
                    font=dict(color="#64748b"),
                )
                chart.update_xaxes(showgrid=False, title=None)
                chart.update_yaxes(gridcolor="#e8edf4", zeroline=False)
                st.plotly_chart(chart, use_container_width=True, config={"displayModeBar": False})

    if "expenses" not in errors:
        _render_required_expenses(all_expenses)
    else:
        st.markdown(
            '<div class="budget-section-title">Khoản chi cố định</div>',
            unsafe_allow_html=True,
        )

    st.markdown(
        '<div class="budget-section-title">Chi tiêu theo danh mục</div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="budget-section-caption">Hạn mức theo danh mục được lưu riêng cho từng tháng trong tài khoản của bạn.</div>',
        unsafe_allow_html=True,
    )
    if "category_budgets" not in errors and "settings" not in errors:
        allocation = BudgetService.summarize_category_budget_allocation(
            configured_budget, category_budgets
        )
        if allocation["monthly_budget_vnd"] is None:
            st.info("Hãy thiết lập ngân sách tháng trước khi đặt hạn mức theo danh mục.")
        elif allocation["over_allocated_vnd"] > 0:
            st.warning(
                "Tổng hạn mức các danh mục đang vượt ngân sách tháng "
                f"{format_vnd(allocation['over_allocated_vnd'])}. Hãy giảm hoặc xóa "
                "một số hạn mức để tiếp tục phân bổ."
            )
        else:
            st.caption(
                f"Đã phân bổ {format_vnd(allocation['allocated_vnd'])} / "
                f"{format_vnd(allocation['monthly_budget_vnd'])}; "
                f"còn {format_vnd(allocation['remaining_vnd'])} để phân bổ."
            )
    category_summary = BudgetService.summarize_categories(expense_rows)
    category_totals = category_summary["category_totals"]
    known_names = {
        item.get("name")
        for item in categories
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    category_records = {
        item["name"]: item
        for item in categories
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    budgets_by_name = {
        item["name"]: item
        for item in category_budgets
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    names = sorted(known_names | set(category_totals) | set(budgets_by_name))
    state_key = _category_budget_state_key(get_user_id(), selected_month)
    editor_key = f"{state_key}:editor"
    delete_key = f"{state_key}:delete"
    st.session_state.setdefault(editor_key, None)
    st.session_state.setdefault(delete_key, None)
    unassigned_spending = category_summary["unassigned_total"]
    category_limits = {
        name: int(item["limit_vnd"])
        for name, item in budgets_by_name.items()
    }
    category_evaluations = BudgetService.evaluate_category_limits(category_totals, category_limits)
    if "transactions" in errors:
        render_empty_state("Không thể hiển thị chi tiêu theo danh mục vì API giao dịch đang lỗi.")
    elif not names:
        render_empty_state("Chưa có danh mục chi tiêu hoặc giao dịch trong tháng này.")
    else:
        if unassigned_spending:
            st.caption(
                f"{format_vnd(unassigned_spending)} giao dịch thiếu tên danh mục nên không được gộp vào các mục bên dưới."
            )
        category_columns = st.columns(2)
        for index, name in enumerate(names):
            spent = category_totals.get(name, 0)
            stored_budget = budgets_by_name.get(name)
            limit = int(stored_budget["limit_vnd"]) if stored_budget else None
            category_record = category_records.get(name) or stored_budget or {}
            category_id = category_record.get("category_id")
            evaluation = category_evaluations.get(name)
            usage = evaluation["usage"] if evaluation else None
            remaining = evaluation["remaining"] if evaluation else None
            progress = evaluation["progress"] if evaluation else 0.0
            share = category_summary["shares"].get(name, 0)
            category_editor_key = f"{editor_key}:{index}"
            category_delete_key = f"{delete_key}:{index}"
            with category_columns[index % 2]:
                with st.container(border=True, key=f"budget-category-card-{index}"):
                    st.markdown(
                        f'<div class="budget-category-heading"><span class="budget-category-icon">{_category_icon(name)}</span><span>{escape(name)}</span></div>',
                        unsafe_allow_html=True,
                    )
                    if limit is None or limit <= 0 or evaluation is None:
                        st.metric("Đã chi", format_vnd(spent))
                        st.caption("Chưa thiết lập hạn mức hợp lệ")
                        st.progress(0.0, text="Chưa có hạn mức để tính tiến độ")
                    else:
                        amount_col, limit_col = st.columns(2)
                        amount_col.metric("Đã chi", format_vnd(spent))
                        limit_col.metric("Hạn mức", format_vnd(limit))
                        if remaining is not None and remaining < 0:
                            st.caption(f"Vượt hạn mức: {format_vnd(abs(remaining))}")
                        else:
                            st.caption(f"Còn lại: {format_vnd(remaining or 0)}")
                        if evaluation and evaluation["band"] == "EXCEEDED":
                            st.error(f"Đã vượt hạn mức {usage:.0%}.")
                        elif evaluation and evaluation["band"] == "WARNING":
                            st.warning(f"Sắp vượt hạn mức · đã dùng {usage:.0%}.")
                        elif evaluation and evaluation["band"] == "NEAR":
                            st.warning(f"Đang tiến gần hạn mức · đã dùng {usage:.0%}.")
                        else:
                            st.caption(f"Đã sử dụng {usage:.0%} hạn mức.")
                        st.progress(progress, text=f"{usage:.0%} đã sử dụng")
                    st.caption(f"Tỷ trọng trong chi tiêu tháng: {share:.0%}")
                    action_label = "Chỉnh sửa hạn mức" if limit is not None else "Thiết lập hạn mức"
                    if st.button(
                        action_label,
                        key=f"{category_editor_key}:open",
                        disabled=(
                            category_id is None
                            or (configured_budget is None and limit is None)
                        ),
                        help=(
                            "Hãy thiết lập ngân sách tháng trước."
                            if configured_budget is None and limit is None else None
                        ),
                    ):
                        st.session_state[editor_key] = name
                        st.session_state[delete_key] = None
                        st.rerun()
                    if st.session_state.get(editor_key) == name:
                        _render_category_budget_editor(
                            name, category_id, selected_month, limit,
                            category_editor_key, category_delete_key,
                        )
                    if st.session_state.get(category_delete_key) == name:
                        if category_id is None:
                            st.error("Không xác định được mã danh mục để xóa hạn mức.")
                        else:
                            _render_category_budget_confirmation(
                                name, int(category_id), selected_month,
                                editor_key, category_delete_key,
                            )
                    if spent == 0:
                        st.caption("Chưa phát sinh chi tiêu trong kỳ.")

    with section_container():
        st.markdown("**✨  Nhận xét ngân sách**")
        if "transactions" in errors:
            st.caption("Chưa thể phân tích vì không tải được giao dịch tháng này.")
        else:
            try:
                insight_result = request("finance.budget_insight", {
                    "month": selected_month.month,
                    "year": selected_month.year,
                })
                commentary = insight_result.get("ai_commentary")
                if commentary:
                    st.markdown(commentary)
                elif not insight_result.get("ai_commentary_available", True):
                    st.caption("Chưa tạo được nhận xét AI; bên dưới là các nhận xét theo số liệu tính sẵn.")
                for insight in insight_result.get("insights", []):
                    level = insight.get("level")
                    message = insight.get("text", "")
                    if level == "error":
                        st.error(message)
                    elif level == "warning":
                        st.warning(message)
                    elif level == "success":
                        st.success(message)
                    else:
                        st.info(message)
                draft_alerts = [
                    result["notice"]
                    for result in category_evaluations.values()
                    if result["notice"]
                ]
                for alert in draft_alerts:
                    st.warning(alert)
                if not insight_result.get("insights") and not draft_alerts:
                    st.caption("Chưa có đủ dữ liệu để đưa ra nhận xét.")
            except Exception as error:
                st.caption(f"Không tải được nhận xét ngân sách: {error}")
