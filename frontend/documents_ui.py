"""Streamlit UI for Personal RAG documents (upload, preview, search, delete)."""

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


def _doc_request(
    method: str,
    api_base_url: str,
    endpoint: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[dict[str, Any] | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để quản lý Tài liệu cá nhân."

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=30.0,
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


def _upload_document(
    api_base_url: str,
    *,
    filename: str,
    file_bytes: bytes,
    content_type: str,
    title: str,
) -> tuple[dict[str, Any] | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để tải tài liệu."

    data = {"title": title} if title.strip() else {}
    files = {
        "file": (filename, file_bytes, content_type or "application/octet-stream")
    }

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=60.0,
            trust_env=False,
        ) as client:
            response = client.post(
                "/documents/personal/upload",
                data=data,
                files=files,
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
        return None, f"Tải tài liệu thất bại (HTTP {response.status_code})."

    try:
        return response.json(), None
    except ValueError:
        return None, "Phản hồi từ Backend không hợp lệ."


def _render_library_tab(api_base_url: str, docs: list[dict[str, Any]]) -> None:
    st.markdown("#### Tải lên tài liệu học tập mới")
    with st.form("personal_doc_upload_form", clear_on_submit=True):
        title = st.text_input(
            "Tiêu đề tài liệu (tùy chọn)",
            placeholder="Ví dụ: Ghi chú Ngữ pháp Part 5 - Mệnh đề quan hệ",
        )
        uploaded_file = st.file_uploader(
            "Chọn tệp (PDF, DOCX, TXT, MD, HTML — tối đa 10 MB)",
            type=["pdf", "docx", "txt", "md", "html"],
            key="personal_doc_file_uploader",
        )
        submitted = st.form_submit_button(
            "Tải lên và lập chỉ mục",
            type="primary",
            use_container_width=True,
        )

    if submitted:
        if uploaded_file is None:
            st.error("Vui lòng chọn một tệp tài liệu trước khi tải lên.")
        else:
            with st.spinner("Đang trích xuất nội dung và chia đoạn kiến thức..."):
                created, err = _upload_document(
                    api_base_url,
                    filename=uploaded_file.name,
                    file_bytes=uploaded_file.getvalue(),
                    content_type=uploaded_file.type or "application/octet-stream",
                    title=title,
                )
            if err:
                st.error(err)
            else:
                st.success(
                    f"Đã lập chỉ mục '{(created or {}).get('title')}' "
                    f"({(created or {}).get('chunk_count', 0)} đoạn kiến thức). "
                    "Gia sư AI có thể tra cứu tài liệu này ngay bây giờ."
                )
                st.rerun()

    st.divider()
    st.markdown("#### Danh sách tài liệu cá nhân")

    if not docs:
        st.info(
            "Bạn chưa tải lên tài liệu nào. Hãy tải ghi chú ngữ pháp hoặc từ vựng "
            "để Gia sư AI có thể tra cứu và trích dẫn trực tiếp khi giải bài."
        )
        return

    for doc in docs:
        doc_id = doc["id"]
        header = (
            f"{doc['title']} · {doc['document_type'].upper()} · "
            f"{doc['chunk_count']} đoạn · {doc['processing_status']}"
        )
        with st.expander(header, expanded=False):
            st.caption(f"Tệp gốc: {doc['original_filename']} · ID: {doc_id}")

            col_quiz, col_prev, col_del = st.columns([1.6, 1.5, 0.9])
            with col_quiz:
                gen_quiz_clicked = st.button(
                    "Tạo 5 câu ôn tập (AI)",
                    key=f"doc_gen_quiz_btn_{doc_id}",
                    type="primary",
                    disabled=int(doc.get("chunk_count", 0)) <= 0,
                    use_container_width=True,
                )
            with col_prev:
                preview_clicked = st.button(
                    "Xem trước các đoạn",
                    key=f"doc_preview_btn_{doc_id}",
                    use_container_width=True,
                )
            with col_del:
                delete_clicked = st.button(
                    "Xóa",
                    key=f"doc_delete_btn_{doc_id}",
                    use_container_width=True,
                )

            if gen_quiz_clicked:
                with st.spinner("Gemini đang tạo 5 câu hỏi trắc nghiệm từ tài liệu của bạn..."):
                    quiz_data, q_err = _doc_request(
                        "POST",
                        api_base_url,
                        f"/documents/personal/{doc_id}/generate-quiz",
                        json_body={"question_count": 5},
                        timeout=60.0,
                    )
                if q_err:
                    st.error(q_err)
                elif quiz_data:
                    st.session_state[ACTIVE_QUIZ_KEY] = quiz_data
                    st.session_state[RESULT_KEY] = None
                    st.session_state[DETAIL_KEY] = None
                    st.session_state["toeic_active_nav"] = "quiz"
                    st.rerun()

            confirm_doc_del_key = f"doc_confirm_del_{doc_id}"
            if delete_clicked:
                st.session_state[confirm_doc_del_key] = True
                st.rerun()

            if st.session_state.get(confirm_doc_del_key):
                st.warning(f"Xác nhận xóa tài liệu '{doc['title']}'?")
                cd1, cd2 = st.columns(2)
                if cd1.button(
                    "Xác nhận xóa",
                    key=f"doc_confirm_del_yes_{doc_id}",
                    type="primary",
                    use_container_width=True,
                ):
                    st.session_state.pop(confirm_doc_del_key, None)
                    _, err = _doc_request(
                        "DELETE",
                        api_base_url,
                        f"/documents/personal/{doc_id}",
                    )
                    if err:
                        st.error(err)
                    else:
                        st.rerun()
                if cd2.button(
                    "Hủy",
                    key=f"doc_confirm_del_no_{doc_id}",
                    use_container_width=True,
                ):
                    st.session_state.pop(confirm_doc_del_key, None)
                    st.rerun()

            if preview_clicked:
                chunk_data, err = _doc_request(
                    "GET",
                    api_base_url,
                    f"/documents/personal/{doc_id}/chunks",
                    params={"limit": 20},
                )
                if err:
                    st.error(err)
                else:
                    for ch in (chunk_data or {}).get("items", []):
                        page_info = (
                            f" · Trang {ch['page_number']}"
                            if ch.get("page_number")
                            else ""
                        )
                        with st.container(border=True):
                            st.caption(f"Đoạn #{ch['chunk_index'] + 1}{page_info}")
                            st.write(ch["content"])


def _render_search_tab(api_base_url: str, docs: list[dict[str, Any]]) -> None:
    st.markdown("#### Tra cứu trực tiếp trong tài liệu cá nhân")
    st.caption(
        "Kiểm tra nhanh các đoạn kiến thức mà Gia sư AI sẽ trích dẫn khi bạn đặt câu hỏi."
    )

    if not docs:
        st.info("Hãy tải lên ít nhất một tài liệu ở tab 'Tài liệu của tôi' để tra cứu.")
        return

    with st.form("personal_doc_search_form"):
        c_q, c_doc, c_k = st.columns([2.4, 1.4, 0.8])
        with c_q:
            query = st.text_input(
                "Từ khóa hoặc câu hỏi",
                placeholder="Ví dụ: câu điều kiện loại 2, giới từ chỉ thời gian...",
            )
        with c_doc:
            doc_options = [("Tất cả tài liệu", None)] + [
                (d["title"], d["id"]) for d in docs
            ]
            selected = st.selectbox(
                "Phạm vi",
                options=doc_options,
                format_func=lambda pair: pair[0],
            )
        with c_k:
            top_k = st.selectbox("Số đoạn", options=[3, 5, 8], index=1)

        search_submitted = st.form_submit_button(
            "Tìm kiếm",
            type="primary",
            use_container_width=True,
        )

    if not search_submitted:
        return

    if not query.strip():
        st.error("Vui lòng nhập từ khóa cần tìm.")
        return

    payload: dict[str, Any] = {
        "query": query.strip(),
        "top_k": top_k,
    }
    if selected[1] is not None:
        payload["document_id"] = selected[1]

    data, err = _doc_request(
        "POST",
        api_base_url,
        "/documents/personal/search",
        json_body=payload,
    )
    if err:
        st.error(err)
        return

    hits = (data or {}).get("hits", [])
    if not hits:
        st.warning("Không tìm thấy đoạn kiến thức phù hợp trong tài liệu cá nhân.")
        return

    st.caption(f"Tìm thấy {len(hits)} đoạn liên quan nhất:")
    for idx, hit in enumerate(hits, start=1):
        page_label = f" · Trang {hit['page_number']}" if hit.get("page_number") else ""
        with st.container(border=True):
            st.markdown(
                f"**{idx}. {hit['document_title']}** "
                f"(`{hit['original_filename']}`{page_label} · Đoạn #{hit['chunk_index'] + 1})"
            )
            st.write(hit["content"])


def render_documents_interface(api_base_url: str) -> None:
    """Render the Personal RAG Document workspace."""
    st.header("Tài liệu cá nhân (Personal RAG)")
    st.caption(
        "Tải lên ghi chú ngữ pháp, PDF, DOCX hoặc tài liệu tự học để Gia sư AI tra cứu và trích dẫn riêng cho bạn."
    )

    data, error = _doc_request("GET", api_base_url, "/documents/personal")
    if error:
        st.error(error)
        return

    data = data or {}
    docs = data.get("items", [])

    m1, m2, m3 = st.columns(3)
    m1.metric("Tài liệu đã tải lên", data.get("total", 0))
    m2.metric("Tổng đoạn kiến thức", data.get("total_chunks", 0))
    m3.metric("Định dạng hỗ trợ", "PDF · DOCX · TXT · MD · HTML")

    st.divider()

    tab_lib, tab_search = st.tabs(["Tài liệu của tôi", "Tra cứu nhanh"])
    with tab_lib:
        _render_library_tab(api_base_url, docs)
    with tab_search:
        _render_search_tab(api_base_url, docs)
