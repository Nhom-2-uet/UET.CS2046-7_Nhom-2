"""Current-state budget and saving-goal notices for the Streamlit UI."""

from datetime import date, datetime, timedelta
from html import escape
import time
from typing import Any

import streamlit as st

from finance_app.frontend.api_client import request
from finance_app.frontend.user_state import get_display_name, get_user_id
from finance_app.services.analytics.notification_service import NotificationService
from finance_app.frontend.utils.formatting import format_vnd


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


def _resolve_event(
    event_id: int,
    action: str,
    *,
    deduct: bool = False,
    allocations: list[dict[str, int]] | None = None,
) -> None:
    payload = {"event_id": event_id, "action": action}
    if deduct:
        payload["deduct_from_wallet"] = True
    if allocations is not None:
        payload["allocations"] = allocations
    try:
        result = request("notification.resolve", payload)
    except ValueError as error:
        st.error(str(error))
        return
    except Exception as error:
        st.error(f"Không thể xử lý thông báo: {error}")
        return
    if result is False:
        st.warning("Thông báo này đã được xử lý hoặc không còn khả dụng.")
    st.session_state.pop(_CACHE_KEY, None)
    st.rerun()


def _render_saved_events(events: list[dict[str, Any]]) -> None:
    if not events:
        return
    st.markdown("#### Thông báo đã lưu")
    for event in events:
        event_id = int(event["event_id"])
        state = event["action_state"]
        with st.container(border=True):
            st.markdown(f"**{event['title']}**")
            st.write(event["body"])
            state_labels = {
                "pending": "Chưa xử lý",
                "accepted": "Đã đồng ý",
                "dismissed": "Đã từ chối",
                "read": "Đã xem",
            }
            st.caption(state_labels.get(state, state))
        if state != "pending":
            continue
        event_type = event["event_type"]
        if event_type in {"goal_accumulate_ready", "goal_purchase_ready"}:
            confirmation_key = f"notification_purchase_confirmation_{event_id}"
            if event_type == "goal_purchase_ready" and st.session_state.get(confirmation_key):
                st.info("Bạn muốn trừ tiền mục tiêu khỏi ví không?")
                debit_col, keep_col, cancel_col = st.columns(3)
                if debit_col.button("Có, trừ tiền", key=f"notification_debit_{event_id}"):
                    _resolve_event(event_id, "accepted", deduct=True)
                if keep_col.button("Hoàn thành, giữ tiền", key=f"notification_keep_{event_id}"):
                    _resolve_event(event_id, "accepted")
                if cancel_col.button("Không hoàn thành", key=f"notification_cancel_{event_id}"):
                    st.session_state.pop(confirmation_key, None)
                    _resolve_event(event_id, "dismissed")
            else:
                yes_col, no_col = st.columns(2)
                if yes_col.button("Có, hoàn thành", key=f"notification_yes_{event_id}", type="primary"):
                    if event_type == "goal_purchase_ready":
                        st.session_state[confirmation_key] = True
                        st.rerun()
                    _resolve_event(event_id, "accepted")
                if no_col.button("Không", key=f"notification_no_{event_id}"):
                    _resolve_event(event_id, "dismissed")
        elif event_type in {
            "category_exhausted", "category_exceeded", "unusual_transaction",
            "monthly_budget_exceeded",
        }:
            if st.button("Đã xem", key=f"notification_read_{event_id}"):
                _resolve_event(event_id, "read")
        elif event_type == "category_rebalance":
            payload = event.get("payload") or {}
            if payload.get("feasible") and payload.get("allocations"):
                if any("old_limit_vnd" not in item for item in payload["allocations"]):
                    st.info("Đề xuất này được tạo theo phiên bản cũ. Làm mới để tải bảng chỉnh sửa mới nhất.")
                    if st.button("Cập nhật đề xuất", key=f"notification_rebalance_refresh_{event_id}"):
                        try:
                            request("notification.sync", {
                                "month": date.fromisoformat(payload["budget_month"])
                            })
                            st.rerun()
                        except Exception as error:
                            st.error(f"Không thể cập nhật đề xuất: {error}")
                    continue
                edit_key = f"notification_rebalance_edit_{event_id}"
                if st.button(
                    "Xem và chỉnh sửa đề xuất",
                    key=f"notification_rebalance_open_{event_id}",
                ):
                    st.session_state[edit_key] = not st.session_state.get(edit_key, False)
                    st.rerun()
                st.dataframe(
                    [
                        {
                            "Danh mục": item.get("name", "Danh mục"),
                            "Hạn mức hiện tại": format_vnd(item["old_limit_vnd"]),
                            "AI đề xuất": format_vnd(item["limit_vnd"]),
                        }
                        for item in payload["allocations"]
                    ],
                    hide_index=True,
                    use_container_width=True,
                )
                if st.session_state.get(edit_key):
                    with st.form(f"notification_rebalance_form_{event_id}"):
                        edited_allocations = []
                        for item in payload["allocations"]:
                            category_id = int(item["category_id"])
                            old_limit = int(item["old_limit_vnd"])
                            new_limit = st.number_input(
                                f"{item.get('name', 'Danh mục')} · hạn mức mới (VND)",
                                min_value=0,
                                max_value=old_limit,
                                value=int(item["limit_vnd"]),
                                step=10_000,
                                key=f"notification_rebalance_amount_{event_id}_{category_id}",
                            )
                            edited_allocations.append({
                                "category_id": category_id,
                                "limit_vnd": int(new_limit),
                            })
                        total_reduction = sum(
                            int(item["old_limit_vnd"]) - chosen["limit_vnd"]
                            for item, chosen in zip(payload["allocations"], edited_allocations)
                        )
                        required_reduction = int(payload.get("overrun_vnd", 0))
                        st.caption(
                            f"Tổng đang giảm: {format_vnd(total_reduction)} / "
                            f"cần phân bổ: {format_vnd(required_reduction)}"
                        )
                        confirm = st.form_submit_button(
                            "Xác nhận và lưu hạn mức mới",
                            type="primary",
                            disabled=total_reduction != required_reduction,
                            use_container_width=True,
                        )
                    if confirm:
                        _resolve_event(
                            event_id,
                            "accepted",
                            allocations=edited_allocations,
                        )
                if st.button("Không, giữ ngân sách", key=f"notification_rebalance_no_{event_id}"):
                    _resolve_event(event_id, "dismissed")
            elif st.button("Đã xem", key=f"notification_rebalance_read_{event_id}"):
                _resolve_event(event_id, "read")


def _open_account_page() -> None:
    """Run before widgets are recreated so changing the radio key is safe."""
    st.session_state["app_page"] = "Account"


def _open_notifications() -> None:
    st.session_state["notification_center_open"] = True


def render_notification_button() -> None:
    """Render a top-bar toggle with the number of unresolved notices."""
    if get_user_id() is None:
        return
    try:
        events = request("notification.list") or []
        pending_count = sum(event.get("action_state") == "pending" for event in events)
    except Exception:
        pending_count = 0
    label = f"🔔 Thông báo · {pending_count}" if pending_count else "🔔 Thông báo"
    if st.button(
        label,
        key="notification_center_toggle",
        type="secondary",
        use_container_width=True,
    ):
        st.session_state["notification_center_open"] = not st.session_state.get(
            "notification_center_open", False
        )
        st.rerun()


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
    """Render an expanded notification panel in the main page flow."""
    user_id = get_user_id()
    if user_id is None or not st.session_state.get("notification_center_open", False):
        return
    month = _selected_month()
    with st.container(border=True):
        heading_col, close_col = st.columns([5, 1], vertical_alignment="center")
        heading_col.subheader("Trung tâm thông báo")
        if close_col.button("Đóng", key="notification_center_close", width="stretch"):
            st.session_state["notification_center_open"] = False
            st.rerun()
        st.markdown(_STYLES, unsafe_allow_html=True)
        st.caption(f"Thông báo được kiểm tra theo giao dịch và hạn mức tháng {month:%m/%Y}.")
        refresh_col, clear_col, _ = st.columns([1, 1.45, 2.55])
        sync_error: Exception | None = None
        clear_message: str | None = None
        try:
            saved_events = request("notification.list") or []
        except Exception as error:
            saved_events = []
            st.error(f"Không tải được danh sách thông báo đã lưu: {error}")

        if refresh_col.button("Làm mới dữ liệu", key="notification_center_refresh"):
            st.session_state.pop(_CACHE_KEY, None)
            try:
                request("notification.sync", {"month": month})
                saved_events = request("notification.list") or []
            except Exception as error:
                sync_error = error
        if clear_col.button("Xóa hết thông báo", key="notification_center_clear"):
            try:
                deleted_count = request("notification.clear")
                saved_events = []
                clear_message = f"Đã xóa {deleted_count} thông báo khỏi database."
            except Exception as error:
                st.error(f"Không xóa được thông báo: {error}")

        with st.spinner("Đang kiểm tra dữ liệu..."):
            snapshot = _load_snapshot(user_id, month)
        if clear_message is not None:
            st.success(clear_message)
        if sync_error is not None:
            st.error(
                "Không thể làm mới thông báo. Các thông báo đã lưu vẫn được hiển thị. "
                f"Chi tiết: {sync_error}"
            )
        _render_saved_events(saved_events)
        alerts = _make_alerts(snapshot, month)
        saved_monthly_budget_notice = any(
            event.get("event_type") == "monthly_budget_exceeded"
            and (event.get("payload") or {}).get("budget_month") == month.isoformat()
            for event in saved_events
        )
        if saved_monthly_budget_notice:
            alerts = [alert for alert in alerts if alert.get("title") != "Đã vượt ngân sách tháng"]
        if alerts:
            for index, alert in enumerate(alerts):
                st.markdown(
                    f'<div class="notification-item notification-item-{alert["tone"]}">'
                    f'<div class="notification-item-title">{escape(alert["icon"])} &nbsp; {escape(alert["title"])}</div>'
                    f'<div class="notification-item-body">{escape(alert["body"])}</div>'
                    f'<div class="notification-item-level">{escape(alert["level"])}</div></div>',
                    unsafe_allow_html=True,
                )
        elif not snapshot["errors"] and not saved_events:
            st.info("Hiện chưa có cảnh báo.")

        if snapshot["errors"]:
            st.warning("Không thể đánh giá một số nội dung do nguồn dữ liệu gặp lỗi:")
            for source, message in snapshot["errors"].items():
                st.caption(f"{source}: {message}")
