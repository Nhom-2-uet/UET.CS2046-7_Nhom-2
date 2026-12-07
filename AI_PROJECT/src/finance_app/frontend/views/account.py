"""Account overview rendered from the authenticated Streamlit session."""

from collections.abc import Callable
from html import escape

import streamlit as st

from finance_app.frontend.components.design_system import (
    render_empty_state,
    render_page_header,
    section_container,
)
from finance_app.frontend.api_client import request
from finance_app.frontend.user_state import get_display_name, get_user_id, get_value, set_value


_ACCOUNT_STYLES = """
<style>
.account-profile { display:flex; align-items:center; gap:1rem; padding:.35rem 0; }
.account-avatar { display:grid; flex:0 0 3.6rem; width:3.6rem; height:3.6rem; place-items:center; border-radius:1.15rem; background:linear-gradient(145deg,#3984e8,#2563eb); color:#fff; font-size:1.3rem; font-weight:750; box-shadow:0 8px 20px rgba(57,132,232,.2); }
.account-name { color:#202938; font-size:1.2rem; font-weight:750; overflow-wrap:anywhere; }
.account-role { margin-top:.18rem; color:#8491a3; font-size:.82rem; }
.account-section-title { margin:0 0 .2rem; color:#202938; font-size:1.05rem; font-weight:730; }
.account-section-caption { margin:0 0 .75rem; color:#8491a3; font-size:.83rem; }
.account-field-label { color:#8491a3; font-size:.75rem; font-weight:650; }
.account-field-value { margin-top:.2rem; color:#202938; font-size:.94rem; font-weight:650; overflow-wrap:anywhere; }
.account-note { padding:.75rem .85rem; border:1px solid #e6edf6; border-radius:.8rem; background:#f8faff; color:#64748b; font-size:.82rem; line-height:1.5; }
.account-security-mark { display:grid; width:2.35rem; height:2.35rem; place-items:center; border-radius:.75rem; background:#eef5ff; color:#3984e8; font-size:1rem; font-weight:750; }
[data-testid="stVerticalBlockBorderWrapper"] { border-color:#e7edf5; border-radius:15px; background:#fff; box-shadow:0 4px 16px rgba(34,63,100,.045); }
@media(max-width:700px) { .account-profile { align-items:flex-start; } .account-name { font-size:1.05rem; } }
</style>
"""


def render_account(on_logout: Callable[[], None]) -> None:
    """Show available session profile information and existing account actions."""
    st.markdown(_ACCOUNT_STYLES, unsafe_allow_html=True)
    render_page_header("Account", "Thông tin tài khoản và trạng thái các tùy chọn cá nhân.")

    display_name = get_display_name()
    username = get_value("current_username")
    user_id = get_user_id()
    if not display_name and user_id is None:
        render_empty_state("Chưa có thông tin tài khoản trong phiên đăng nhập này.")
        return

    profile_col, action_col = st.columns([3, 1], vertical_alignment="center")
    with profile_col:
        with section_container():
            st.markdown(
                '<div class="account-profile"><div class="account-avatar">'
                f'{escape((display_name or "U")[:1].upper())}</div><div>'
                f'<div class="account-name">{escape(display_name or "Người dùng")}</div>'
                '<div class="account-role">Tài khoản đang đăng nhập</div></div></div>',
                unsafe_allow_html=True,
            )
            st.markdown('<div class="account-section-caption">Thông tin có trong phiên hiện tại</div>', unsafe_allow_html=True)
            detail_left, detail_right = st.columns(2)
            with detail_left:
                st.markdown('<div class="account-field-label">Tên hiển thị</div>', unsafe_allow_html=True)
                st.markdown(
                    f'<div class="account-field-value">{escape(display_name or "Chưa có thông tin")}</div>',
                    unsafe_allow_html=True,
                )
            with detail_right:
                st.markdown('<div class="account-field-label">ID tài khoản</div>', unsafe_allow_html=True)
                st.markdown(
                    f'<div class="account-field-value">{escape(str(user_id) if user_id is not None else "Chưa có thông tin")}</div>',
                    unsafe_allow_html=True,
                )
    with action_col:
        st.write("")
        if st.button("Đăng xuất", type="primary", use_container_width=True, key="account_logout"):
            on_logout()

    st.markdown('<div class="account-section-title">Hồ sơ cá nhân</div>', unsafe_allow_html=True)
    st.markdown('<div class="account-section-caption">Chỉ hiển thị thông tin đã được cung cấp trong phiên đăng nhập.</div>', unsafe_allow_html=True)
    with section_container():
        if not display_name:
            render_empty_state("Phiên đăng nhập chưa có tên hiển thị.")
        else:
            name_col, username_col = st.columns(2)
            with name_col:
                st.markdown('<div class="account-field-label">Tên hiển thị</div>', unsafe_allow_html=True)
                st.markdown(f'<div class="account-field-value">{escape(display_name)}</div>', unsafe_allow_html=True)
            with username_col:
                st.markdown('<div class="account-field-label">Email / tên đăng nhập</div>', unsafe_allow_html=True)
                st.markdown(f'<div class="account-field-value">{escape(username or "Chưa có thông tin")}</div>', unsafe_allow_html=True)
            with st.form("account_profile_update_form"):
                updated_name = st.text_input("Tên hiển thị mới", value=display_name, max_chars=100)
                save_profile = st.form_submit_button("Lưu hồ sơ", type="primary")
            if save_profile:
                try:
                    result = request("profile.update_name", {"display_name": updated_name})
                    if result is None:
                        st.error("Không tìm thấy tài khoản để cập nhật.")
                    else:
                        set_value("current_user_display_name", result.display_name)
                        st.success("Đã cập nhật tên hiển thị.")
                        st.rerun()
                except Exception as error:
                    st.error(f"Không cập nhật được hồ sơ: {error}")

    st.markdown('<div class="account-section-title">Bảo mật</div>', unsafe_allow_html=True)
    st.markdown('<div class="account-section-caption">Thông tin đăng nhập được giữ riêng tư trong phiên ứng dụng.</div>', unsafe_allow_html=True)
    with section_container():
        st.markdown(
            '<div style="display:flex;align-items:center;gap:.7rem;margin-bottom:.65rem">'
            '<span class="account-security-mark">✓</span><strong style="color:#202938">Phiên đăng nhập đang hoạt động</strong></div>',
            unsafe_allow_html=True,
        )
        with st.form("account_password_change_form", clear_on_submit=True):
            old_password = st.text_input("Mật khẩu hiện tại", type="password")
            new_password = st.text_input("Mật khẩu mới (ít nhất 8 ký tự)", type="password")
            confirm_password = st.text_input("Nhập lại mật khẩu mới", type="password")
            change_password = st.form_submit_button("Đổi mật khẩu")
        if change_password:
            if new_password != confirm_password:
                st.error("Hai mật khẩu mới chưa khớp.")
            else:
                try:
                    changed = request("profile.change_password", {
                        "old_password": old_password,
                        "new_password": new_password,
                    })
                    if changed:
                        st.success("Đã đổi mật khẩu.")
                    else:
                        st.error("Mật khẩu hiện tại không đúng hoặc tài khoản chưa hỗ trợ đổi mật khẩu.")
                except Exception as error:
                    st.error(f"Không đổi được mật khẩu: {error}")

    st.markdown('<div class="account-section-title">Tùy chọn</div>', unsafe_allow_html=True)
    with section_container():
        render_empty_state("Chưa có cài đặt tài khoản hoặc tùy chọn cá nhân được tích hợp.")
