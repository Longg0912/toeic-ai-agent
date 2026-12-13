"""Streamlit Admin Workspace for system overview, question CRUD/review, and user management."""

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

    if response.status_code == 204:
        return {}, None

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


# =====================================================
# 1. Overview Page
# =====================================================


def render_admin_overview_page(api_base_url: str) -> None:
    """Render system-wide statistics for administrators."""
    st.header("Tổng quan hệ thống")
    st.caption("Theo dõi số lượng tài khoản, lượt làm bài và tình trạng ngân hàng câu hỏi.")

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
        "Đã duyệt / Chờ duyệt / Từ chối",
        f"{by_status.get('approved', 0)} / {by_status.get('pending_review', 0)} / {by_status.get('rejected', 0)}",
    )


# =====================================================
# 2. Questions Management Page
# =====================================================


def _render_create_question_form(api_base_url: str) -> None:
    st.markdown("#### Thêm câu hỏi mới vào ngân hàng đề")
    with st.form("admin_create_question_form", clear_on_submit=True):
        c_part, c_diff, c_status, c_ans = st.columns(4)
        with c_part:
            part = st.selectbox("Part", options=[5, 6, 7], index=0)
        with c_diff:
            difficulty = st.selectbox("Độ khó (1-5)", options=[1, 2, 3, 4, 5], index=2)
        with c_status:
            review_status = st.selectbox(
                "Trạng thái",
                options=["approved", "pending_review", "draft"],
                index=0,
            )
        with c_ans:
            correct_key = st.selectbox("Đáp án đúng", options=["A", "B", "C", "D"], index=0)

        content = st.text_area(
            "Nội dung câu hỏi",
            placeholder="The quarterly budget report _____ by the finance team yesterday.",
            height=90,
        )

        col_ab, col_cd = st.columns(2)
        with col_ab:
            opt_a = st.text_input("Đáp án A", placeholder="was reviewed")
            opt_b = st.text_input("Đáp án B", placeholder="reviewed")
        with col_cd:
            opt_c = st.text_input("Đáp án C", placeholder="is reviewing")
            opt_d = st.text_input("Đáp án D", placeholder="has reviewed")

        explanation = st.text_area(
            "Giải thích đáp án (tùy chọn)",
            placeholder="Câu bị động ở thì quá khứ đơn (yesterday) -> was reviewed.",
            height=80,
        )

        submitted = st.form_submit_button(
            "Tạo câu hỏi",
            type="primary",
            use_container_width=True,
        )

    if not submitted:
        return

    if not content.strip() or not all(x.strip() for x in (opt_a, opt_b, opt_c, opt_d)):
        st.error("Vui lòng nhập đầy đủ nội dung câu hỏi và 4 đáp án A, B, C, D.")
        return

    payload = {
        "part": part,
        "content": content.strip(),
        "options": [
            {"option_key": "A", "content": opt_a.strip()},
            {"option_key": "B", "content": opt_b.strip()},
            {"option_key": "C", "content": opt_c.strip()},
            {"option_key": "D", "content": opt_d.strip()},
        ],
        "correct_option_key": correct_key,
        "difficulty": difficulty,
        "explanation": explanation.strip() or None,
        "review_status": review_status,
    }
    created, err = _admin_request("POST", api_base_url, "/admin/questions", json_body=payload)
    if err:
        st.error(err)
    else:
        st.success(f"Đã thêm câu hỏi #{(created or {}).get('id')} thành công.")


def _render_question_list_section(api_base_url: str) -> None:
    col_search, col_part, col_status, col_source = st.columns([1.8, 1, 1.1, 1.1])
    with col_search:
        search = st.text_input(
            "Tìm theo nội dung",
            placeholder="Nhập từ khóa câu hỏi...",
            key="admin_q_search",
        )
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
    if search.strip():
        params["search"] = search.strip()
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
        qid = q["id"]
        header = (
            f"#{qid} · Part {q['part']} · {q['source_type']} · "
            f"Trạng thái: {q['review_status']}"
        )
        with st.expander(header, expanded=False):
            opts_by_key = {o["option_key"]: o["content"] for o in q.get("options", [])}
            with st.form(f"admin_edit_q_form_{qid}"):
                new_content = st.text_area(
                    "Nội dung câu hỏi",
                    value=q.get("content", ""),
                    key=f"edit_q_content_{qid}",
                )
                ea, eb = st.columns(2)
                with ea:
                    new_a = st.text_input("A", value=opts_by_key.get("A", ""), key=f"edit_q_a_{qid}")
                    new_b = st.text_input("B", value=opts_by_key.get("B", ""), key=f"edit_q_b_{qid}")
                with eb:
                    new_c = st.text_input("C", value=opts_by_key.get("C", ""), key=f"edit_q_c_{qid}")
                    new_d = st.text_input("D", value=opts_by_key.get("D", ""), key=f"edit_q_d_{qid}")

                c1, c2, c3 = st.columns(3)
                ans_options = ["A", "B", "C", "D"]
                status_options = ["approved", "pending_review", "draft", "rejected"]
                with c1:
                    new_correct = st.selectbox(
                        "Đáp án đúng",
                        options=ans_options,
                        index=ans_options.index(q["correct_option_key"])
                        if q.get("correct_option_key") in ans_options
                        else 0,
                        key=f"edit_q_ans_{qid}",
                    )
                with c2:
                    new_diff = st.selectbox(
                        "Độ khó",
                        options=[1, 2, 3, 4, 5],
                        index=(q["difficulty"] - 1)
                        if isinstance(q.get("difficulty"), int) and 1 <= q["difficulty"] <= 5
                        else 2,
                        key=f"edit_q_diff_{qid}",
                    )
                with c3:
                    new_status = st.selectbox(
                        "Trạng thái duyệt",
                        options=status_options,
                        index=status_options.index(q["review_status"])
                        if q.get("review_status") in status_options
                        else 0,
                        key=f"edit_q_status_{qid}",
                    )

                new_exp = st.text_area(
                    "Giải thích",
                    value=q.get("explanation") or "",
                    key=f"edit_q_exp_{qid}",
                )

                save_btn = st.form_submit_button(
                    "Lưu thay đổi",
                    type="primary",
                    use_container_width=True,
                )

            if save_btn:
                payload = {
                    "content": new_content.strip(),
                    "options": [
                        {"option_key": "A", "content": new_a.strip()},
                        {"option_key": "B", "content": new_b.strip()},
                        {"option_key": "C", "content": new_c.strip()},
                        {"option_key": "D", "content": new_d.strip()},
                    ],
                    "correct_option_key": new_correct,
                    "difficulty": new_diff,
                    "explanation": new_exp.strip(),
                    "review_status": new_status,
                }
                _, err = _admin_request(
                    "PATCH",
                    api_base_url,
                    f"/admin/questions/{qid}",
                    json_body=payload,
                )
                if err:
                    st.error(err)
                else:
                    st.success(f"Đã cập nhật câu hỏi #{qid}.")
                    st.rerun()

            b1, b2, b3 = st.columns(3)
            with b1:
                if st.button(
                    "Duyệt nhanh (approved)",
                    key=f"admin_q_approve_{qid}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/questions/{qid}/review",
                        json_body={"review_status": "approved"},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
            with b2:
                if st.button(
                    "Từ chối (rejected)",
                    key=f"admin_q_reject_{qid}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/questions/{qid}/review",
                        json_body={"review_status": "rejected"},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
            with b3:
                if st.button(
                    "Xóa câu hỏi",
                    key=f"admin_q_delete_{qid}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "DELETE",
                        api_base_url,
                        f"/admin/questions/{qid}",
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()


def _render_ai_generate_questions_section(api_base_url: str) -> None:
    """Allow Admins to generate a batch of Part 5 questions into pending_review for approval."""
    st.markdown("#### Sinh lô câu hỏi Part 5 bằng Gemini (Lưu ở trạng thái Chờ duyệt)")
    st.caption(
        "Mọi câu hỏi do AI sinh đều tự động lưu ở trạng thái pending_review và ẩn khỏi học viên "
        "cho đến khi Quản trị viên kiểm tra và bấm Duyệt ở tab 'Danh sách & Kiểm duyệt'."
    )

    skills_data, skills_err = _admin_request("GET", api_base_url, "/admin/skills")
    skill_options: list[tuple[str, str | None]] = [("Tổng hợp Part 5 (mọi kỹ năng)", None)]
    if not skills_err and skills_data:
        for s in skills_data.get("items", []):
            skill_options.append((f"{s['name']} ({s['code']})", s["code"]))

    with st.form("admin_ai_generate_questions_form"):
        c1, c2 = st.columns([2, 1])
        with c1:
            selected_skill = st.selectbox(
                "Chủ điểm kỹ năng",
                options=skill_options,
                format_func=lambda pair: pair[0],
            )
        with c2:
            count = st.slider("Số lượng câu cần sinh", min_value=1, max_value=10, value=3)

        verify_with_ai = st.checkbox(
            "Bật kiểm chứng đáp án độc lập bằng AI (chỉ giữ lại câu có duy nhất 1 đáp án đúng)",
            value=True,
        )
        submitted = st.form_submit_button(
            "Sinh lô câu hỏi chờ duyệt",
            type="primary",
            use_container_width=True,
        )

    if not submitted:
        return

    with st.spinner("Gemini đang biên soạn và kiểm chứng câu hỏi..."):
        result, err = _admin_request(
            "POST",
            api_base_url,
            "/admin/questions/generate",
            json_body={
                "skill_code": selected_skill[1],
                "count": int(count),
                "verify_with_ai": bool(verify_with_ai),
            },
        )

    if err:
        st.error(err)
        return

    result = result or {}
    created_count = int(result.get("created_count", 0))
    if created_count == 0:
        st.warning(
            "Không sinh được câu hỏi hợp lệ nào (kiểm tra GEMINI_API_KEY hoặc thử giảm bộ lọc)."
        )
        return

    st.success(
        f"Đã sinh {created_count}/{result.get('requested_count', count)} câu hỏi ở trạng thái "
        "pending_review. Chuyển sang tab 'Danh sách & Kiểm duyệt' (lọc pending_review) để duyệt."
    )
    for q in result.get("items", []):
        with st.container(border=True):
            st.markdown(f"**ID #{q['id']} · Part {q['part']} · Đáp án đề xuất: {q['correct_option_key']}**")
            st.write(q["content"])
            for opt in q.get("options", []):
                st.write(f"- **{opt['option_key']}.** {opt['content']}")
            if q.get("explanation"):
                st.caption(f"Giải thích: {q['explanation']}")


def render_admin_questions_page(api_base_url: str) -> None:
    """Render full question management workspace."""
    st.header("Quản lý câu hỏi")
    st.caption("Tìm kiếm, chỉnh sửa, kiểm duyệt câu hỏi AI sinh và bổ sung câu hỏi mới.")

    tab_list, tab_create, tab_ai = st.tabs(
        ["Danh sách & Kiểm duyệt", "Thêm câu hỏi mới", "Sinh câu hỏi AI (Chờ duyệt)"]
    )
    with tab_list:
        _render_question_list_section(api_base_url)
    with tab_create:
        _render_create_question_form(api_base_url)
    with tab_ai:
        _render_ai_generate_questions_section(api_base_url)


# =====================================================
# 3. Users Management Page
# =====================================================


def _render_create_user_form(api_base_url: str) -> None:
    st.markdown("#### Tạo tài khoản mới")
    with st.form("admin_create_user_form", clear_on_submit=True):
        email = st.text_input("Email", placeholder="user@example.com")
        password = st.text_input(
            "Mật khẩu (tối thiểu 12 ký tự)",
            type="password",
            placeholder="Nhập mật khẩu khởi tạo",
        )
        c_role, c_active = st.columns(2)
        with c_role:
            role = st.selectbox("Vai trò", options=["student", "admin"], index=0)
        with c_active:
            st.markdown("<div style='height: 1.7rem;'></div>", unsafe_allow_html=True)
            is_active = st.checkbox("Kích hoạt ngay", value=True)

        submitted = st.form_submit_button(
            "Tạo tài khoản",
            type="primary",
            use_container_width=True,
        )

    if not submitted:
        return

    cleaned_email = email.strip()
    if not cleaned_email or "@" not in cleaned_email:
        st.error("Vui lòng nhập email hợp lệ.")
        return
    if not 12 <= len(password) <= 128:
        st.error("Mật khẩu phải có từ 12 đến 128 ký tự.")
        return

    created, err = _admin_request(
        "POST",
        api_base_url,
        "/admin/users",
        json_body={
            "email": cleaned_email,
            "password": password,
            "role": role,
            "is_active": is_active,
        },
    )
    if err:
        st.error(err)
    else:
        st.success(f"Đã tạo tài khoản {(created or {}).get('email')} ({role}).")


def _render_user_list_section(api_base_url: str) -> None:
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
        uid = u["id"]
        status_text = "Đang hoạt động" if u["is_active"] else "Đã khóa"
        role_label = "Quản trị viên" if u["role"] == "admin" else "Học viên"
        with st.container(border=True):
            c_info, c_role, c_status = st.columns([2.4, 1.3, 1.3])
            with c_info:
                st.markdown(f"**{u['email']}**")
                st.caption(f"ID: {uid} · {role_label} ({u['role']}) · {status_text}")
            with c_role:
                next_role = "student" if u["role"] == "admin" else "admin"
                role_btn_label = "Hạ xuống student" if u["role"] == "admin" else "Nâng lên admin"
                if st.button(
                    role_btn_label,
                    key=f"admin_toggle_role_{uid}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/users/{uid}",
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
                    key=f"admin_toggle_active_{uid}",
                    use_container_width=True,
                ):
                    _, err = _admin_request(
                        "PATCH",
                        api_base_url,
                        f"/admin/users/{uid}",
                        json_body={"is_active": next_active},
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()

            with st.expander("Đặt lại mật khẩu trực tiếp", expanded=False):
                with st.form(f"admin_reset_pw_form_{uid}", clear_on_submit=True):
                    new_pw = st.text_input(
                        "Mật khẩu mới (tối thiểu 12 ký tự)",
                        type="password",
                        key=f"admin_reset_pw_input_{uid}",
                    )
                    ok = st.form_submit_button("Cập nhật mật khẩu", use_container_width=True)
                if ok:
                    if not 12 <= len(new_pw) <= 128:
                        st.error("Mật khẩu phải có từ 12 đến 128 ký tự.")
                    else:
                        resp, err = _admin_request(
                            "POST",
                            api_base_url,
                            f"/admin/users/{uid}/reset-password",
                            json_body={"new_password": new_pw},
                        )
                        if err:
                            st.error(err)
                        else:
                            st.success((resp or {}).get("message", "Đã đặt lại mật khẩu."))


def render_admin_users_page(api_base_url: str) -> None:
    """Render full user management workspace."""
    st.header("Quản lý người dùng")
    st.caption("Tạo tài khoản mới, phân quyền, khóa/mở khóa và đặt lại mật khẩu học viên.")

    tab_list, tab_create = st.tabs(["Danh sách tài khoản", "Tạo tài khoản mới"])
    with tab_list:
        _render_user_list_section(api_base_url)
    with tab_create:
        _render_create_user_form(api_base_url)


def render_admin_interface(api_base_url: str) -> None:
    """Combined fallback admin view."""
    tab_overview, tab_questions, tab_users = st.tabs(
        ["Tổng quan", "Quản lý câu hỏi", "Quản lý người dùng"]
    )
    with tab_overview:
        render_admin_overview_page(api_base_url)
    with tab_questions:
        render_admin_questions_page(api_base_url)
    with tab_users:
        render_admin_users_page(api_base_url)
