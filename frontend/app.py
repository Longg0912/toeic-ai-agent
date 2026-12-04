"""Streamlit application for TOEIC AI Tutor."""

import os

import streamlit as st

from frontend.api_client import check_backend_health
from frontend.auth_ui import render_authentication
from frontend.dashboard_ui import render_dashboard_interface
from frontend.quiz_ui import render_quiz_interface
from frontend.study_plan_ui import render_study_plan_interface
from frontend.tutor_ui import render_tutor_interface


DEFAULT_API_URL = "http://127.0.0.1:8765"

API_BASE_URL = (
    os.getenv("TOEIC_API_BASE_URL") or DEFAULT_API_URL
).strip().rstrip("/")


CUSTOM_CSS = """
<style>
  .block-container {
    padding-top: 1.6rem;
    padding-bottom: 2.5rem;
    max-width: 1180px;
  }
  /* Polished horizontal tabs */
  .stTabs [data-baseweb="tab-list"] {
    gap: 8px;
    border-bottom: 1px solid rgba(128, 128, 128, 0.22);
    padding-bottom: 4px;
  }
  .stTabs [data-baseweb="tab"] {
    height: 44px;
    padding: 0 18px;
    border-radius: 8px 8px 0 0;
    font-weight: 600;
    font-size: 0.96rem;
  }
  /* Subtle card elevation */
  div[data-testid="stVerticalBlockBorderWrapper"] {
    border-radius: 12px;
  }
  /* Hide sidebar completely for a clean tabbed workspace */
  section[data-testid="stSidebar"] {
    display: none;
  }
  button[data-testid="stSidebarCollapsedControl"] {
    display: none;
  }
</style>
"""


def render_backend_status_footer() -> None:
    """Render a subtle backend health check popover/expander at the bottom."""
    with st.expander("⚙️ Trạng thái kết nối hệ thống", expanded=False):
        col_info, col_btn = st.columns([3, 1])
        with col_info:
            st.caption(f"FastAPI Backend: `{API_BASE_URL}`")
        with col_btn:
            if st.button(
                "Kiểm tra kết nối",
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
    """Render the TOEIC AI Tutor application with Auth Gate + Tabbed Workspace."""

    st.set_page_config(
        page_title="TOEIC AI Tutor",
        page_icon="📘",
        layout="wide",
        initial_sidebar_state="collapsed",
    )

    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

    # 1. Auth Gate: shows centered Login/Register when anonymous,
    #    or compact top header bar when authenticated.
    user = render_authentication(compact_header=True)

    if user is None:
        st.markdown("<div style='height: 1.5rem;'></div>", unsafe_allow_html=True)
        _, center_col, _ = st.columns([1.15, 1.7, 1.15])
        with center_col:
            render_backend_status_footer()
        return

    st.divider()

    # 2. Tabbed Workspace for authenticated learners
    tab_dashboard, tab_planner, tab_quiz, tab_tutor = st.tabs(
        [
            "📊 Tổng quan",
            "📅 Lộ trình học",
            "📝 Luyện thi TOEIC",
            "🤖 Gia sư AI",
        ]
    )

    with tab_dashboard:
        render_dashboard_interface(API_BASE_URL)

    with tab_planner:
        render_study_plan_interface(API_BASE_URL)

    with tab_quiz:
        render_quiz_interface(API_BASE_URL)

    with tab_tutor:
        render_tutor_interface(API_BASE_URL)

    st.divider()
    render_backend_status_footer()


if __name__ == "__main__":
    main()
