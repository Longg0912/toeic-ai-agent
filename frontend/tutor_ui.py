"""Streamlit UI for multi-turn TOEIC AI Tutor Agent (Streaming SSE, Tool Trace, HITL & Proactive Check-in)."""

from __future__ import annotations

import hashlib
from typing import Any

import streamlit as st

from frontend.auth_ui import get_active_token
from frontend.quiz_ui import ACTIVE_QUIZ_KEY
from frontend.tutor_api_client import (
    TutorAPIClient,
    TutorAPIError,
)


# =====================================================
# Session state keys
# =====================================================

ACTIVE_SESSION_KEY = "toeic_tutor_active_session"
MESSAGES_KEY = "toeic_tutor_messages"
TOKEN_FINGERPRINT_KEY = "toeic_tutor_token_fingerprint"
SELECTOR_VERSION_KEY = "toeic_tutor_selector_version"
TRACES_BY_MSG_KEY = "toeic_tutor_traces_by_msg"
PENDING_PROMPT_KEY = "toeic_tutor_queued_prompt"


# =====================================================
# Session state helpers
# =====================================================


def _reset_chat_state() -> None:
    """Clear the local chat UI state."""

    st.session_state[ACTIVE_SESSION_KEY] = None
    st.session_state[MESSAGES_KEY] = []
    st.session_state[TRACES_BY_MSG_KEY] = {}

    st.session_state[SELECTOR_VERSION_KEY] = (
        st.session_state.get(SELECTOR_VERSION_KEY, 0) + 1
    )


def _sync_user_state(token: str) -> None:
    """Prevent cached conversations from carrying across accounts."""

    fingerprint = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    previous_fingerprint = st.session_state.get(
        TOKEN_FINGERPRINT_KEY
    )

    if previous_fingerprint != fingerprint:
        _reset_chat_state()
        st.session_state[TOKEN_FINGERPRINT_KEY] = fingerprint


def _render_tool_trace_expander(trace: list[dict[str, Any]]) -> None:
    """Render a compact, readable Agent Tool Trace block."""
    if not trace:
        return
    status_vi = {
        "completed": "Hoàn tất",
        "awaiting_confirmation": "Chờ xác nhận",
        "error": "Lỗi",
    }
    with st.expander(
        f"Nhật ký thực thi AI Agent ({len(trace)} lượt gọi công cụ)",
        expanded=False,
    ):
        for step in trace:
            kind = "Action" if step.get("is_action") else "Read"
            st_label = status_vi.get(step.get("status", ""), step.get("status", ""))
            st.markdown(
                f"- **Vòng {step.get('round', 1)} · `{step.get('tool', '')}`** "
                f"({kind} · {st_label}) — {step.get('summary', '')}"
            )


def _render_messages(
    messages: list[dict[str, Any]],
    traces_by_msg: dict[str, list[dict[str, Any]]],
) -> None:
    """Render the conversation messages and any stored tool traces."""

    if not messages:
        st.info(
            "Xin chào! Tôi là Gia sư TOEIC AI Agent. "
            "Tôi có thể phân tích điểm yếu, tra cứu kho tài liệu Dual-RAG, "
            "lưu từ vựng SRS, cập nhật điểm mục tiêu và tối ưu lộ trình học của bạn."
        )
        return

    for message in messages:
        role = message["role"]
        msg_id = str(message.get("id", ""))

        with st.chat_message(role):
            if role == "assistant" and msg_id in traces_by_msg:
                _render_tool_trace_expander(traces_by_msg[msg_id])
            st.markdown(message["content"])


def _session_label(
    session_id: int | None,
    labels: dict[int, str],
) -> str:
    if session_id is None:
        return "Hội thoại mới"

    return labels.get(
        session_id,
        f"Hội thoại #{session_id}",
    )


def _render_proactive_checkin(client: TutorAPIClient) -> None:
    """Display proactive daily check-in alerts and one-click triggers."""
    try:
        checkin = client.get_proactive_checkin()
    except (TutorAPIError, ValueError):
        return

    recs = checkin.get("recommendations") or []
    headline = checkin.get("headline") or ""

    if not recs:
        return

    with st.expander(
        f"Gợi ý chủ động hôm nay ({len(recs)} mục cần chú ý)",
        expanded=len(recs) <= 2,
    ):
        if headline:
            st.caption(headline)

        for idx, rec in enumerate(recs):
            with st.container(border=True):
                c_text, c_btn = st.columns([2.6, 1.2])
                with c_text:
                    st.markdown(f"**{rec['title']}**")
                    st.caption(rec["message"])
                with c_btn:
                    if st.button(
                        "Hỏi AI xử lý ngay",
                        key=f"proactive_ask_ai_{idx}_{rec['code']}",
                        type="primary" if rec.get("priority") == "high" else "secondary",
                        use_container_width=True,
                    ):
                        st.session_state[PENDING_PROMPT_KEY] = rec["suggested_prompt"]
                        st.rerun()


def _render_pending_actions(
    client: TutorAPIClient,
    active_session_id: int | None,
) -> None:
    """Render Human-in-the-loop confirmation cards for queued AI Agent write actions."""
    try:
        pending = client.list_pending_actions(chat_session_id=active_session_id)
    except (TutorAPIError, ValueError):
        return

    if not pending:
        return

    st.markdown("#### Hành động AI đề xuất (Chờ xác nhận)")
    for action in pending:
        aid = action["id"]
        with st.container(border=True):
            st.markdown(f"**{action.get('tool_label', action['tool_name'])}** (`{action['tool_name']}`)")
            st.write(action["summary"])
            if action.get("triggered_after_rag"):
                st.caption("Lưu ý: Đề xuất này xuất hiện trong lượt có tra cứu tài liệu — hãy kiểm tra kỹ trước khi xác nhận.")

            c_ok, c_cancel = st.columns(2)
            with c_ok:
                if st.button(
                    "Xác nhận thực thi",
                    key=f"hitl_confirm_{aid}",
                    type="primary",
                    use_container_width=True,
                ):
                    try:
                        done = client.confirm_action(aid)
                    except (TutorAPIError, ValueError) as exc:
                        st.error(str(exc))
                    else:
                        msg = (done.get("result") or {}).get("message") or "Đã thực thi thành công."
                        st.success(f"Đã thực thi: {msg}")
                        st.rerun()
            with c_cancel:
                if st.button(
                    "Hủy bỏ",
                    key=f"hitl_cancel_{aid}",
                    use_container_width=True,
                ):
                    try:
                        client.cancel_action(aid)
                    except (TutorAPIError, ValueError) as exc:
                        st.error(str(exc))
                    else:
                        st.info("Đã hủy hành động đề xuất.")
                        st.rerun()


# =====================================================
# Main Tutor UI
# =====================================================


def render_tutor_interface(
    api_base_url: str,
) -> None:
    """Render the authenticated multi-turn AI Tutor Agent interface."""

    token = get_active_token(st.session_state)
    if not token:
        return

    _sync_user_state(token)

    st.header("Gia sư AI TOEIC")
    st.caption(
        "AI Agent tích hợp 10 công cụ (7 tra cứu + 3 hành động), Streaming SSE theo thời gian thực, "
        "nhật ký gọi công cụ (Tool Trace) và cơ chế xác nhận an toàn (Human-in-the-loop)."
    )

    try:
        with TutorAPIClient(
            base_url=api_base_url,
            access_token=token,
        ) as client:

            # 0. Proactive Daily Check-in
            _render_proactive_checkin(client)

            # 1. Load the current user's chat sessions
            search_query = st.session_state.get("toeic_tutor_session_search", "")
            sessions_data = client.list_sessions(
                limit=50,
                offset=0,
                search=search_query if isinstance(search_query, str) and search_query.strip() else None,
            )
            sessions = sessions_data["items"]
            total_sessions = sessions_data["total"]

            session_labels = {
                item["id"]: (
                    f'{item["title"][:45]} · {item["message_count"]} tin nhắn'
                )
                for item in sessions
            }
            session_ids = [item["id"] for item in sessions]

            # 2. Conversation list and chat area
            history_col, chat_col = st.columns([1, 2.2], gap="large")

            with history_col:
                st.subheader("Lịch sử hội thoại")

                if st.button(
                    "Cuộc trò chuyện mới",
                    key="toeic_tutor_new_chat",
                    use_container_width=True,
                ):
                    _reset_chat_state()
                    st.rerun()

                active_session_id = st.session_state.get(ACTIVE_SESSION_KEY)
                selector_version = st.session_state.get(SELECTOR_VERSION_KEY, 0)
                selector_key = (
                    f"toeic_tutor_session_selector_{total_sessions}_{selector_version}"
                )

                options: list[int | None] = [None] + session_ids
                default_index = (
                    options.index(active_session_id)
                    if active_session_id in session_ids
                    else 0
                )

                selected_session_id = st.selectbox(
                    "Chọn hội thoại",
                    options=options,
                    index=default_index,
                    format_func=lambda value: _session_label(value, session_labels),
                    key=selector_key,
                    disabled=not session_ids,
                )

                st.text_input(
                    "Tìm kiếm hội thoại",
                    placeholder="Nhập từ khóa tiêu đề...",
                    key="toeic_tutor_session_search",
                )
                st.caption(f"Tổng số hội thoại: {total_sessions}")

                if selected_session_id is not None:
                    with st.expander("Quản lý hội thoại đang chọn", expanded=False):
                        cur_raw_title = session_labels.get(selected_session_id, "").split(" · ")[0]
                        new_title_val = st.text_input(
                            "Đổi tiêu đề",
                            value=cur_raw_title,
                            max_chars=150,
                            key=f"toeic_tutor_rename_input_{selected_session_id}",
                        )
                        if st.button(
                            "Lưu tiêu đề",
                            key=f"toeic_tutor_rename_btn_{selected_session_id}",
                            use_container_width=True,
                        ):
                            try:
                                client.rename_session(selected_session_id, new_title_val)
                            except (TutorAPIError, ValueError) as exc:
                                st.error(str(exc))
                            else:
                                st.session_state[SELECTOR_VERSION_KEY] = (
                                    st.session_state.get(SELECTOR_VERSION_KEY, 0) + 1
                                )
                                st.rerun()

                        del_confirm_key = f"toeic_tutor_del_confirm_{selected_session_id}"
                        if not st.session_state.get(del_confirm_key):
                            if st.button(
                                "Xóa hội thoại này",
                                key=f"toeic_tutor_del_btn_{selected_session_id}",
                                use_container_width=True,
                            ):
                                st.session_state[del_confirm_key] = True
                                st.rerun()
                        else:
                            st.warning("Xác nhận xóa vĩnh viễn hội thoại này?")
                            dc1, dc2 = st.columns(2)
                            if dc1.button(
                                "Xác nhận xóa",
                                key=f"toeic_tutor_del_yes_{selected_session_id}",
                                type="primary",
                                use_container_width=True,
                            ):
                                st.session_state.pop(del_confirm_key, None)
                                try:
                                    client.delete_session(selected_session_id)
                                except (TutorAPIError, ValueError) as exc:
                                    st.error(str(exc))
                                else:
                                    _reset_chat_state()
                                    st.rerun()
                            if dc2.button(
                                "Hủy",
                                key=f"toeic_tutor_del_no_{selected_session_id}",
                                use_container_width=True,
                            ):
                                st.session_state.pop(del_confirm_key, None)
                                st.rerun()

                st.divider()

                st.caption(
                    "Bảo vệ HITL: Luôn bật — mọi hành động ghi dữ liệu (lưu từ vựng, "
                    "đổi mục tiêu, tối ưu lộ trình) đều bắt buộc bạn xác nhận trước khi thực thi."
                )

            # 3. Load selected conversation if changed
            active_session_id = st.session_state.get(ACTIVE_SESSION_KEY)
            if selected_session_id != active_session_id:
                if selected_session_id is None:
                    st.session_state[ACTIVE_SESSION_KEY] = None
                    st.session_state[MESSAGES_KEY] = []
                else:
                    detail = client.get_session(selected_session_id)
                    st.session_state[ACTIVE_SESSION_KEY] = detail["id"]
                    st.session_state[MESSAGES_KEY] = detail["messages"]

            # 4. Display conversation
            with chat_col:
                current_session_id = st.session_state.get(ACTIVE_SESSION_KEY)
                if current_session_id is not None:
                    current_title = session_labels.get(
                        current_session_id,
                        "Hội thoại TOEIC",
                    )
                    st.subheader(current_title.split(" · ")[0])
                else:
                    st.subheader("Hội thoại mới")

                messages = st.session_state.get(MESSAGES_KEY, [])
                traces_by_msg = st.session_state.get(TRACES_BY_MSG_KEY, {})
                _render_messages(messages, traces_by_msg)

                # Human-in-the-loop pending confirmations
                _render_pending_actions(client, current_session_id)

            # 5. Prevent answer leakage during a quiz
            active_quiz = st.session_state.get(ACTIVE_QUIZ_KEY)
            quiz_in_progress = (
                isinstance(active_quiz, dict)
                and active_quiz.get("status") == "in_progress"
            )

            if quiz_in_progress:
                st.warning(
                    "Bạn đang làm bài kiểm tra TOEIC. "
                    "Để tránh vô tình tiết lộ đáp án, "
                    "hãy nộp bài trước khi sử dụng khung chat AI."
                )
                return

            # 6. Quick Action Prompts & Chat input
            quick_prompt: str | None = st.session_state.pop(PENDING_PROMPT_KEY, None)

            st.caption("Tác vụ nhanh với AI Agent:")
            qa_cols = st.columns(4)
            quick_actions = [
                (
                    "Phân tích điểm yếu",
                    "Hãy kiểm tra hồ sơ, tiến độ học tập và các kỹ năng yếu nhất hiện tại của tôi.",
                ),
                (
                    "Tối ưu lộ trình học",
                    "Hãy tự động tối ưu lại lộ trình học đang hoạt động của tôi theo các kỹ năng yếu nhất.",
                ),
                (
                    "Lưu từ vựng mẫu",
                    "Hãy lưu từ 'reimbursement' vào Sổ từ vựng SRS giúp tôi kèm nghĩa tiếng Việt, từ loại và ví dụ TOEIC.",
                ),
                (
                    "Tra tài liệu cá nhân",
                    "Hãy kiểm tra trong tài liệu cá nhân tôi đã tải lên có quy tắc ngữ pháp nào quan trọng không.",
                ),
            ]
            for idx, (col, (btn_label, action_text)) in enumerate(zip(qa_cols, quick_actions)):
                with col:
                    if st.button(
                        btn_label,
                        key=f"toeic_tutor_quick_action_{idx}",
                        use_container_width=True,
                    ):
                        quick_prompt = action_text

            typed_prompt = st.chat_input(
                "Nhập câu hỏi hoặc yêu cầu hành động cho Gia sư AI..."
            )
            prompt = quick_prompt or typed_prompt

            if prompt:
                current_session_id = st.session_state.get(ACTIVE_SESSION_KEY)

                with chat_col:
                    with st.chat_message("user"):
                        st.markdown(prompt)

                    with st.chat_message("assistant"):
                        status_box = st.status(
                            "AI Agent đang xử lý...",
                            expanded=True,
                        )
                        done_payload: dict[str, Any] = {}

                        def _token_stream():
                            nonlocal done_payload
                            for event in client.stream_message(
                                message=prompt,
                                chat_session_id=current_session_id,
                                require_action_confirmation=True,
                            ):
                                ev_type = event.get("type")
                                if ev_type == "status":
                                    status_box.update(
                                        label=event.get("message", "AI Agent đang xử lý..."),
                                        state="running",
                                    )
                                elif ev_type == "tool_call":
                                    kind = "Action" if event.get("is_action") else "Read"
                                    status_box.write(
                                        f"Vòng {event.get('round', 1)} · `{event.get('tool', '')}` "
                                        f"({kind}): {event.get('summary', '')}"
                                    )
                                elif ev_type == "token":
                                    yield event.get("text", "")
                                elif ev_type == "done":
                                    done_payload = event
                            status_box.update(
                                label="AI Agent đã hoàn tất",
                                state="complete",
                                expanded=False,
                            )

                        st.write_stream(_token_stream())

                if done_payload:
                    st.session_state[ACTIVE_SESSION_KEY] = done_payload["chat_session_id"]

                    updated_messages = list(st.session_state.get(MESSAGES_KEY, []))
                    updated_messages.append(done_payload["user_message"])
                    updated_messages.append(done_payload["assistant_message"])
                    st.session_state[MESSAGES_KEY] = updated_messages

                    traces = dict(st.session_state.get(TRACES_BY_MSG_KEY, {}))
                    asst_id = str(done_payload["assistant_message"]["id"])
                    if done_payload.get("tool_trace"):
                        traces[asst_id] = done_payload["tool_trace"]
                    st.session_state[TRACES_BY_MSG_KEY] = traces

                st.rerun()

    except TutorAPIError as error:
        st.error(str(error))

    except ValueError as error:
        st.error(str(error))
