"""Streamlit entry point for AI Expense Assistant."""

import sys
from pathlib import Path

import streamlit as st

# The app can be started from APP/main.py (cwd=frontend) or directly by Streamlit.
APP_DIR = Path(__file__).resolve().parents[1]
AI_PROJECT_DIR = APP_DIR.parent
for import_path in (str(APP_DIR), str(AI_PROJECT_DIR)):
    if import_path not in sys.path:
        sys.path.insert(0, import_path)

from frontend.api_client import login, register
from frontend.components.design_system import (
    apply_design_system,
    render_brand,
)
from frontend.components.notification_center import (
    render_account_menu,
    render_notification_center,
)
from frontend.user_state import get_user_id, set_user
from views.account import render_account
from views.dashboard import render_dashboard
from views.transactions import render_transactions
from views.ai_assistant import render_ai_assistant
from views.budget import render_budget
from views.saving_goals import render_saving_goals


def _logout_current_user() -> None:
    """Clear the same session state used by the existing sidebar logout."""
    set_user(None)
    for key in list(st.session_state):
        if key.startswith("ai_"):
            del st.session_state[key]
    st.session_state.pop("app_page", None)
    st.rerun()


st.set_page_config(
    page_title="AI Expense Assistant",
    page_icon="💰",
    layout="wide",
)
apply_design_system()

if get_user_id() is None:
    st.title("AI Expense Assistant")
    st.caption("Trợ lý quản lý chi tiêu thông minh dành cho sinh viên")
    st.subheader("Đăng nhập để sử dụng ứng dụng")
    login_tab, register_tab = st.tabs(["Đăng nhập", "Tạo tài khoản"])

    with login_tab:
        with st.form("login_form", clear_on_submit=True):
            username = st.text_input("Tên đăng nhập")
            password = st.text_input("Mật khẩu", type="password")
            submitted = st.form_submit_button("Đăng nhập")
        if submitted:
            try:
                with st.spinner("Đang xác thực..."):
                    login(username, password)
                st.success("Đăng nhập thành công.")
                st.rerun()
            except Exception as error:
                st.error(f"Không thể đăng nhập: {error}")

    with register_tab:
        with st.form("register_form", clear_on_submit=True):
            display_name = st.text_input("Tên hiển thị", max_chars=100)
            new_username = st.text_input("Tên đăng nhập", max_chars=100)
            new_password = st.text_input(
                "Mật khẩu (ít nhất 8 ký tự)", type="password"
            )
            confirm_password = st.text_input("Nhập lại mật khẩu", type="password")
            submitted = st.form_submit_button("Tạo tài khoản")
        if submitted:
            if new_password != confirm_password:
                st.error("Hai mật khẩu chưa khớp.")
            else:
                try:
                    with st.spinner("Đang tạo tài khoản..."):
                        register(new_username, new_password, display_name)
                    st.success("Tạo tài khoản thành công.")
                    st.rerun()
                except Exception as error:
                    st.error(f"Không thể tạo tài khoản: {error}")

    st.info("Nếu bạn chưa có tài khoản, hãy tạo một tài khoản mới để sử dụng ứng dụng.")
    st.stop()

# Per-rerun page data may be published here for the notification component to reuse.
st.session_state.pop("_notification_run_sources", None)

with st.sidebar:
    render_brand()
    st.caption("ĐIỀU HƯỚNG")
    selected_page = st.radio(
        "Điều hướng",
        ["AI Chat", "Dashboard", "Transactions", "Budget", "Saving Goals", "Account"],
        index=0,
        key="app_page",
    )
    st.markdown("---")
    render_account_menu(_logout_current_user)

topbar_title, topbar_notifications = st.columns([6, 1], vertical_alignment="center")
with topbar_title:
    st.title("AI Expense Assistant")
    st.caption("Trợ lý quản lý chi tiêu thông minh dành cho sinh viên")
with topbar_notifications:
    notification_slot = st.empty()

if selected_page == "AI Chat":
    render_ai_assistant()
elif selected_page == "Dashboard":
    render_dashboard()
elif selected_page == "Transactions":
    render_transactions()
elif selected_page == "Budget":
    render_budget()
elif selected_page == "Saving Goals":
    render_saving_goals()
else:
    render_account(_logout_current_user)

with notification_slot.container():
    render_notification_center()
