"""AI transaction capture and personal finance Q&A screens."""

from datetime import date
from html import escape

import pandas as pd
import re
import streamlit as st

from finance_app.frontend.api_client import request
from finance_app.frontend.user_state import get_user_id
from finance_app.frontend.components.design_system import (
    render_empty_state,
    render_error_state,
    render_page_header,
    section_container,
)
from finance_app.frontend.utils.formatting import format_date, format_vnd


TYPE_LABELS = {"expense": "Chi tiêu", "income": "Thu nhập"}
TYPE_VALUES = {label: value for value, label in TYPE_LABELS.items()}
QA_SUGGESTIONS = [
    "Tháng này tôi đã chi bao nhiêu?",
    "Danh mục nào tôi chi nhiều nhất?",
    "So sánh chi tiêu tháng này với tháng trước.",
    "Tôi nên làm gì để tối ưu chi tiêu tháng này?",
]

_AI_STYLES = """
<style>
.ai-status { display:flex; align-items:center; gap:.5rem; width:fit-content; margin:-.25rem 0 1.2rem; padding:.38rem .7rem; border:1px solid #dce9fb; border-radius:999px; background:#f1f7ff; color:#47617f; font-size:.76rem; font-weight:600; }
.ai-status-dot { width:.48rem; height:.48rem; border-radius:50%; background:#3984e8; box-shadow:0 0 0 3px #dceaff; }
.ai-section-title { margin:.2rem 0 .2rem; color:#202938; font-size:1.08rem; font-weight:730; }
.ai-section-caption { margin:0 0 .85rem; color:#8491a3; font-size:.84rem; }
.ai-welcome { padding:.45rem .1rem; }
.ai-welcome-icon { display:grid; width:2.8rem; height:2.8rem; margin-bottom:.75rem; place-items:center; border-radius:.9rem; background:#eef5ff; color:#3984e8; font-size:1.25rem; font-weight:750; }
.ai-message-label { margin-bottom:.35rem; color:#8491a3; font-size:.74rem; font-weight:700; letter-spacing:.04em; text-transform:uppercase; }
.ai-user-message { margin:.15rem 0 .8rem auto; max-width:88%; padding:.8rem 1rem; border:1px solid #dce9fb; border-radius:1rem 1rem .25rem 1rem; background:#eef5ff; color:#202938; overflow-wrap:anywhere; }
.ai-feature-chip { display:inline-flex; margin:0 .35rem .35rem 0; padding:.32rem .58rem; border:1px solid #e5edf7; border-radius:999px; background:#fff; color:#64748b; font-size:.72rem; font-weight:600; }
.ai-review-caption { margin:.25rem 0 .8rem; color:#8491a3; font-size:.84rem; }
[data-testid="stVerticalBlockBorderWrapper"] { border-color:#e7edf5; border-radius:15px; background:#fff; box-shadow:0 4px 16px rgba(34,63,100,.045); }
button[kind="secondary"] { border-color:#e3eaf3; border-radius:10px; background:#fff; color:#34445b; }
button[kind="secondary"]:hover { border-color:#b9d4f8; color:#2563eb; }
[data-testid="stMetricLabel"] p { color:#8491a3; font-size:.8rem; font-weight:600; }
[data-testid="stMetricValue"] { color:#202938; font-size:clamp(1.05rem,1.8vw,1.4rem); }
@media(max-width:700px) { .ai-user-message { max-width:100%; } [data-testid="stMetricValue"] { font-size:1rem; } }
</style>
"""


def _as_dict(transaction) -> dict:
    if hasattr(transaction, "model_dump"):
        return transaction.model_dump()
    if isinstance(transaction, dict):
        return dict(transaction)
    return dict(transaction)


def _load_categories(transaction_type: str) -> list[str]:
    rows = request("transaction.categories", {"transaction_type": transaction_type})
    return [row["name"] if isinstance(row, dict) else str(row) for row in rows]


def _looks_like_budget_adjustment(text: str) -> bool:
    normalized = (text or "").casefold()
    action_phrases = (
        "đặt hạn mức", "chỉnh hạn mức", "chỉnh lại hạn mức", "đổi hạn mức",
        "chỉnh ngân sách", "chỉnh lại ngân sách", "sửa ngân sách",
        "tăng hạn mức", "giảm hạn mức", "tăng thêm", "giảm thêm",
        "chia đều", "chia bằng nhau", "phân bổ đều",
    )
    return any(phrase in normalized for phrase in action_phrases)


def _explicit_monthly_income(text: str) -> int | None:
    source = text or ""
    match = None
    for income_marker in re.finditer(r"thu\s+nhập", source, re.IGNORECASE):
        window = source[income_marker.start():income_marker.start() + 110]
        candidate = re.search(
            r"(\d[\d.,]*)\s*(tỷ|tỉ|triệu|tr|củ|nghìn|ngàn|k|đồng|đ|vnd)",
            window, re.IGNORECASE,
        )
        if not candidate:
            continue
        context = window[:candidate.start()] + window[candidate.end():candidate.end() + 25]
        if re.search(r"tháng|hàng\s+tháng|mỗi\s+tháng|/\s*tháng", context, re.IGNORECASE):
            match = candidate
            break
    if not match:
        return None
    raw = match.group(1)
    if "." in raw or "," in raw:
        raw = raw.replace(".", "").replace(",", "")
    amount = int(raw)
    unit = match.group(2).casefold()
    multiplier = {
        "k": 1_000, "nghìn": 1_000, "ngàn": 1_000,
        "tr": 1_000_000, "triệu": 1_000_000, "củ": 1_000_000,
        "tỷ": 1_000_000_000, "tỉ": 1_000_000_000,
    }.get(unit, 1)
    return amount * multiplier


def _apply_budget_instruction(
    instruction: str,
    monthly_net_income_vnd: int,
    allocations: list[dict],
    clarification_answer: str | None = None,
    monthly_budget_percent: int = 70,
) -> dict:
    """Send every natural-language budget adjustment through one shared path."""
    payload = {
        "instruction": instruction.strip(),
        "monthly_net_income_vnd": int(monthly_net_income_vnd),
        "allocations": allocations,
        "monthly_budget_percent": int(monthly_budget_percent),
    }
    if clarification_answer:
        payload["clarification_answer"] = clarification_answer.strip()
    return request("budget.plan.adjust", payload)


def _render_ai_budget_planner() -> None:
    """Collect a monthly income profile, generate an editable AI plan, and save on confirmation."""
    user_id = get_user_id()
    widget_scope = str(user_id or "anonymous")
    if st.session_state.get("ai_budget_plan_version") != 3:
        st.session_state.pop("ai_budget_plan", None)
        st.session_state.pop("ai_budget_plan_profile", None)
        st.session_state["ai_budget_plan_version"] = 3
    profile_key = f"ai_budget_saved_profile:{widget_scope}"
    error_key = f"ai_budget_profile_load_error:{widget_scope}"
    profile_version_key = f"ai_budget_profile_version:{widget_scope}"
    if st.session_state.get(profile_version_key) != 2:
        st.session_state.pop(profile_key, None)
        st.session_state.pop(error_key, None)
        st.session_state.pop(f"ai_plan_monthly_income:{widget_scope}", None)
        st.session_state.pop(f"ai_plan_budget_percent:{widget_scope}", None)
        st.session_state[profile_version_key] = 2
    revision_key = f"ai_budget_plan_revision:{widget_scope}"
    if st.session_state.get("ai_budget_plan_user_id") != user_id:
        st.session_state.pop("ai_budget_plan", None)
        st.session_state.pop("ai_budget_plan_profile", None)
        st.session_state["ai_budget_plan_user_id"] = user_id
    saved_message = st.session_state.pop(f"ai_budget_plan_saved_message:{widget_scope}", None)
    if saved_message:
        st.success(saved_message)
    adjustment_message = st.session_state.pop(f"ai_budget_adjustment_message:{widget_scope}", None)
    if adjustment_message:
        st.success(adjustment_message)

    if profile_key not in st.session_state:
        try:
            settings = request("budget.get")
            st.session_state[profile_key] = {
                "income": int(getattr(settings, "monthly_net_income_vnd", None) or 0),
                "budget_percent": int(getattr(settings, "monthly_budget_percent", 70)),
                "lifestyle": getattr(settings, "lifestyle_description", None) or "",
                "payday": getattr(settings, "payday", None),
                "recurring": bool(getattr(settings, "income_is_recurring", False)),
            }
        except Exception as error:
            st.session_state[profile_key] = {
                "income": 0, "budget_percent": 70, "lifestyle": "", "payday": None, "recurring": False,
            }
            st.session_state[error_key] = str(error)

    saved_profile = st.session_state[profile_key]
    existing_income = saved_profile["income"]
    existing_budget_percent = int(saved_profile.get("budget_percent", 70))
    existing_lifestyle = saved_profile["lifestyle"]
    if _looks_like_budget_adjustment(existing_lifestyle):
        existing_lifestyle = ""
    existing_payday = saved_profile["payday"]
    recurring_default = saved_profile["recurring"]
    if st.session_state.get(error_key):
        st.caption("Không tải được hồ sơ ngân sách đã lưu; bạn vẫn có thể nhập thông tin để tạo kế hoạch.")
    today = date.today().replace(day=1)
    month_options = [
        date(today.year + (today.month + offset - 1) // 12,
             (today.month + offset - 1) % 12 + 1, 1)
        for offset in range(-24, 13)
    ]
    selected_month = st.selectbox(
        "Tháng áp dụng",
        month_options,
        index=24,
        key=f"ai_budget_month:{widget_scope}",
        format_func=lambda value: f"Tháng {value.month:02d}/{value.year}",
    )

    st.markdown('<div class="ai-section-title">Tạo kế hoạch ngân sách cá nhân</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="ai-section-caption">Nhập thu nhập và lối sống. AI sẽ đề xuất hạn mức theo danh mục; bạn kiểm tra và xác nhận trước khi lưu.</div>',
        unsafe_allow_html=True,
    )
    with section_container():
        lifestyle_revision_key = f"ai_plan_lifestyle_revision:{widget_scope}"
        lifestyle_revision = int(st.session_state.get(lifestyle_revision_key, 0))
        lifestyle_key = f"ai_plan_lifestyle:{widget_scope}:{lifestyle_revision}"
        legacy_lifestyle_key = f"ai_plan_lifestyle:{widget_scope}"
        if lifestyle_key not in st.session_state and legacy_lifestyle_key in st.session_state:
            st.session_state[lifestyle_key] = st.session_state[legacy_lifestyle_key]
        parsed_income = _explicit_monthly_income(str(st.session_state.get(lifestyle_key, "")))
        income_widget_key = f"ai_plan_monthly_income:{widget_scope}"
        if parsed_income is not None and st.session_state.get(income_widget_key) != parsed_income:
            st.session_state[income_widget_key] = parsed_income
        with st.form(f"ai_budget_planner_form:{widget_scope}"):
            income = st.number_input(
                "Thu nhập thực nhận mỗi tháng (VND)",
                min_value=0,
                step=100_000,
                value=existing_income,
                key=f"ai_plan_monthly_income:{widget_scope}",
            )
            budget_percent = st.number_input(
                "Tỷ lệ thu nhập dành cho ngân sách tháng (%)",
                min_value=0,
                max_value=100,
                step=1,
                value=existing_budget_percent,
                key=f"ai_plan_budget_percent:{widget_scope}",
                help="Mặc định 70%. Chỉ phần này được chia cho hạn mức danh mục; tiền dự trữ trong ví không bị tính vào.",
            )
            payday_options = [None, *range(1, 32)]
            payday = st.selectbox(
                "Ngày thường nhận lương",
                payday_options,
                index=payday_options.index(existing_payday)
                if existing_payday in payday_options else 0,
                format_func=lambda value: "Chưa thiết lập" if value is None else f"Ngày {value}",
                key=f"ai_plan_payday:{widget_scope}",
            )
            recurring = st.checkbox(
                "Thu nhập này lặp lại hàng tháng",
                value=recurring_default,
                key=f"ai_plan_income_recurring:{widget_scope}",
            )
            lifestyle = st.text_area(
                "Mô tả lối sống và các khoản chi cố định",
                value=existing_lifestyle,
                max_chars=1000,
                placeholder="Ví dụ: Phần lớn tiền dành cho đồ ăn; tiền trọ 1 triệu/tháng; thường đi cà phê cuối tuần.",
                key=lifestyle_key,
                height=100,
            )
            st.caption(
                "Dùng ô này để mô tả lối sống hoặc yêu cầu phân bổ. Khi đã có bản nháp, "
                "nội dung được xử lý bằng cùng logic với ô chỉnh hạn mức bên dưới."
            )
            submitted = st.form_submit_button(
                "Tạo đề xuất phân bổ", type="primary", use_container_width=True
            )

        if submitted:
            if income <= 1:
                st.error("Nhập thu nhập tháng lớn hơn 1 VND để tạo đề xuất.")
            else:
                try:
                    current_plan = st.session_state.get("ai_budget_plan")
                    current_profile = st.session_state.get("ai_budget_plan_profile") or {}
                    plan_revision = int(st.session_state.get(revision_key, 0))
                    current_allocations = []
                    if current_plan and current_profile and _looks_like_budget_adjustment(lifestyle):
                        for index, item in enumerate(current_plan.get("allocations", [])):
                            amount_key = (
                                f"ai_plan_limit:{widget_scope}:{plan_revision}:"
                                f"{index}:{item['category']}"
                            )
                            current_allocations.append({
                                "category": item["category"],
                                "amount_vnd": int(st.session_state.get(
                                    amount_key, item["amount_vnd"]
                                )),
                            })
                        with st.spinner("AI đang áp dụng yêu cầu lên bản đề xuất hiện tại..."):
                            new_plan = _apply_budget_instruction(
                                lifestyle,
                                int(income),
                                current_allocations,
                                monthly_budget_percent=int(budget_percent),
                            )
                    elif _looks_like_budget_adjustment(lifestyle):
                        new_plan = {"invalid_instruction": True}
                    else:
                        with st.spinner("AI đang đề xuất hạn mức theo thông tin của bạn..."):
                            new_plan = request(
                                "budget.plan.generate",
                                {
                                    "monthly_net_income_vnd": int(income),
                                    "lifestyle_description": lifestyle.strip(),
                                    "fixed_monthly_expenses": [],
                                    "monthly_budget_percent": int(budget_percent),
                                },
                            )
                    if new_plan.get("invalid_instruction"):
                        st.info("Thông tin bạn nhập chưa rõ ràng. Vui lòng nhập lại.")
                    elif new_plan.get("clarification"):
                        st.session_state[f"ai_budget_lifestyle_pending:{widget_scope}"] = {
                            "lifestyle": lifestyle.strip(),
                            "income": int(income),
                            "budget_percent": int(budget_percent),
                            "payday": payday,
                            "recurring": recurring,
                            "mode": (
                                "adjust"
                                if current_plan and current_profile
                                and _looks_like_budget_adjustment(lifestyle)
                                else "generate"
                            ),
                            "allocations": current_allocations,
                        }
                        st.session_state[f"ai_budget_lifestyle_clarification:{widget_scope}"] = (
                            new_plan["clarification"]
                        )
                    else:
                        resolved_income = int(new_plan.get("monthly_net_income_vnd", income))
                        st.session_state.pop(f"ai_budget_lifestyle_pending:{widget_scope}", None)
                        st.session_state.pop(f"ai_budget_lifestyle_clarification:{widget_scope}", None)
                        st.session_state["ai_budget_plan"] = new_plan
                        st.session_state["ai_budget_plan_profile"] = {
                            "income": resolved_income,
                            "budget_percent": int(new_plan.get("monthly_budget_percent", budget_percent)),
                            "payday": current_profile.get("payday", payday),
                            "recurring": current_profile.get("recurring", recurring),
                            "lifestyle": lifestyle.strip(),
                        }
                        st.session_state[revision_key] = int(
                            st.session_state.get(revision_key, 0)
                        ) + 1
                        st.session_state[lifestyle_revision_key] = lifestyle_revision + 1
                        st.session_state[
                            f"ai_plan_lifestyle:{widget_scope}:{lifestyle_revision + 1}"
                        ] = lifestyle.strip()
                        st.session_state[f"ai_budget_adjustment_message:{widget_scope}"] = (
                            new_plan.get("adjustment_summary", "Đã tạo đề xuất ngân sách mới.")
                        )
                        st.rerun()
                except Exception as error:
                    st.error(f"Không tạo được đề xuất ngân sách: {error}")

        lifestyle_pending_key = f"ai_budget_lifestyle_pending:{widget_scope}"
        lifestyle_clarification_key = f"ai_budget_lifestyle_clarification:{widget_scope}"
        lifestyle_pending = st.session_state.get(lifestyle_pending_key)
        lifestyle_clarification = st.session_state.get(lifestyle_clarification_key)
        if lifestyle_pending and lifestyle_clarification:
            st.info(lifestyle_clarification)
            with st.form(f"ai_budget_lifestyle_clarification_form:{widget_scope}"):
                lifestyle_clarification_answer = st.text_input(
                    "Trả lời để AI hoàn tất yêu cầu",
                    key=f"ai_budget_lifestyle_clarification_answer:{widget_scope}",
                    placeholder="Ví dụ: Đặt thành 120.000đ; hoặc: Mục Cà phê.",
                )
                lifestyle_clarification_submitted = st.form_submit_button(
                    "Gửi câu trả lời", use_container_width=True
                )
            if lifestyle_clarification_submitted:
                if not lifestyle_clarification_answer.strip():
                    st.warning("Nhập tên danh mục bạn muốn bỏ qua.")
                else:
                    try:
                        if lifestyle_pending.get("mode") == "adjust":
                            clarified_description = lifestyle_pending["lifestyle"]
                            clarified_plan = _apply_budget_instruction(
                                lifestyle_pending["lifestyle"],
                                lifestyle_pending["income"],
                                lifestyle_pending["allocations"],
                                lifestyle_clarification_answer,
                                monthly_budget_percent=int(lifestyle_pending.get("budget_percent", 70)),
                            )
                        else:
                            clarified_description = (
                                f"{lifestyle_pending['lifestyle']}\n"
                                f"Người dùng làm rõ: {lifestyle_clarification_answer.strip()}"
                            )
                            clarified_plan = request(
                                "budget.plan.generate",
                                {
                                    "monthly_net_income_vnd": lifestyle_pending["income"],
                                    "lifestyle_description": clarified_description,
                                    "fixed_monthly_expenses": [],
                                    "monthly_budget_percent": int(lifestyle_pending.get("budget_percent", 70)),
                                },
                            )
                        if clarified_plan.get("clarification"):
                            st.session_state[lifestyle_clarification_key] = (
                                clarified_plan["clarification"]
                            )
                            st.rerun()
                        st.session_state.pop(lifestyle_pending_key, None)
                        st.session_state.pop(lifestyle_clarification_key, None)
                        st.session_state["ai_budget_plan"] = clarified_plan
                        st.session_state["ai_budget_plan_profile"] = {
                            **lifestyle_pending,
                            "budget_percent": int(clarified_plan.get(
                                "monthly_budget_percent", lifestyle_pending.get("budget_percent", 70)
                            )),
                            "lifestyle": clarified_description,
                        }
                        st.session_state[revision_key] = int(
                            st.session_state.get(revision_key, 0)
                        ) + 1
                        st.session_state[lifestyle_revision_key] = lifestyle_revision + 1
                        st.session_state[
                            f"ai_plan_lifestyle:{widget_scope}:{lifestyle_revision + 1}"
                        ] = clarified_description
                        st.session_state[
                            f"ai_budget_adjustment_message:{widget_scope}"
                        ] = clarified_plan.get(
                            "adjustment_summary", "Đã tạo đề xuất ngân sách mới."
                        )
                        st.rerun()
                    except Exception as error:
                        st.error(f"Không tạo được đề xuất ngân sách: {error}")

        plan = st.session_state.get("ai_budget_plan")
        profile = st.session_state.get("ai_budget_plan_profile") or {}
        if plan and profile:
            st.markdown("**Bản đề xuất — kiểm tra và chỉnh hạn mức trước khi lưu**")
            st.caption(plan.get("explanation") or plan.get("adjustment_summary", ""))
            cap_col, save_col = st.columns(2)
            cap_percent = round(int(plan["spending_cap_vnd"]) * 100 / int(profile["income"]))
            cap_col.metric(f"Trần chi tiêu ({cap_percent}%)", format_vnd(plan["spending_cap_vnd"]))
            edited_allocations = []
            revision = int(st.session_state.get(revision_key, 0))
            for index, item in enumerate(plan.get("allocations", [])):
                amount_col, why_col = st.columns([1, 1.5])
                amount = amount_col.number_input(
                    f"{item['category']} (VND)", min_value=0,
                    value=int(item["amount_vnd"]), step=50_000,
                    key=f"ai_plan_limit:{widget_scope}:{revision}:{index}:{item['category']}",
                )
                edited_allocations.append({
                    "category": item["category"],
                    "amount_vnd": int(amount),
                })
                if item.get("rationale"):
                    why_col.caption(item["rationale"])

            adjustment_key = f"ai_plan_adjustment:{widget_scope}:{revision}"
            pending_instruction_key = f"ai_budget_pending_instruction:{widget_scope}"
            clarification_key = f"ai_budget_clarification:{widget_scope}"
            clarification_attempt_key = f"ai_budget_clarification_attempt:{widget_scope}"
            instruction = st.text_area(
                "Yêu cầu chỉnh hạn mức bằng lời",
                placeholder=(
                    "Ví dụ: Đặt hạn mức Cà phê thành 700.000 đồng; "
                    "tăng Ăn uống thêm 100.000 đồng."
                ),
                key=adjustment_key,
                max_chars=500,
                height=80,
            )
            if st.button(
                "Áp dụng yêu cầu chỉnh hạn mức",
                key=f"apply_ai_budget_adjustment:{widget_scope}:{revision}",
                use_container_width=True,
            ):
                if not instruction.strip():
                    st.warning("Nhập yêu cầu điều chỉnh trước.")
                else:
                    try:
                        adjusted_plan = _apply_budget_instruction(
                            instruction,
                            profile["income"],
                            edited_allocations,
                            monthly_budget_percent=int(profile.get("budget_percent", 70)),
                        )
                        if adjusted_plan.get("clarification"):
                            st.session_state[pending_instruction_key] = instruction.strip()
                            st.session_state[clarification_key] = adjusted_plan["clarification"]
                            st.session_state[clarification_attempt_key] = int(
                                st.session_state.get(clarification_attempt_key, 0)
                            ) + 1
                        else:
                            st.session_state.pop(pending_instruction_key, None)
                            st.session_state.pop(clarification_key, None)
                            st.session_state["ai_budget_plan"] = adjusted_plan
                            st.session_state["ai_budget_plan_profile"] = {
                                **profile,
                                "budget_percent": int(adjusted_plan.get(
                                    "monthly_budget_percent", profile.get("budget_percent", 70)
                                )),
                            }
                            st.session_state[revision_key] = revision + 1
                            st.session_state[f"ai_budget_adjustment_message:{widget_scope}"] = (
                                adjusted_plan["adjustment_summary"]
                            )
                            st.rerun()
                    except Exception as error:
                        st.error(f"Không áp dụng được yêu cầu: {error}")

            pending_instruction = st.session_state.get(pending_instruction_key)
            pending_clarification = st.session_state.get(clarification_key)
            if pending_instruction and pending_clarification:
                st.info(pending_clarification)
                attempt = int(st.session_state.get(clarification_attempt_key, 1))
                with st.form(f"ai_budget_clarification_form:{widget_scope}:{revision}:{attempt}"):
                    clarification_answer = st.text_input(
                        "Trả lời để AI hoàn tất yêu cầu",
                        key=f"ai_budget_clarification_answer:{widget_scope}:{revision}:{attempt}",
                        placeholder="Ví dụ: Đặt thành 120.000đ; hoặc: Mục Cà phê.",
                    )
                    clarification_submitted = st.form_submit_button(
                        "Gửi câu trả lời", use_container_width=True
                    )
                if clarification_submitted:
                    if not clarification_answer.strip():
                        st.warning("Nhập câu trả lời để tiếp tục.")
                    else:
                        try:
                            adjusted_plan = _apply_budget_instruction(
                                pending_instruction,
                                profile["income"],
                                edited_allocations,
                                clarification_answer,
                                monthly_budget_percent=int(profile.get("budget_percent", 70)),
                            )
                            if adjusted_plan.get("clarification"):
                                st.session_state[clarification_key] = adjusted_plan["clarification"]
                                st.session_state[clarification_attempt_key] = attempt + 1
                                st.rerun()
                            else:
                                st.session_state.pop(pending_instruction_key, None)
                                st.session_state.pop(clarification_key, None)
                                st.session_state["ai_budget_plan"] = adjusted_plan
                                st.session_state["ai_budget_plan_profile"] = {
                                    **profile,
                                    "budget_percent": int(adjusted_plan.get(
                                        "monthly_budget_percent", profile.get("budget_percent", 70)
                                    )),
                                }
                                st.session_state[revision_key] = revision + 1
                                st.session_state[f"ai_budget_adjustment_message:{widget_scope}"] = (
                                    adjusted_plan["adjustment_summary"]
                                )
                                st.rerun()
                        except Exception as error:
                            st.error(f"Không áp dụng được câu trả lời: {error}")

            allocated = sum(item["amount_vnd"] for item in edited_allocations)
            planned_saving = int(profile["income"]) - allocated
            save_col.metric("Dự kiến dành cho tiết kiệm", format_vnd(planned_saving))
            save_col.caption("Tự tính bằng thu nhập tháng trừ tổng hạn mức đã phân bổ.")
            st.caption(
                f"Áp dụng cho tháng {selected_month.month:02d}/{selected_month.year}. "
                "Khoản tiết kiệm là dự kiến, không phải số tiền đã ghi nhận. "
                "Khi xác nhận, hạn mức danh mục hiện tại của tháng này sẽ được thay thế."
            )
            if st.button(
                "Xác nhận và lưu ngân sách", key=f"confirm_ai_budget_plan:{widget_scope}",
                type="primary", use_container_width=True,
            ):
                if allocated > int(plan["spending_cap_vnd"]):
                    st.error(f"Tổng hạn mức vượt trần {int(profile.get('budget_percent', 70))}% thu nhập. Hãy giảm một hoặc nhiều mục.")
                else:
                    try:
                        result = request(
                            "budget.plan.save",
                            {
                                "budget_month": selected_month,
                                "monthly_net_income_vnd": int(profile["income"]),
                                "monthly_budget_percent": int(profile.get("budget_percent", 70)),
                                "lifestyle_description": profile["lifestyle"],
                                "income_is_recurring": profile["recurring"],
                                "payday": profile["payday"],
                                "allocations": edited_allocations,
                            },
                        )
                        st.session_state["ai_budget_plan"] = None
                        st.session_state["ai_budget_plan_profile"] = None
                        st.session_state[profile_key] = {
                            "income": int(profile["income"]),
                            "budget_percent": int(profile.get("budget_percent", 70)),
                            "payday": profile["payday"],
                            "recurring": profile["recurring"],
                            "lifestyle": profile["lifestyle"],
                        }
                        st.session_state[f"ai_budget_plan_saved_message:{widget_scope}"] = (
                            "Đã lưu hạn mức chi " + format_vnd(result["allocated_vnd"])
                            + " và khoản dự kiến tiết kiệm "
                            + format_vnd(result["planned_saving_vnd"]) + "."
                        )
                        st.rerun()
                    except Exception as error:
                        st.error(f"Không lưu được ngân sách: {error}")


def render_ai_assistant() -> None:
    st.markdown(_AI_STYLES, unsafe_allow_html=True)
    render_page_header(
        "Trợ lý tài chính AI",
        "Hỏi về chi tiêu, ghi giao dịch hoặc tạo kế hoạch ngân sách cá nhân.",
    )
    st.markdown(
        '<div class="ai-status"><span class="ai-status-dot"></span>'
        'Phân tích theo dữ liệu tài khoản đang đăng nhập</div>',
        unsafe_allow_html=True,
    )
    question_tab, transaction_tab, budget_tab = st.tabs(
        ["Hỏi đáp tài chính", "Ghi giao dịch bằng AI", "Tạo ngân sách bằng AI"]
    )

    with transaction_tab:
        st.markdown('<div class="ai-section-title">Ghi nhận giao dịch bằng mô tả</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="ai-section-caption">AI trích xuất thông tin để bạn kiểm tra và xác nhận trước khi lưu.</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<span class="ai-feature-chip">Thu / chi</span>'
            '<span class="ai-feature-chip">Danh mục</span>'
            '<span class="ai-feature-chip">Ngày giao dịch</span>',
            unsafe_allow_html=True,
        )
        text = st.text_area(
            "Nội dung giao dịch",
            placeholder="Ví dụ: Sáng ăn phở 45k, trưa mua sách 120k, mẹ chuyển khoản 2 triệu",
            key="ai_transaction_input",
            height=120,
        )
        if st.button("Phân tích giao dịch", key="analyze_transactions", type="primary", use_container_width=True):
            st.session_state["ai_transaction_saved"] = []
            if not text.strip():
                st.warning("Vui lòng nhập nội dung giao dịch trước khi phân tích.")
                st.session_state["ai_transaction_result"] = None
            else:
                try:
                    with st.spinner("AI đang phân tích..."):
                        result = request("ai.extract", {"text": text.strip()})
                    extracted = getattr(result, "transactions", None)
                    if extracted is None and isinstance(result, dict):
                        extracted = result.get("transactions", [])
                    st.session_state["ai_transaction_result"] = [
                        _as_dict(item) for item in (extracted or [])
                    ]
                    if not extracted:
                        st.warning("AI chưa nhận diện được giao dịch. Hãy thử mô tả rõ hơn.")
                except Exception as error:
                    st.error(f"Không phân tích được nội dung: {error}")

        rows = st.session_state.get("ai_transaction_result") or []
        if rows:
            st.markdown('<div class="ai-section-title">Kiểm tra và chỉnh sửa</div>', unsafe_allow_html=True)
            st.markdown('<div class="ai-review-caption">Chỉ những khoản bạn xác nhận mới được lưu.</div>', unsafe_allow_html=True)
            reviewed: list[dict] = []
            for index, row in enumerate(rows):
                with section_container():
                    st.markdown(f"#### Giao dịch {index + 1}")
                    raw_type = row.get("type", "expense")
                    if raw_type not in TYPE_VALUES.values():
                        raw_type = "expense"
                    selected_label = st.selectbox(
                        "Loại giao dịch",
                        list(TYPE_VALUES),
                        index=list(TYPE_VALUES.values()).index(raw_type),
                        key=f"ai_type_{index}",
                    )
                    transaction_type = TYPE_VALUES[selected_label]
                    try:
                        categories = _load_categories(transaction_type)
                    except Exception as error:
                        st.error(f"Không tải được danh mục: {error}")
                        categories = []
                    category = str(row.get("category") or "")
                    if category and category not in categories:
                        categories.append(category)
                    if not categories:
                        st.warning("Chưa có danh mục phù hợp trong MySQL.")
                        continue
                    default_category = category if category in categories else categories[0]
                    amount = st.number_input(
                        "Số tiền (VND)", min_value=1,
                        value=max(1, int(row.get("amount") or 1)), step=1000,
                        key=f"ai_amount_{index}",
                    )
                    description = st.text_input(
                        "Mô tả", value=str(row.get("description") or ""),
                        key=f"ai_description_{index}",
                    )
                    selected_category = st.selectbox(
                        "Danh mục", categories,
                        index=categories.index(default_category),
                        key=f"ai_category_{index}",
                    )
                    raw_date = row.get("date")
                    try:
                        transaction_date = date.fromisoformat(raw_date) if raw_date else date.today()
                    except (TypeError, ValueError):
                        transaction_date = date.today()
                    transaction_date = st.date_input(
                        "Ngày giao dịch", value=transaction_date,
                        key=f"ai_date_{index}",
                    )
                    reviewed.append({
                        "amount_vnd": int(amount),
                        "description": description.strip(),
                        "category_name": selected_category,
                        "transaction_type": transaction_type,
                        "transaction_date": transaction_date,
                        "input_source": "natural_language",
                    })

            if len(reviewed) == len(rows) and reviewed and st.button(
                "Xác nhận và lưu giao dịch", type="primary", key="confirm_ai_transactions", use_container_width=True
            ):
                if any(not item["description"] for item in reviewed):
                    st.error("Mỗi giao dịch cần có mô tả trước khi lưu.")
                else:
                    try:
                        with st.spinner("Đang lưu giao dịch vào MySQL..."):
                            saved = request("transaction.create_many", {"transactions": reviewed})
                        st.session_state["ai_transaction_saved"] = [
                            {
                                "transaction_id": item.transaction_id,
                                "transaction_date": item.transaction_date,
                                "description": item.description,
                                "category": item.category_name,
                                "type": item.transaction_type,
                                "amount": item.amount_vnd,
                            }
                            for item in saved
                        ]
                        st.session_state["ai_transaction_result"] = None
                        st.success(f"Đã lưu {len(saved)} giao dịch vào MySQL.")
                        st.rerun()
                    except Exception as error:
                        st.error(f"Chưa lưu được giao dịch: {error}")

        saved = st.session_state.get("ai_transaction_saved") or []
        if saved:
            st.success(f"Đã lưu {len(saved)} giao dịch vào MySQL.")
            display = pd.DataFrame([
                {
                    "Ngày": format_date(item["transaction_date"]),
                    "Mô tả": item["description"],
                    "Danh mục": item["category"],
                    "Loại": TYPE_LABELS.get(item["type"], item["type"]),
                    "Số tiền": format_vnd(item["amount"]),
                }
                for item in saved
            ])
            with section_container():
                st.dataframe(display, hide_index=True, use_container_width=True)

    with budget_tab:
        _render_ai_budget_planner()

    with question_tab:
        st.markdown('<div class="ai-section-title">Trò chuyện về tài chính</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="ai-section-caption">Câu trả lời có thể sử dụng dữ liệu giao dịch của tài khoản đang đăng nhập.</div>',
            unsafe_allow_html=True,
        )
        with section_container():
            if not st.session_state.get("ai_answer"):
                st.markdown(
                    '<div class="ai-welcome"><div class="ai-welcome-icon">✦</div>'
                    '<strong>Bạn muốn tìm hiểu điều gì?</strong><br>'
                    '<span style="color:#8491a3;font-size:.86rem">Chọn câu hỏi gợi ý hoặc nhập câu hỏi của riêng bạn.</span></div>',
                    unsafe_allow_html=True,
                )
                for row in range(2):
                    prompt_columns = st.columns(2)
                    for index, (column, suggestion) in enumerate(
                        zip(prompt_columns, QA_SUGGESTIONS[row * 2:row * 2 + 2]),
                        start=row * 2,
                    ):
                        if column.button(
                            suggestion,
                            key=f"ai_question_suggestion_{index}",
                            use_container_width=True,
                        ):
                            st.session_state["ai_question_input"] = suggestion
            question = st.text_area(
                "Câu hỏi của bạn",
                placeholder="Ví dụ: Tháng này tôi đã chi bao nhiêu?",
                key="ai_question_input",
                height=95,
            )
            if st.button(
                "Gửi câu hỏi", key="send_finance_question", type="primary", use_container_width=True
            ):
                if not question.strip():
                    st.warning("Vui lòng nhập câu hỏi trước khi gửi.")
                    st.session_state["ai_answer"] = None
                else:
                    try:
                        with st.spinner("Đang tổng hợp số liệu và hỏi trợ lý AI..."):
                            st.session_state["ai_answer"] = request(
                                "finance.ask", {"question": question.strip()}
                            )
                        st.session_state["ai_last_question"] = question.strip()
                    except Exception as error:
                        render_error_state(f"Không lấy được câu trả lời: {error}")
            if st.session_state.get("ai_answer"):
                st.markdown('<div class="ai-message-label">Bạn đã hỏi</div>', unsafe_allow_html=True)
                st.markdown(
                    f'<div class="ai-user-message">{escape(str(st.session_state.get("ai_last_question", "")))}</div>',
                    unsafe_allow_html=True,
                )
                st.markdown('<div class="ai-message-label">Trợ lý tài chính</div>', unsafe_allow_html=True)
                result = st.session_state["ai_answer"]
                with section_container():
                    if isinstance(result, dict):
                        summary = result.get("summary", {})
                        if summary:
                            income_col, expense_col, remaining_col, category_col = st.columns(4)
                            income_col.metric("Thu tháng này", format_vnd(summary["income_vnd"]))
                            expense_col.metric("Chi tháng này", format_vnd(summary["expense_vnd"]))
                            remaining_value = summary.get("budget_remaining_vnd")
                            remaining_col.metric(
                                "Ngân sách còn lại",
                                format_vnd(remaining_value) if remaining_value is not None else "Chưa thiết lập",
                            )
                            category_col.metric(
                                "Chi nhiều nhất", summary.get("top_category") or "Chưa có dữ liệu",
                            )
                            if not summary.get("has_transactions"):
                                st.caption(
                                    "Bạn chưa ghi giao dịch trong tháng này; phần tư vấn "
                                    "theo lịch sử chi tiêu sẽ còn hạn chế."
                                )

                            purchase = summary.get("purchase_assessment")
                            if purchase:
                                st.caption(
                                    "Khoản tiền trong câu hỏi được hiểu là "
                                    f"{format_vnd(purchase['amount_vnd'])}."
                                )
                                if purchase.get("needs_amount_confirmation"):
                                    st.warning(
                                        "Số tiền được hiểu khá lớn; hãy kiểm tra lại "
                                        "cách ghi số và đơn vị trước khi dựa vào đánh giá này."
                                    )
                                if purchase.get("can_fit_monthly_plan") is True:
                                    st.success(
                                        "Theo ngân sách linh hoạt ước tính, khoản này "
                                        "có thể nằm trong hạn mức tháng."
                                    )
                                elif purchase.get("can_fit_monthly_plan") is False:
                                    st.warning(
                                        "Khoản này vượt ngân sách linh hoạt ước tính "
                                        "còn lại trong tháng."
                                    )
                                else:
                                    st.info(
                                        "Chưa thể kiểm tra khoản mua theo hạn mức vì "
                                        "bạn chưa thiết lập ngân sách tháng."
                                    )
                                st.caption(
                                    "Đây là ước tính theo ngân sách đã khai báo, không "
                                    "phải số dư tài khoản ngân hàng."
                                )
                        answer = result.get("answer", "")
                    else:
                        answer = str(result)
                    if answer:
                        st.markdown(answer)
                    else:
                        render_empty_state("Trợ lý chưa trả về nội dung câu trả lời.")
