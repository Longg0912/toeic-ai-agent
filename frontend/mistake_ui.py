"""Streamlit UI for the TOEIC Mistake Notebook and Mistake Drill."""

from __future__ import annotations

import re
from typing import Any

import httpx
import streamlit as st

from frontend.auth_ui import TOKEN_KEY

DRILL_SESSION_KEY = "toeic_mistake_drill_session"
DRILL_RESULT_KEY = "toeic_mistake_drill_result"


def _auth_headers() -> dict[str, str] | None:
    token = st.session_state.get(TOKEN_KEY)
    if not isinstance(token, str) or not token.strip():
        return None
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }


def _api_request(
    method: str,
    api_base_url: str,
    endpoint: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[dict[str, Any] | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để sử dụng Sổ tay lỗi sai."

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


def _download_mistake_report(
    api_base_url: str,
    *,
    export_format: str,
    part: int | None,
    status_filter: str,
) -> tuple[bytes | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để xuất báo cáo."
    params: dict[str, Any] = {
        "format": export_format,
        "status": status_filter,
    }
    if part is not None:
        params["part"] = part

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=30.0,
            trust_env=False,
        ) as client:
            response = client.get(
                "/mistakes/export",
                params=params,
                headers={"Authorization": headers["Authorization"]},
            )
    except httpx.RequestError:
        return None, "Không thể kết nối tới FastAPI Backend."

    if response.status_code >= 400:
        return None, f"Xuất báo cáo thất bại (HTTP {response.status_code})."
    return response.content, None


def _render_passage_box(passage: dict[str, Any] | None) -> None:
    if not isinstance(passage, dict):
        return
    title = passage.get("title")
    content = passage.get("content", "")
    with st.container(border=True):
        if title:
            st.markdown(f"**{title}**")
        st.write(content)


def _render_mistake_list_tab(api_base_url: str) -> None:
    col_part, col_status = st.columns(2)
    with col_part:
        part_choice = st.selectbox(
            "Lọc theo Part",
            options=["Tất cả", "Part 5", "Part 6", "Part 7"],
            key="mistake_filter_part",
        )
    with col_status:
        status_choice = st.selectbox(
            "Trạng thái",
            options=["Chưa khắc phục", "Đã khắc phục", "Tất cả"],
            key="mistake_filter_status",
        )

    part_map = {"Tất cả": None, "Part 5": 5, "Part 6": 6, "Part 7": 7}
    status_map = {
        "Chưa khắc phục": "unresolved",
        "Đã khắc phục": "resolved",
        "Tất cả": "all",
    }

    params: dict[str, Any] = {
        "status": status_map[status_choice],
        "limit": 50,
    }
    if part_map[part_choice] is not None:
        params["part"] = part_map[part_choice]

    data, error = _api_request("GET", api_base_url, "/mistakes", params=params)
    if error:
        st.error(error)
        return

    items = (data or {}).get("items", [])
    if not items:
        st.info("Chưa có câu lỗi sai nào trong mục này.")
        return

    st.caption(f"Hiển thị {len(items)} / {data.get('total', len(items))} câu.")

    with st.expander("Xuất báo cáo ôn tập lỗi sai (Word / In PDF / Markdown)", expanded=False):
        st.caption(
            "Chọn định dạng cần tạo để tải toàn bộ câu hỏi theo bộ lọc hiện tại về máy."
        )
        ex_c1, ex_c2, ex_c3 = st.columns(3)
        current_part = part_map[part_choice]
        current_status = status_map[status_choice]
        export_cache = st.session_state.get("toeic_mistake_export_cache", {})
        if not isinstance(export_cache, dict):
            export_cache = {}

        specs = [
            (ex_c1, "docx", "Tạo file Word (.docx)", "Tải file Word (.docx)", "toeic_mistake_notebook.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            (ex_c2, "html", "Tạo bản in PDF (.html)", "Tải bản in PDF (.html)", "toeic_mistake_notebook_print.html", "text/html"),
            (ex_c3, "md", "Tạo Markdown (.md)", "Tải Markdown (.md)", "toeic_mistake_notebook.md", "text/markdown"),
        ]
        for col, fmt, gen_label, dl_label, fname, mime in specs:
            cache_k = f"{fmt}:{current_part}:{current_status}"
            with col:
                if cache_k not in export_cache:
                    if st.button(gen_label, key=f"mistake_gen_{cache_k}", use_container_width=True):
                        file_bytes, f_err = _download_mistake_report(
                            api_base_url,
                            export_format=fmt,
                            part=current_part,
                            status_filter=current_status,
                        )
                        if f_err:
                            st.error(f_err)
                        elif file_bytes is not None:
                            export_cache[cache_k] = file_bytes
                            st.session_state["toeic_mistake_export_cache"] = export_cache
                            st.rerun()
                else:
                    st.download_button(
                        dl_label,
                        data=export_cache[cache_k],
                        file_name=fname,
                        mime=mime,
                        key=f"mistake_dl_{cache_k}",
                        type="primary",
                        use_container_width=True,
                    )

    for idx, item in enumerate(items, start=1):
        status_label = "Đã khắc phục" if item.get("is_resolved") else "Cần ôn lại"
        header = (
            f"Câu #{item['question_id']} · Part {item['part']} · "
            f"Sai {item['wrong_count']} lần · {status_label}"
        )
        with st.expander(header, expanded=(idx <= 2)):
            _render_passage_box(item.get("passage"))
            st.markdown(f"**Câu hỏi:** {item.get('content', '')}")

            for opt in item.get("options", []):
                key = opt.get("option_key", "")
                text = opt.get("content", "")
                marker = ""
                if key == item.get("correct_option_key"):
                    marker = " (Đáp án đúng)"
                elif key == item.get("last_selected_option_key"):
                    marker = " (Bạn đã chọn)"
                st.write(f"- **{key}.** {text}{marker}")

            explanation = item.get("explanation")
            if explanation and not re.search(r"[一-鿿]", explanation):
                st.markdown("**Giải thích:**")
                st.write(explanation)

            skills = item.get("skill_codes") or []
            if skills:
                st.caption("Kỹ năng: " + ", ".join(skills))

            qid = item["question_id"]
            ai_expl_store = st.session_state.get("toeic_mistake_ai_expl", {})
            if not isinstance(ai_expl_store, dict):
                ai_expl_store = {}

            if qid in ai_expl_store:
                st.markdown("**Giải thích từ Gia sư Gemini:**")
                st.info(ai_expl_store[qid])
            elif st.button(
                "Giải thích bằng Gemini",
                key=f"mistake_explain_{qid}_{idx}",
                use_container_width=True,
            ):
                with st.spinner("Gia sư AI đang phân tích câu hỏi..."):
                    resp_data, expl_err = _api_request(
                        "POST",
                        api_base_url,
                        "/tutor/explain",
                        json_body={"question_id": qid},
                        timeout=45.0,
                    )
                if expl_err:
                    st.error(expl_err)
                elif resp_data and resp_data.get("explanation"):
                    ai_expl_store[qid] = resp_data["explanation"]
                    st.session_state["toeic_mistake_ai_expl"] = ai_expl_store
                    st.rerun()

            reason_labels = {
                "": "Chưa phân loại nguyên nhân",
                "careless_reading": "Đọc ẩu / Sót từ khóa",
                "vocabulary_gap": "Thiếu từ vựng",
                "grammar_gap": "Hổng ngữ pháp",
                "paraphrase_trap": "Bẫy paraphrase / Suy luận",
                "time_pressure": "Áp lực thời gian / Khoanh vội",
                "other": "Lý do khác",
            }
            reason_codes = list(reason_labels.keys())
            cur_reason = item.get("reason_tag") or ""
            if cur_reason not in reason_codes:
                cur_reason = ""

            st.divider()
            rn_c1, rn_c2, rn_c3 = st.columns([1.4, 2.2, 0.9])
            with rn_c1:
                chosen_reason = st.selectbox(
                    "Nguyên nhân sai",
                    options=reason_codes,
                    index=reason_codes.index(cur_reason),
                    format_func=lambda k: reason_labels[k],
                    key=f"mistake_reason_{qid}_{idx}",
                )
            with rn_c2:
                note_val = st.text_input(
                    "Ghi chú rút kinh nghiệm",
                    value=item.get("personal_note") or "",
                    placeholder="Ví dụ: Chú ý từ phủ định NOT trong câu hỏi...",
                    key=f"mistake_note_{qid}_{idx}",
                )
            with rn_c3:
                st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
                if st.button(
                    "Lưu ghi chú",
                    key=f"mistake_save_note_{qid}_{idx}",
                    use_container_width=True,
                ):
                    _, n_err = _api_request(
                        "PUT",
                        api_base_url,
                        f"/mistakes/{qid}/note",
                        json_body={
                            "reason_tag": chosen_reason or None,
                            "personal_note": note_val.strip() or None,
                        },
                    )
                    if n_err:
                        st.error(n_err)
                    else:
                        st.success("Đã lưu ghi chú lỗi sai.")


def _render_mistake_drill_tab(api_base_url: str) -> None:
    drill_session = st.session_state.get(DRILL_SESSION_KEY)
    drill_result = st.session_state.get(DRILL_RESULT_KEY)

    if drill_session is None:
        st.markdown("#### Tạo bài ôn tập từ các câu làm sai")
        col_count, col_part, col_opt = st.columns([1.2, 1.2, 1.6])
        with col_count:
            question_count = st.slider(
                "Số câu ôn tập",
                min_value=1,
                max_value=20,
                value=10,
                key="mistake_drill_count",
            )
        with col_part:
            part_label = st.selectbox(
                "Chọn Part",
                options=["Tất cả", "Part 5", "Part 6", "Part 7"],
                key="mistake_drill_part",
            )
        with col_opt:
            st.markdown("<div style='height: 1.7rem;'></div>", unsafe_allow_html=True)
            include_resolved = st.checkbox(
                "Bao gồm cả câu đã khắc phục",
                value=False,
                key="mistake_drill_include_resolved",
            )

        part_map = {"Tất cả": None, "Part 5": 5, "Part 6": 6, "Part 7": 7}

        if st.button(
            "Bắt đầu ôn tập",
            key="mistake_drill_start_btn",
            type="primary",
            use_container_width=True,
        ):
            payload: dict[str, Any] = {
                "question_count": question_count,
                "include_resolved": include_resolved,
            }
            if part_map[part_label] is not None:
                payload["part"] = part_map[part_label]

            data, error = _api_request(
                "POST",
                api_base_url,
                "/mistakes/drill",
                json_body=payload,
            )
            if error:
                st.warning(error)
            else:
                st.session_state[DRILL_SESSION_KEY] = data
                st.session_state.pop(DRILL_RESULT_KEY, None)
                st.rerun()
        return

    # Active drill or submitted drill result
    session_id = drill_session["session_id"]
    items = drill_session.get("items", [])

    if drill_result is None:
        st.markdown(
            f"#### Đang ôn tập lỗi sai (Phiên #{session_id} · {len(items)} câu)"
        )
        with st.form(f"mistake_drill_form_{session_id}"):
            selected_answers: dict[int, str] = {}
            for item in items:
                st.markdown(f"**Câu {item['position']} (Part {item['part']}):**")
                _render_passage_box(item.get("passage"))
                st.write(item.get("content", ""))

                options = item.get("options", [])
                option_keys = [opt["option_key"] for opt in options]
                option_labels = {
                    opt["option_key"]: f"{opt['option_key']}. {opt['content']}"
                    for opt in options
                }
                choice = st.radio(
                    f"Chọn đáp án câu {item['position']}",
                    options=option_keys,
                    format_func=lambda k, labels=option_labels: labels[k],
                    index=None,
                    key=f"drill_q_{session_id}_{item['quiz_item_id']}",
                    label_visibility="collapsed",
                )
                if choice is not None:
                    selected_answers[item["quiz_item_id"]] = choice
                st.divider()

            col_sub, col_cancel = st.columns([2, 1])
            with col_sub:
                submitted = st.form_submit_button(
                    "Nộp bài ôn tập",
                    type="primary",
                    use_container_width=True,
                )
            with col_cancel:
                cancelled = st.form_submit_button(
                    "Hủy phiên",
                    use_container_width=True,
                )

        if cancelled:
            st.session_state.pop(DRILL_SESSION_KEY, None)
            st.session_state.pop(DRILL_RESULT_KEY, None)
            st.rerun()

        if submitted:
            if len(selected_answers) != len(items):
                st.error("Vui lòng chọn đáp án cho tất cả các câu trước khi nộp bài.")
                return

            payload = {
                "answers": [
                    {
                        "quiz_item_id": item["quiz_item_id"],
                        "selected_option_key": selected_answers[item["quiz_item_id"]],
                    }
                    for item in items
                ]
            }
            result, error = _api_request(
                "POST",
                api_base_url,
                f"/quiz-sessions/{session_id}/submit",
                json_body=payload,
            )
            if error:
                st.error(error)
            else:
                st.session_state[DRILL_RESULT_KEY] = result
                st.rerun()
        return

    # Show submitted drill result
    correct_count = drill_result.get("correct_count", 0)
    total_questions = drill_result.get("total_questions", 0)
    accuracy = drill_result.get("accuracy_percent", 0.0)

    st.success(
        f"Hoàn thành ôn tập: đúng {correct_count}/{total_questions} câu ({accuracy}%). "
        "Các câu trả lời đúng đã tự động chuyển sang trạng thái Đã khắc phục."
    )

    for res_item in drill_result.get("items", []):
        verdict = "Đúng" if res_item.get("is_correct") else "Sai"
        with st.container(border=True):
            st.markdown(
                f"**Câu {res_item['position']} (Part {res_item['part']}) — {verdict}**"
            )
            st.write(res_item.get("content", ""))
            st.write(
                f"Bạn chọn: **{res_item.get('selected_option_key')}** · "
                f"Đáp án đúng: **{res_item.get('correct_option_key')}**"
            )
            explanation = res_item.get("explanation")
            if explanation and not re.search(r"[一-鿿]", explanation):
                st.write(explanation)

    if st.button(
        "Quay lại Sổ tay lỗi sai",
        key="mistake_drill_done_btn",
        type="primary",
        use_container_width=True,
    ):
        st.session_state.pop(DRILL_SESSION_KEY, None)
        st.session_state.pop(DRILL_RESULT_KEY, None)
        st.rerun()


def render_mistake_interface(api_base_url: str) -> None:
    """Render the TOEIC Mistake Notebook & Mistake Drill workspace."""
    st.header("Sổ tay lỗi sai")
    st.caption(
        "Tự động tổng hợp các câu bạn từng làm sai để xem lại và tạo đề ôn tập nhanh."
    )

    summary, error = _api_request("GET", api_base_url, "/mistakes/summary")
    if error:
        st.error(error)
        return

    summary = summary or {}
    unresolved = summary.get("unresolved_count", 0)
    resolved = summary.get("resolved_count", 0)
    total = summary.get("total_mistakes", 0)
    unres_part = summary.get("unresolved_by_part", {})

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Cần ôn lại", unresolved)
    m2.metric("Đã khắc phục", resolved)
    m3.metric("Tổng câu từng sai", total)
    m4.metric(
        "Cần ôn (P5 / P6 / P7)",
        f"{unres_part.get('part_5', 0)} / {unres_part.get('part_6', 0)} / {unres_part.get('part_7', 0)}",
    )

    weak_skills = summary.get("top_weak_skills") or []
    if weak_skills:
        skill_text = " · ".join(
            f"{s['skill_code']} ({s['mistake_count']})" for s in weak_skills
        )
        st.caption(f"Nhóm kỹ năng hay sai nhất: {skill_text}")

    st.divider()

    tab_drill, tab_list = st.tabs(["Ôn tập lỗi sai", "Danh sách lỗi sai"])
    with tab_drill:
        _render_mistake_drill_tab(api_base_url)
    with tab_list:
        _render_mistake_list_tab(api_base_url)
