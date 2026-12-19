"""Streamlit application for TOEIC AI Tutor (Role-based Student & Admin Workspaces)."""

import os

import streamlit as st

from frontend.account_ui import render_account_interface
from frontend.admin_ui import (
    render_admin_overview_page,
    render_admin_questions_page,
    render_admin_users_page,
)
from frontend.api_client import check_backend_health
from frontend.auth_ui import (
    render_authentication,
    render_sidebar_user_card,
)
from frontend.dashboard_ui import render_dashboard_interface
from frontend.documents_ui import render_documents_interface
from frontend.mistake_ui import render_mistake_interface
from frontend.quiz_ui import render_quiz_interface
from frontend.study_plan_ui import render_study_plan_interface
from frontend.tutor_ui import render_tutor_interface
from frontend.vocab_ui import render_vocab_interface


DEFAULT_API_URL = "http://127.0.0.1:8765"

API_BASE_URL = (
    os.getenv("TOEIC_API_BASE_URL") or DEFAULT_API_URL
).strip().rstrip("/")


STUDENT_NAV_ITEMS = [
    ("dashboard", "Tổng quan"),
    ("planner", "Lộ trình học"),
    ("quiz", "Luyện thi TOEIC"),
    ("mistakes", "Sổ tay lỗi sai"),
    ("vocab", "Sổ từ vựng"),
    ("documents", "Tài liệu cá nhân"),
    ("tutor", "Gia sư AI"),
    ("account", "Tài khoản"),
]

ADMIN_NAV_ITEMS = [
    ("admin_overview", "Tổng quan hệ thống"),
    ("admin_questions", "Quản lý câu hỏi"),
    ("admin_users", "Quản lý người dùng"),
]


BASE_CSS = """
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Material+Symbols+Rounded:opsz,wght,FILL,GRAD@20..48,100..700,0..1,-50..200" />
<style>
  .block-container {
    padding-top: 1.5rem;
    padding-bottom: 2.5rem;
    max-width: 1200px;
  }
  div[data-testid="stVerticalBlockBorderWrapper"] {
    border-radius: 14px;
  }
  .parroto-brand {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0.2rem 0.25rem 0.9rem 0.25rem;
    font-size: 1.25rem;
    font-weight: 700;
  }
  .parroto-brand-badge {
    width: 36px;
    height: 36px;
    border-radius: 10px;
    background: linear-gradient(135deg, #2563eb, #3b82f6);
    color: #ffffff;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 1.2rem;
  }
  section[data-testid="stSidebar"] div.stButton > button {
    justify-content: flex-start;
    text-align: left;
    border-radius: 10px;
    padding: 0.55rem 0.85rem;
    font-weight: 500;
    border: 1px solid transparent;
  }
  section[data-testid="stSidebar"] div.stButton > button[kind="primary"] {
    background: rgba(37, 99, 235, 0.16);
    color: #3b82f6;
    border: 1px solid rgba(59, 130, 246, 0.35);
    font-weight: 700;
  }
  .parroto-user-card {
    padding: 0.65rem 0.8rem;
    border-radius: 10px;
    border: 1px solid rgba(128, 128, 128, 0.22);
    margin-bottom: 0.5rem;
  }
  .parroto-user-email {
    font-size: 0.85rem;
    font-weight: 600;
    word-break: break-all;
  }
  .parroto-user-role {
    font-size: 0.76rem;
    opacity: 0.72;
    margin-top: 2px;
  }
</style>
"""

HIDE_SIDEBAR_CSS = """
<style>
  section[data-testid="stSidebar"] { display: none; }
  button[data-testid="stSidebarCollapsedControl"] { display: none; }
</style>
"""


def render_backend_status_block() -> None:
    """Render backend health check button cleanly."""
    if st.button(
        "Kiểm tra kết nối Backend",
        key="toeic_backend_health_check",
        use_container_width=True,
    ):
        with st.spinner("Đang kết nối FastAPI..."):
            result = check_backend_health(API_BASE_URL)
        if result.healthy:
            st.success(result.message)
        else:
            st.error(result.message)


def main() -> None:
    """Render the TOEIC AI Tutor application with separated Admin & Student workspaces."""

    st.set_page_config(
        page_title="TOEIC AI Tutor",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    st.markdown(BASE_CSS, unsafe_allow_html=True)

    # 1. Auth Gate
    auth_state = render_authentication(compact_header=True)

    if auth_state is None:
        st.markdown(HIDE_SIDEBAR_CSS, unsafe_allow_html=True)
        st.markdown("<div style='height: 1rem;'></div>", unsafe_allow_html=True)
        _, center_col, _ = st.columns([1.15, 1.7, 1.15])
        with center_col:
            render_backend_status_block()
        return

    user, cookies = auth_state
    is_admin = user.role == "admin"

    nav_items = ADMIN_NAV_ITEMS if is_admin else STUDENT_NAV_ITEMS
    valid_keys = {key for key, _ in nav_items}
    default_key = nav_items[0][0]

    if st.session_state.get("toeic_active_nav") not in valid_keys:
        st.session_state["toeic_active_nav"] = default_key

    # 2. Role-specific Left Sidebar
    brand_title = "TOEIC Admin" if is_admin else "TOEIC AI Tutor"
    with st.sidebar:
        st.markdown(
            f"""
            <div class="parroto-brand">
                <span class="parroto-brand-badge">T</span>
                <span>{brand_title}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

        active_nav = st.session_state["toeic_active_nav"]
        for nav_key, nav_label in nav_items:
            is_active = active_nav == nav_key
            if st.button(
                nav_label,
                key=f"toeic_nav_{nav_key}",
                type="primary" if is_active else "secondary",
                use_container_width=True,
            ):
                st.session_state["toeic_active_nav"] = nav_key
                st.rerun()

        st.divider()
        render_sidebar_user_card(user, cookies)
        if is_admin:
            render_backend_status_block()

    # 3. Main Content Area
    current_page = st.session_state["toeic_active_nav"]
    if is_admin:
        if current_page == "admin_overview":
            render_admin_overview_page(API_BASE_URL)
        elif current_page == "admin_questions":
            render_admin_questions_page(API_BASE_URL)
        elif current_page == "admin_users":
            render_admin_users_page(API_BASE_URL)
    else:
        if current_page == "dashboard":
            render_dashboard_interface(API_BASE_URL)
        elif current_page == "planner":
            render_study_plan_interface(API_BASE_URL)
        elif current_page == "quiz":
            render_quiz_interface(API_BASE_URL)
        elif current_page == "mistakes":
            render_mistake_interface(API_BASE_URL)
        elif current_page == "vocab":
            render_vocab_interface(API_BASE_URL)
        elif current_page == "documents":
            render_documents_interface(API_BASE_URL)
        elif current_page == "tutor":
            render_tutor_interface(API_BASE_URL)
        elif current_page == "account":
            render_account_interface(API_BASE_URL)


if __name__ == "__main__":
    main()
