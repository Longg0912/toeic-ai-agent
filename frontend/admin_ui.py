"""Streamlit Admin Panel for user management, question review, and system stats."""

from __future__ import annotations

from typing import Any

import httpx
import streamlit as st

from frontend.auth_ui import TOKEN_KEY


def _auth_headers() -> dict[str, str] | None:
    token = st.session_state.get(TOKEN_KEY)
    if not isinstance(token, str) or not token.strip():
        return None
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }


def _admin_request(
    method: str,
    api_base_url: str,
    endpoint: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập bằng tài khoản quản trị."

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=20.0,
            trust_env=False,
        ) as client:
            response = client.request(
                method,
                endpoint,
                params=params,
                json=json_body,
                headers=headers,
            )
    except httpx.RequestError:
        return None, "Không thể kết nối tới FastAPI Backend."

    if response.status_code == 403:
        return None, "Bạn không có quyền truy cập khu vực quản trị."

    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
            if isinstance(detail, str):
                return None, detail
        except Exception:
            pass
        return None, f"Yêu cầu thất bại (HTTP {response.status_code})."

    try:
        return response.json(), None
    except ValueError:
        return None, "Phản hồi từ Backend không hợp lệ."


def _render_overview_tab(api_base_url: str) -> None:
    data, error = _admin_request("GET", api_base_url, "/admin/overview")
    if error:
        st.error(error)
        return

    data = data or {}
    by_part = data.get("questions_by_part", {})
    by_status = data.get("questions_by_review_status", {})

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Tổng tài khoản", data.get("total_users", 0))
    c2.metric("Đang hoạt động", data.get("active_users", 0))
    c3.metric("Quản trị viên", data.get("admin_users", 0))
    c4.metric("Bài thi đã nộp", data.get("submitted_quiz_sessions", 0))

    st.divider()

    q1, q2, q3, q4 = st.columns(4)
    q1.metric("Tổng câu hỏi", data.get("total_questions", 0))
    q2.metric("Câu hỏi AI sinh", data.get("ai_generated_questions", 0))
    q3.metric(
        "Theo Part (P5 / P6 / P7)",
        f"{by_part.get('part_5', 0)} / {by_part.get('part_6', 0)} / {by_part.get('part_7', 0)}",
    )
    q4.metric(
        "Đã duyệt / Chờ duyệt",
        f"{by_status.get('approved', 0)} / {by_status.get('pending_review', 0)}",
    )


def _render_questions_tab(api_base_url: str) -> None:
    col_part, col_status, col_source = st.columns(3)
    with col_part:
        part_choice = st.selectbox(
            "Part",
            options=["Tất cả", "Part 5", "Part 6", "Part 7"],
            key="admin_q_part",
        )
    with col_status:
        status_choice = st.selectbox(
            "Trạng thái duyệt",
            options=["Tất cả", "approved", "pending_review", "draft", "rejected"],
            key="admin_q_status",
        )
    with col_source:
        source_choice = st.selectbox(
            "Nguồn câu hỏi",
            options=["Tất cả", "ai_generated", "original", "licensed", "user_uploaded", "third_party"],
            key="admin_q_source",
        )

    part_map = {"Tất cả": None, "Part 5": 5, "Part 6": 6, "Part 7": 7}
    params: dict[str, Any] = {"limit": 50}
    if part_map[part_choice] is not None:
        params["part"] = part_map[part_choice]
    if status_choice != "Tất cả":
        params["review_status"] = status_choice
    if source_choice != "Tất cả":
        params["source_type"] = source_choice

    data, error = _admin_request("GET", api_base_url, "/admin/questions", params=params)
    if error:
        st.error(error)
        return

    items = (data or {}).get("items", [])
    st.caption(f"Hiển thị {len(items)} / {(data or {}).get('total', len(items))} câu hỏi.")

    if not items:
        st.info("Không có câu hỏi nào khớp bộ lọc.")
        return

    for q in items:
        header = (
            f"#{q['id']} · Part {q['part']} · {q['source_type']} · "
            f"Trạng thái: {q['review_status']}"
        )
        with st.expander(header, expanded=False):
            st.markdown(f"**Nội dung:** {q['content']}")
            for opt in q.get("options", []):
                mark = " (Đáp án đúng)" if opt["option_key"] == q["correct_option_key"] else ""
                st.write(f"- **{opt['option_key']}.** {opt['content']}{mark}")
            if q.get("explanation"):
                st.caption(f"Giải thích: {q['explanation']}")

            b1, b2, b3 = st.columns(3)
            with b1:
                if st.button(
                    "Duyệt (approved)",
                    key=f"admin_q_approve_{q['id']}",
                    type="primary",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/questions/{q['id']}/review",
                        json_body={"review_status": "approved"},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
            with b2:
                if st.button(
                    "Từ chối (rejected)",
                    key=f"admin_q_reject_{q['id']}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/questions/{q['id']}/review",
                        json_body={"review_status": "rejected"},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
            with b3:
                if st.button(
                    "Chờ duyệt (pending_review)",
                    key=f"admin_q_pending_{q['id']}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/questions/{q['id']}/review",
                        json_body={"review_status": "pending_review"},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()


def _render_users_tab(api_base_url: str) -> None:
    col_search, col_role = st.columns([2, 1])
    with col_search:
        search = st.text_input(
            "Tìm theo email",
            placeholder="student@example.com",
            key="admin_user_search",
        )
    with col_role:
        role_choice = st.selectbox(
            "Vai trò",
            options=["Tất cả", "student", "admin"],
            key="admin_user_role_filter",
        )

    params: dict[str, Any] = {"limit": 100}
    if search.strip():
        params["search"] = search.strip()
    if role_choice != "Tất cả":
        params["role"] = role_choice

    data, error = _admin_request("GET", api_base_url, "/admin/users", params=params)
    if error:
        st.error(error)
        return

    users = (data or {}).get("items", [])
    st.caption(f"Tổng cộng {(data or {}).get('total', len(users))} tài khoản.")

    if not users:
        st.info("Không tìm thấy tài khoản phù hợp.")
        return

    for u in users:
        status_text = "Đang hoạt động" if u["is_active"] else "Đã khóa"
        with st.container(border=True):
            c_info, c_role, c_status = st.columns([2.5, 1.2, 1.2])
            with c_info:
                st.markdown(f"**{u['email']}**")
                st.caption(f"ID: {u['id']} · Vai trò: {u['role']} · Trạng thái: {status_text}")
            with c_role:
                next_role = "student" if u["role"] == "admin" else "admin"
                role_btn_label = "Hạ xuống student" if u["role"] == "admin" else "Nâng lên admin"
                if st.button(
                    role_btn_label,
                    key=f"admin_toggle_role_{u['id']}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/users/{u['id']}",
                        json_body={"role": next_role},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
            with c_status:
                next_active = not u["is_active"]
                status_btn_label = "Khóa tài khoản" if u["is_active"] else "Mở khóa"
                if st.button(
                    status_btn_label,
                    key=f"admin_toggle_active_{u['id']}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/users/{u['id']}",
                        json_body={"is_active": next_active},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()


def render_admin_interface(api_base_url: str) -> None:
    """Render the Admin Panel workspace."""
    st.header("Quản trị hệ thống")
    st.caption("Quản lý thống kê tổng quan, kiểm duyệt câu hỏi và phân quyền tài khoản.")

    tab_overview, tab_questions, tab_users = st.tabs(
        ["Tổng quan", "Duyệt câu hỏi", "Người dùng"]
    )
    with tab_overview:
        _render_overview_tab(api_base_url)
    with tab_questions:
        _render_questions_tab(api_base_url)
    with tab_users:
        _render_users_tab(api_base_url)
