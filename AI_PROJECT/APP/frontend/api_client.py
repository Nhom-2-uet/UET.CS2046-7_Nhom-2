"""Frontend entry point for sending commands to the application backend."""

from datetime import date
from typing import Any

import streamlit as st

try:
    from APP.router import dispatch
    from APP.frontend.user_state import get_user_id
except ModuleNotFoundError:
    # Supports the current Streamlit launch layout where APP itself is on sys.path.
    from router import dispatch
    from user_state import get_user_id


_NOTIFICATION_AFFECTING_WRITES = {
    "transaction.create", "transaction.create_many", "transaction.update",
    "transaction.delete", "budget.save", "budget.category.save",
    "budget.category.delete", "budget.plan.save", "budget.category.rebalance",
    "goal.create", "goal.update", "goal.cancel",
    "goal.complete", "notification.resolve", "notification.clear",
}


def _write_succeeded(command: str, result: Any) -> bool:
    """Respect commands that use None/False to report a missing or failed record."""
    if command == "transaction.delete":
        return result is True
    if command == "transaction.create_many":
        return bool(result)
    return result is not None and result is not False


def request(command: str, payload: dict[str, Any] | None = None) -> Any:
    """Send a command and invalidate the session's derived notice snapshot on writes."""
    request_data = dict(payload or {})
    user_id = None
    if command.startswith(("transaction.", "budget.", "expense.", "goal.", "finance.", "notification.")):
        user_id = get_user_id()
        if user_id is None:
            raise ValueError("Vui lòng đăng nhập để thực hiện thao tác này.")
        request_data["user_id"] = user_id
    result = dispatch(command, request_data)
    if user_id is not None and command == "budget.save" and _write_succeeded(command, result):
        widget_scope = str(user_id)
        # The AI page caches its profile and number_input value in Streamlit state.
        # Drop both so the next visit picks up the income just saved in Budget.
        for key in (
            f"ai_budget_saved_profile:{widget_scope}",
            f"ai_budget_profile_load_error:{widget_scope}",
            f"ai_plan_monthly_income:{widget_scope}",
            f"ai_plan_budget_percent:{widget_scope}",
            "ai_budget_plan",
            "ai_budget_plan_profile",
        ):
            st.session_state.pop(key, None)
    if (
        user_id is not None
        and command in _NOTIFICATION_AFFECTING_WRITES
        and _write_succeeded(command, result)
    ):
        if command not in {"notification.resolve", "notification.clear"}:
            try:
                dispatch("notification.sync", {
                    "user_id": user_id,
                    "month": date.today().replace(day=1),
                })
            except Exception:
                # A notification outage must not roll back a successful user action.
                pass
        snapshot = st.session_state.get("notification_center_snapshot")
        if isinstance(snapshot, dict) and snapshot.get("user_id") == user_id:
            st.session_state.pop("notification_center_snapshot", None)
        run_sources = st.session_state.get("_notification_run_sources")
        if isinstance(run_sources, dict) and run_sources.get("user_id") == user_id:
            st.session_state.pop("_notification_run_sources", None)
    return result


def login(username: str, password: str):
    user = request("auth.login", {"username": username, "password": password})
    try:
        from APP.frontend.user_state import set_user
    except ModuleNotFoundError:
        from user_state import set_user
    set_user(user)
    return user


def register(username: str, password: str, display_name: str):
    user = request(
        "auth.register",
        {"username": username, "password": password, "display_name": display_name},
    )
    try:
        from APP.frontend.user_state import set_user
    except ModuleNotFoundError:
        from user_state import set_user
    set_user(user)
    return user


def get_transactions(
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    user_id: int | None = None,
) -> Any:
    """Convenience call for the transaction list command."""
    payload: dict[str, Any] = {}
    if start_date is not None:
        payload["start_date"] = start_date
    if end_date is not None:
        payload["end_date"] = end_date
    if user_id is not None:
        payload["user_id"] = user_id
    return request("transaction.list", payload)
