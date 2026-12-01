"""Current-state budget and saving-goal notices for the Streamlit UI."""

from datetime import date, datetime, timedelta
from html import escape
import time
from typing import Any

import streamlit as st

from frontend.api_client import request
from frontend.user_state import get_display_name, get_user_id
from services.logic.analytics.notification_service import NotificationService


_CACHE_KEY = "notification_center_snapshot"
_CACHE_TTL_SECONDS = 60

_STYLES = """
<style>
.notification-item { padding:.75rem .8rem; margin:.45rem 0; border:1px solid var(--aea-border); border-left:4px solid #94a3b8; border-radius:.75rem; background:var(--aea-surface); }
.notification-item-medium { border-left-color:#e9a23b; }
.notification-item-high { border-left-color:#dc554f; }
.notification-item-title { color:var(--aea-ink); font-size:.9rem; font-weight:720; }
.notification-item-body { margin-top:.2rem; color:var(--aea-muted); font-size:.82rem; line-height:1.45; }
.notification-item-level { margin-top:.35rem; color:var(--aea-muted); font-size:.7rem; font-weight:700; letter-spacing:.04em; text-transform:uppercase; }
</style>
"""


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value:
        try:
            return date.fromisoformat(str(value)[:10])
        except (TypeError, ValueError):
            return None
    return None


def _month_bounds(month: date) -> tuple[date, date]:
    start = month.replace(day=1)
    if start.month == 12:
        next_month = date(start.year + 1, 1, 1)
    else:
        next_month = date(start.year, start.month + 1, 1)
    return start, next_month - timedelta(days=1)


def _selected_month() -> date:
    selected = st.session_state.get("budget_month", date.today().replace(day=1))
    parsed = _as_date(selected)
    return parsed.replace(day=1) if parsed else date.today().replace(day=1)


def _load_snapshot(user_id: int, month: date, *, force: bool = False) -> dict[str, Any]:
    cache = st.session_state.get(_CACHE_KEY)
    run_sources = st.session_state.get("_notification_run_sources")
    run_sources = (
        run_sources
        if isinstance(run_sources, dict)
        and run_sources.get("user_id") == user_id
        and run_sources.get("month") == month
        else {}
    )
    cache_matches = (
        isinstance(cache, dict)
        and cache.get("user_id") == user_id
        and cache.get("month") == month
        and "category_budgets" in cache
        and time.monotonic() - cache.get("loaded_at", 0) < _CACHE_TTL_SECONDS
    )
    if cache_matches and not force:
        snapshot = dict(cache)
        snapshot["errors"] = dict(cache.get("errors", {}))
        for field in ("transactions", "settings", "goals", "category_budgets"):
            if field in run_sources:
                snapshot[field] = run_sources[field]
                snapshot["errors"].pop(field, None)
            elif field in run_sources.get("errors", {}):
                snapshot[field] = None if field == "settings" else []
                snapshot["errors"][field] = str(run_sources["errors"][field])
        st.session_state[_CACHE_KEY] = snapshot
        return snapshot

    start_date, end_date = _month_bounds(month)
    snapshot: dict[str, Any] = {
        "user_id": user_id,
        "month": month,
        "loaded_at": time.monotonic(),
        "transactions": [],
        "settings": None,
        "goals": [],
        "category_budgets": [],
        "errors": {},
    }
    sources = (
        ("transactions", "transaction.list", {"start_date": start_date, "end_date": end_date}),
        ("settings", "budget.get", None),
        ("goals", "goal.list", None),
        ("category_budgets", "budget.category.list", {"budget_month": month}),
    )
    for field, command, payload in sources:
        if field in run_sources:
            snapshot[field] = run_sources[field]
            continue
        if field in run_sources.get("errors", {}):
            snapshot["errors"][field] = str(run_sources["errors"][field])
            continue
        try:
            result = request(command, payload)
            if field == "transactions":
                if not isinstance(result, list):
                    raise TypeError("API transaction.list không trả về danh sách.")
                snapshot[field] = result
            elif field in {"goals", "category_budgets"}:
                if not isinstance(result, (list, tuple)):
                    raise TypeError(f"API {command} không trả về danh sách.")
                snapshot[field] = list(result)
            else:
                snapshot[field] = result
        except Exception as error:
            snapshot["errors"][field] = str(error)

    st.session_state[_CACHE_KEY] = snapshot
    return snapshot


def _make_alerts(snapshot: dict[str, Any], month: date) -> list[dict[str, str]]:
    category_limits = {
        row.get("name"): row.get("limit_vnd")
        for row in snapshot.get("category_budgets", [])
        if isinstance(row, dict) and row.get("name")
    }
    return NotificationService.build_current_alerts(snapshot, month, category_limits)


def _open_account_page() -> None:
    """Run before widgets are recreated so changing the radio key is safe."""
    st.session_state["app_page"] = "Account"


def _open_notifications() -> None:
    st.session_state["notification_center_popover"] = True


def render_account_menu(on_logout) -> None:
    """Show account actions in the sidebar while preserving the shared logout."""
    display_name = get_display_name() or "Người dùng"
    with st.popover(
        display_name,
        icon=":material/account_circle:",
        key="account_menu_popover",
        width="stretch",
    ):
        st.caption(f"Đang đăng nhập: {display_name}")
        st.button(
            "Hồ sơ tài khoản",
            key="account_menu_profile",
            on_click=_open_account_page,
            width="stretch",
        )
        st.button(
            "Cài đặt",
            key="account_menu_settings",
            on_click=_open_account_page,
            width="stretch",
        )
        st.button(
            "Thông báo",
            key="account_menu_notifications",
            on_click=_open_notifications,
            width="stretch",
        )
        if st.button("Đăng xuất", key="account_menu_logout", type="secondary", width="stretch"):
            on_logout()


def render_notification_center() -> None:
    """Render a lazy-loaded, session-cached notification popover."""
    user_id = get_user_id()
    if user_id is None:
        return
    month = _selected_month()
    popover = st.popover(
        "Thông báo",
        icon=":material/notifications:",
        key="notification_center_popover",
        on_change="rerun",
        help="Cảnh báo từ ngân sách, danh mục và mục tiêu hiện tại",
        width="stretch",
    )
    with popover:
        if not popover.open:
            return
        st.markdown(_STYLES, unsafe_allow_html=True)
        st.markdown("#### Trung tâm thông báo")
        st.caption(f"Tổng hợp theo tháng {month:%m/%Y}. Đây là cảnh báo từ trạng thái hiện tại, không phải lịch sử thông báo.")
        if st.button("Làm mới dữ liệu", key="notification_center_refresh", width="stretch"):
            st.session_state.pop(_CACHE_KEY, None)
            st.rerun()

        with st.spinner("Đang kiểm tra dữ liệu..."):
            snapshot = _load_snapshot(user_id, month)
        alerts = _make_alerts(snapshot, month)
        if alerts:
            for index, alert in enumerate(alerts):
                st.markdown(
                    f'<div class="notification-item notification-item-{alert["tone"]}">'
                    f'<div class="notification-item-title">{escape(alert["icon"])} &nbsp; {escape(alert["title"])}</div>'
                    f'<div class="notification-item-body">{escape(alert["body"])}</div>'
                    f'<div class="notification-item-level">{escape(alert["level"])}</div></div>',
                    unsafe_allow_html=True,
                    key=f"notification_item_{index}",
                )
        elif not snapshot["errors"]:
            st.info("Hiện chưa có cảnh báo.")

        if snapshot["errors"]:
            st.warning("Không thể đánh giá một số nội dung do nguồn dữ liệu gặp lỗi:")
            for source, message in snapshot["errors"].items():
                st.caption(f"{source}: {message}")
