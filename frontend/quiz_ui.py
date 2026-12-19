"""Streamlit UI for TOEIC Reading (Part 5-7) practice, Full Test, and history."""

import re
from datetime import datetime, timezone
from typing import Any

import html as _html
import time
import httpx
import streamlit as st
import streamlit.components.v1 as components

from backend.app.services.toeic_scoring import estimate_toeic_reading_score
from frontend.auth_ui import get_active_token
from frontend.quiz_api_client import QuizAPIClient, QuizAPIError
from frontend.text_selection_component import (
    render_text_selection_component,
)
from frontend.tutor_api_client import TutorAPIClient, TutorAPIError

ACTIVE_QUIZ_KEY = "toeic_active_quiz"
RESULT_KEY = "toeic_quiz_result"
HISTORY_KEY = "toeic_quiz_history"
DETAIL_KEY = "toeic_quiz_history_detail"
RESUME_CHECKED_KEY = "toeic_quiz_resume_checked"
RESUMED_NOTICE_KEY = "toeic_quiz_resumed_notice"
QUICK_VOCAB_KEY = "toeic_quiz_quick_vocab"
TUTOR_EXPLANATIONS_KEY = "toeic_tutor_explanations"

# Text Selection AI Tutor state (enabled only after submission)
SELECTION_CHATS_KEY = "toeic_selection_chats"
SELECTION_EVENTS_KEY = "toeic_selection_events"

FULL_READING_TEST_MINUTES = 75
MINI_READING_TEST_MINUTES = 20

PART_OPTIONS = [
    ("Part 5 — Hoàn thành câu (Incomplete Sentences)", 5),
    ("Part 6 — Hoàn thành đoạn văn (Text Completion)", 6),
    ("Part 7 — Đọc hiểu đoạn văn (Reading Comprehension)", 7),
]

PASSAGE_TYPE_LABELS = {
    "text_completion": "Part 6 · Hoàn thành đoạn văn",
    "single": "Part 7 · Đoạn đơn (Single Passage)",
    "double": "Part 7 · Đoạn đôi (Double Passage)",
    "triple": "Part 7 · Đoạn ba (Triple Passage)",
}

SKILL_OPTIONS = [
    ("Tất cả kỹ năng", None),
    ("Ngữ pháp - Đại từ", "GRAMMAR_PRONOUNS"),
    ("Ngữ pháp - Dạng từ", "GRAMMAR_WORD_FORM"),
    ("Ngữ pháp - Thì", "GRAMMAR_TENSES"),
    ("Ngữ pháp - Giới từ", "GRAMMAR_PREPOSITIONS"),
    (
        "Ngữ pháp - Hòa hợp chủ vị",
        "GRAMMAR_SUBJECT_VERB_AGREEMENT",
    ),
    ("Ngữ pháp - Mệnh đề quan hệ", "GRAMMAR_RELATIVE_CLAUSES"),
    ("Ngữ pháp - Động từ nguyên mẫu", "GRAMMAR_INFINITIVES"),
    ("Ngữ pháp - Danh động từ", "GRAMMAR_GERUNDS"),
    ("Ngữ pháp - Bị động", "GRAMMAR_PASSIVE_VOICE"),
    ("Ngữ pháp - So sánh", "GRAMMAR_COMPARISON"),
    ("Ngữ pháp - Đảo ngữ", "GRAMMAR_INVERSION"),
    (
        "Ngữ pháp - Liên từ và mệnh đề",
        "GRAMMAR_CLAUSES_CONJUNCTIONS",
    ),
    (
        "Ngữ pháp - Lượng từ và từ hạn định",
        "GRAMMAR_QUANTIFIERS_DETERMINERS",
    ),
    ("Ngữ pháp - Cấu trúc song song", "GRAMMAR_PARALLELISM"),
    (
        "Ngữ pháp - Mệnh đề phân từ",
        "GRAMMAR_PARTICIPLE_CLAUSES",
    ),
    ("Ngữ pháp - Câu giả định", "GRAMMAR_SUBJUNCTIVE"),
    ("Từ vựng - Kinh doanh", "VOCAB_BUSINESS"),
    ("Đọc hiểu - Hoàn thành đoạn văn (Part 6)", "READING_TEXT_COMPLETION"),
    ("Đọc hiểu - Điền câu vào đoạn văn", "READING_SENTENCE_INSERTION"),
    ("Đọc hiểu - Ý chính & mục đích", "READING_MAIN_IDEA"),
    ("Đọc hiểu - Thông tin chi tiết", "READING_DETAIL"),
    ("Đọc hiểu - Suy luận & ngụ ý", "READING_INFERENCE"),
    ("Đọc hiểu - Từ vựng trong ngữ cảnh", "READING_VOCAB_IN_CONTEXT"),
    ("Đọc hiểu - Liên kết đa đoạn văn", "READING_CROSS_TEXT"),
]


STATUS_LABELS = {
    "in_progress": "Đang làm",
    "submitted": "Đã nộp",
    "abandoned": "Đã bỏ dở",
}


def _get_client(api_base_url: str, token: str) -> QuizAPIClient:
    """Create an authenticated quiz API client."""
    return QuizAPIClient(
        base_url=api_base_url,
        access_token=token,
    )


def _render_create_form(api_base_url: str, token: str) -> None:
    """Display forms to start a Reading Practice session or Full Reading Test."""
    st.subheader("Luyện tập theo từng Part")

    part_labels = [label for label, _ in PART_OPTIONS]
    part_lookup = {label: part for label, part in PART_OPTIONS}

    skill_labels = [label for label, _ in SKILL_OPTIONS]
    skill_codes = {label: code for label, code in SKILL_OPTIONS}

    with st.form("toeic_create_session_form"):
        selected_part_label = st.selectbox(
            "Chọn phần thi (Reading Part 5–7)",
            options=part_labels,
            index=0,
        )

        question_count = st.slider(
            "Số câu hỏi",
            min_value=1,
            max_value=50,
            value=10,
            help="Số câu hỏi trong bài luyện tập.",
        )

        selected_skill = st.selectbox(
            "Kỹ năng",
            options=skill_labels,
            index=0,
        )

        start_clicked = st.form_submit_button(
            "Bắt đầu luyện tập",
            type="primary",
            use_container_width=True,
        )

    if start_clicked:
        selected_part = part_lookup[selected_part_label]
        skill_code = skill_codes[selected_skill]

        try:
            with _get_client(api_base_url, token) as client:
                session_data = client.create_session(
                    question_count=question_count,
                    skill_code=skill_code,
                    part=selected_part,
                )
        except (QuizAPIError, ValueError) as exc:
            st.error(str(exc))
            return

        st.session_state[ACTIVE_QUIZ_KEY] = session_data
        st.session_state[RESULT_KEY] = None
        st.session_state[DETAIL_KEY] = None
        st.rerun()

    st.divider()
    st.subheader("Chế độ Thi thử bấm giờ & Quy đổi điểm (5–495)")
    col_mini, col_full = st.columns(2)

    with col_mini:
        with st.container(border=True):
            st.markdown("**Mini Test Reading (25 câu · 20 phút)**")
            st.caption("8 câu Part 5 + 4 câu Part 6 + 13 câu Part 7. Phù hợp kiểm tra nhanh trình độ.")
            if st.button(
                "Bắt đầu Mini Test (25 câu)",
                key="toeic_start_mini_reading_test",
                use_container_width=True,
            ):
                try:
                    with _get_client(api_base_url, token) as client:
                        session_data = client.create_mini_reading_test()
                except (QuizAPIError, ValueError) as exc:
                    st.error(str(exc))
                    return

                st.session_state[ACTIVE_QUIZ_KEY] = session_data
                st.session_state[RESULT_KEY] = None
                st.session_state[DETAIL_KEY] = None
                st.rerun()

    with col_full:
        with st.container(border=True):
            st.markdown("**Full Test Reading / Thi đầu vào (100 câu · 75 phút)**")
            st.caption(
                "30 câu Part 5 + 16 câu Part 6 + 54 câu Part 7 chuẩn cấu trúc ETS. "
                "Kết quả tự động lưu làm điểm đầu vào để xây dựng Lộ trình học."
            )
            if st.button(
                "Bắt đầu Full Test Reading (100 câu)",
                key="toeic_start_full_reading_test",
                type="primary",
                use_container_width=True,
            ):
                try:
                    with _get_client(api_base_url, token) as client:
                        session_data = client.create_full_reading_test()
                except (QuizAPIError, ValueError) as exc:
                    st.error(str(exc))
                    return

                st.session_state[ACTIVE_QUIZ_KEY] = session_data
                st.session_state[RESULT_KEY] = None
                st.session_state[DETAIL_KEY] = None
                st.rerun()


def _build_selection_context(
    selection: dict[str, str],
    *,
    session_id: int,
    item_id: int,
    part_number: int = 5,
) -> dict[str, Any]:
    """Build the API context for a selected Reading quiz snippet."""

    if (
        isinstance(session_id, bool)
        or not isinstance(session_id, int)
        or session_id <= 0
    ):
        raise ValueError("quiz_session_id phải là số nguyên dương.")

    if (
        isinstance(item_id, bool)
        or not isinstance(item_id, int)
        or item_id <= 0
    ):
        raise ValueError("quiz_item_id phải là số nguyên dương.")

    selected_text = selection.get("selected_text")
    source_type = selection.get("source_type")
    surrounding_text = selection.get("surrounding_text", "")

    if not isinstance(selected_text, str) or not selected_text.strip():
        raise ValueError("Không có nội dung văn bản hợp lệ được chọn.")

    if source_type not in {"quiz_question", "quiz_option"}:
        raise ValueError("Loại nội dung được chọn không hợp lệ.")

    context: dict[str, Any] = {
        "selected_text": selected_text.strip(),
        "source_type": source_type,
        "quiz_session_id": session_id,
        "quiz_item_id": item_id,
        "part_number": part_number if part_number in (5, 6, 7) else 5,
    }

    if isinstance(surrounding_text, str) and surrounding_text.strip():
        context["surrounding_text"] = surrounding_text.strip()[:6000]

    return context


def _render_selection_tutor(
    api_base_url: str,
    token: str,
    *,
    session_id: int,
    item_id: int,
    part_number: int,
    selection: dict[str, str],
    view_context: str = "review",
) -> None:
    """Render a multi-turn AI Tutor conversation for selected quiz text."""

    chats = st.session_state.get(SELECTION_CHATS_KEY, {})
    if not isinstance(chats, dict):
        chats = {}

    chat_key = f"{view_context}:{session_id}:{item_id}"
    context = _build_selection_context(
        selection,
        session_id=session_id,
        item_id=item_id,
        part_number=part_number,
    )

    thread = chats.get(chat_key)

    if (
        not isinstance(thread, dict)
        or thread.get("selection_context", {}).get("selected_text")
        != context["selected_text"]
        or thread.get("selection_context", {}).get("source_type")
        != context["source_type"]
    ):
        next_input_version = (
            thread.get("input_version", 0) + 1
            if isinstance(thread, dict)
            else 0
        )
        thread = {
            "selection_context": context,
            "chat_session_id": None,
            "messages": [],
            "input_version": next_input_version,
        }
        chats[chat_key] = thread
        st.session_state[SELECTION_CHATS_KEY] = chats

    with st.container(border=True):
        st.markdown("**Hỏi AI về nội dung được chọn**")
        st.caption(f'Đang giải thích: “{context["selected_text"]}”')

        for message in thread.get("messages", []):
            with st.chat_message(message["role"]):
                st.markdown(message["content"])

        input_key = (
            f"toeic_selection_prompt_{view_context}_{session_id}_{item_id}_"
            f"{thread.get('input_version', 0)}"
        )

        prompt = st.text_area(
            "Câu hỏi của bạn",
            key=input_key,
            height=80,
            placeholder=(
                "Ví dụ: Tại sao câu này dùng giới từ này? "
                "Hãy giải thích ngữ pháp và cho ví dụ khác."
            ),
        )

        if st.button(
            "Gửi câu hỏi",
            key=f"toeic_selection_send_{view_context}_{session_id}_{item_id}",
            type="primary",
            disabled=not prompt.strip(),
        ):
            try:
                with st.spinner("Gia sư AI đang phân tích..."):
                    with TutorAPIClient(
                        base_url=api_base_url,
                        access_token=token,
                    ) as client:
                        response = client.send_message(
                            message=prompt,
                            chat_session_id=thread.get("chat_session_id"),
                            selection_context=context,
                        )

            except (TutorAPIError, ValueError) as exc:
                st.error(str(exc))

            else:
                thread["chat_session_id"] = response["chat_session_id"]
                thread.setdefault("messages", []).extend(
                    [
                        response["user_message"],
                        response["assistant_message"],
                    ]
                )
                thread["input_version"] = (
                    thread.get("input_version", 0) + 1
                )
                chats[chat_key] = thread
                st.session_state[SELECTION_CHATS_KEY] = chats
                st.rerun()


def _render_quick_vocab_saver(
    api_base_url: str,
    token: str,
    *,
    session_id: int,
    item_id: int,
    selection: dict[str, str],
    view_context: str = "review",
) -> None:
    """Render an inline 1-click Vocabulary saver (with Gemini AI autofill) for selected text."""
    word_default = selection.get("selected_text", "").strip()[:120]
    context_text = selection.get("surrounding_text", "").strip()[:600]
    state_key = f"{view_context}:{session_id}:{item_id}"

    store = st.session_state.get(QUICK_VOCAB_KEY, {})
    if not isinstance(store, dict):
        store = {}

    draft = store.get(state_key)
    if not isinstance(draft, dict) or draft.get("source_word") != word_default:
        draft = {
            "source_word": word_default,
            "word": word_default,
            "part_of_speech": "phrase",
            "phonetic": "",
            "meaning": "",
            "example": "",
            "note": "",
            "saved": False,
        }
        store[state_key] = draft
        st.session_state[QUICK_VOCAB_KEY] = store

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    with st.container(border=True):
        st.markdown(f"**+ Lưu nhanh vào Sổ từ vựng (SRS):** `{word_default}`")

        c_ai, c_close = st.columns([2, 1])
        with c_ai:
            if st.button(
                "AI điền nghĩa, phiên âm & ví dụ",
                key=f"quick_vocab_ai_{view_context}_{session_id}_{item_id}",
                use_container_width=True,
            ):
                with st.spinner("Gemini đang tra cứu từ vựng TOEIC..."):
                    try:
                        with httpx.Client(
                            base_url=api_base_url.rstrip("/"),
                            timeout=25.0,
                            trust_env=False,
                        ) as hc:
                            resp = hc.post(
                                "/vocab/ai-autofill",
                                headers=headers,
                                json={"word": draft["word"], "context": context_text},
                            )
                        if resp.status_code == 200:
                            filled = resp.json()
                            draft["word"] = filled.get("word") or draft["word"]
                            draft["part_of_speech"] = filled.get("part_of_speech") or "phrase"
                            draft["phonetic"] = filled.get("phonetic") or ""
                            draft["meaning"] = filled.get("meaning") or ""
                            draft["example"] = filled.get("example") or ""
                            draft["note"] = filled.get("note") or ""
                            store[state_key] = draft
                            st.session_state[QUICK_VOCAB_KEY] = store
                            st.rerun()
                        else:
                            detail = resp.json().get("detail", "Không thể tự điền từ bằng AI.")
                            st.warning(str(detail))
                    except Exception:
                        st.warning("Không thể kết nối Gemini để điền tự động. Bạn có thể tự nhập nghĩa bên dưới.")
        with c_close:
            if st.button(
                "Đóng",
                key=f"quick_vocab_close_{view_context}_{session_id}_{item_id}",
                use_container_width=True,
            ):
                store.pop(state_key, None)
                st.session_state[QUICK_VOCAB_KEY] = store
                st.rerun()

        if draft.get("saved"):
            st.success(f"Đã lưu từ **{draft['word']}** vào Sổ từ vựng SRS!")
            return

        c1, c2 = st.columns([1.4, 1])
        with c1:
            word_val = st.text_input(
                "Từ / Cụm từ",
                value=draft["word"],
                key=f"qv_word_{view_context}_{session_id}_{item_id}",
            )
            meaning_val = st.text_input(
                "Nghĩa tiếng Việt",
                value=draft["meaning"],
                placeholder="Bấm 'AI điền nghĩa...' hoặc tự nhập nghĩa",
                key=f"qv_meaning_{view_context}_{session_id}_{item_id}",
            )
        with c2:
            pos_val = st.text_input(
                "Từ loại",
                value=draft["part_of_speech"],
                key=f"qv_pos_{view_context}_{session_id}_{item_id}",
            )
            phonetic_val = st.text_input(
                "Phiên âm IPA",
                value=draft["phonetic"],
                key=f"qv_ipa_{view_context}_{session_id}_{item_id}",
            )

        example_val = st.text_input(
            "Câu ví dụ (tùy chọn)",
            value=draft["example"],
            key=f"qv_ex_{view_context}_{session_id}_{item_id}",
        )

        if st.button(
            "Lưu ngay vào Sổ từ vựng",
            type="primary",
            key=f"qv_save_{view_context}_{session_id}_{item_id}",
            use_container_width=True,
        ):
            if not word_val.strip() or not meaning_val.strip():
                st.error("Vui lòng nhập Từ tiếng Anh và Nghĩa tiếng Việt (hoặc bấm AI điền nhanh).")
            else:
                try:
                    with httpx.Client(
                        base_url=api_base_url.rstrip("/"),
                        timeout=15.0,
                        trust_env=False,
                    ) as hc:
                        resp = hc.post(
                            "/vocab",
                            headers=headers,
                            json={
                                "word": word_val.strip(),
                                "meaning": meaning_val.strip(),
                                "part_of_speech": pos_val.strip() or None,
                                "phonetic": phonetic_val.strip() or None,
                                "example": example_val.strip() or None,
                                "note": draft.get("note") or None,
                            },
                        )
                    if resp.status_code in (200, 201):
                        draft["word"] = word_val.strip()
                        draft["saved"] = True
                        store[state_key] = draft
                        st.session_state[QUICK_VOCAB_KEY] = store
                        st.success(f"Đã lưu từ **{word_val.strip()}** vào Sổ từ vựng SRS!")
                    elif resp.status_code == 409:
                        st.info(f"Từ **{word_val.strip()}** đã có sẵn trong Sổ từ vựng của bạn.")
                    else:
                        st.error("Không thể lưu từ vựng lúc này.")
                except Exception:
                    st.error("Không thể kết nối Backend để lưu từ vựng.")


def _render_passage_box(passage: dict[str, Any]) -> None:
    """Render a Part 6 or Part 7 reading passage (single or multi-document)."""
    p_type = passage.get("passage_type", "single")
    badge = PASSAGE_TYPE_LABELS.get(p_type, f"Part {passage.get('part', '')}")
    st.caption(badge)

    title = passage.get("title")
    if title:
        st.markdown(f"**{title}**")

    docs = passage.get("documents_json")
    if isinstance(docs, list) and len(docs) > 1:
        tab_labels = [
            doc.get("title") or f"Văn bản {idx + 1}"
            for idx, doc in enumerate(docs)
        ]
        tabs = st.tabs(tab_labels)
        for tab, doc in zip(tabs, docs):
            with tab:
                st.markdown(doc.get("content", ""))
    else:
        st.markdown(passage.get("content", ""))


def _render_question_card(
    session_id: int,
    item: dict[str, Any],
) -> None:
    """Render one distraction-free question card during an active quiz.

    AI text-selection tutoring is intentionally disabled until after submission.
    """
    item_id = item["id"]
    position = item["position"]
    part_number = item.get("part", 5)
    answer_key = f"toeic_answer_{session_id}_{item_id}"

    with st.container(border=True):
        st.markdown(f"**Câu {position} (Part {part_number})**")
        st.write(item["content"])

        option_map = {
            option["option_key"]: option["content"]
            for option in item.get("options", [])
        }
        option_keys = list(option_map.keys())

        st.radio(
            "Chọn đáp án",
            options=option_keys,
            index=None,
            format_func=lambda key, lookup=option_map: f"{key}. {lookup[key]}",
            key=answer_key,
        )

        c_meta, c_flag = st.columns([3, 1.3])
        with c_meta:
            skill_codes = item.get("skill_codes", [])
            if skill_codes:
                st.caption("Kỹ năng: " + ", ".join(skill_codes))
        with c_flag:
            st.checkbox(
                "Đánh dấu xem lại",
                key=f"toeic_flag_{session_id}_{item_id}",
            )


def _group_quiz_items(
    items: list[dict[str, Any]],
) -> list[tuple[dict[str, Any] | None, list[dict[str, Any]]]]:
    """Group consecutive items sharing the same passage ID for split-screen display."""
    grouped: list[tuple[dict[str, Any] | None, list[dict[str, Any]]]] = []

    for item in items:
        passage = item.get("passage")
        passage_id = passage.get("id") if isinstance(passage, dict) else None

        if (
            passage_id is not None
            and grouped
            and grouped[-1][0] is not None
            and grouped[-1][0].get("id") == passage_id
        ):
            grouped[-1][1].append(item)
        else:
            grouped.append((passage if passage_id is not None else None, [item]))

    return grouped


def _render_timer_banner(quiz: dict[str, Any], total_items: int) -> None:
    """Display a real-time JavaScript countdown timer for Full Test (75m) or Mini Test (20m)."""
    if total_items >= 100:
        limit_minutes = FULL_READING_TEST_MINUTES
        mode_label = "Full Test Reading (75 phút)"
    elif total_items == 25:
        limit_minutes = MINI_READING_TEST_MINUTES
        mode_label = "Mini Test Reading (20 phút)"
    else:
        return

    started_raw = quiz.get("started_at")
    if not isinstance(started_raw, str):
        return

    try:
        started_dt = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
        if started_dt.tzinfo is None:
            started_dt = started_dt.replace(tzinfo=timezone.utc)
        elapsed_seconds = max(
            0,
            int((datetime.now(timezone.utc) - started_dt).total_seconds()),
        )
        remaining_seconds = max(0, limit_minutes * 60 - elapsed_seconds)
    except ValueError:
        return

    safe_label = _html.escape(mode_label)
    timer_html = f"""
    <div id="toeic-timer" style="
      display:flex;align-items:center;justify-content:space-between;
      padding:10px 14px;border-radius:10px;
      font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
      font-size:14px;font-weight:600;
      background:#1e3a8a;color:#eff6ff;border:1px solid rgba(147,197,253,0.35);
    ">
      <span>Chế độ: {safe_label}</span>
      <span id="toeic-clock" style="font-size:18px;font-variant-numeric:tabular-nums;">--:--</span>
    </div>
    <script>
      (() => {{
        let rem = {remaining_seconds};
        const box = document.getElementById("toeic-timer");
        const clock = document.getElementById("toeic-clock");
        function paint() {{
          if (rem <= 0) {{
            clock.textContent = "00:00 (Hết giờ tiêu chuẩn)";
            box.style.background = "#991b1b";
            box.style.borderColor = "#fca5a5";
            return;
          }}
          const m = String(Math.floor(rem / 60)).padStart(2, "0");
          const s = String(rem % 60).padStart(2, "0");
          clock.textContent = "Còn lại: " + m + ":" + s;
          if (rem <= 300) {{
            box.style.background = "#991b1b";
          }} else if (rem <= 600) {{
            box.style.background = "#92400e";
          }}
        }}
        paint();
        if (rem > 0) {{
          const iv = setInterval(() => {{
            rem = Math.max(0, rem - 1);
            paint();
            if (rem <= 0) clearInterval(iv);
          }}, 1000);
        }}
      }})();
    </script>
    """
    components.html(timer_html, height=56)


def _normalize_detail_to_active_quiz(detail: dict[str, Any]) -> dict[str, Any]:
    """Convert GET /quiz-sessions/{id} detail payload into active quiz session format."""
    normalized_items: list[dict[str, Any]] = []
    for item in detail.get("items", []):
        item_id = item.get("id") or item.get("quiz_item_id")
        normalized_items.append(
            {
                "id": item_id,
                "question_id": item["question_id"],
                "position": item["position"],
                "part": item.get("part", 5),
                "content": item["content"],
                "difficulty": item.get("difficulty"),
                "options": item.get("options", []),
                "skill_codes": item.get("skill_codes", []),
                "passage": item.get("passage"),
            }
        )

    return {
        "id": detail["id"],
        "study_plan_task_id": detail.get("study_plan_task_id"),
        "status": detail.get("status", "in_progress"),
        "started_at": detail.get("started_at"),
        "question_count": detail.get("question_count", len(normalized_items)),
        "items": normalized_items,
    }


def _try_restore_in_progress_quiz(
    api_base_url: str,
    token: str,
) -> dict[str, Any] | None:
    """Restore the latest in-progress quiz session from backend after a page reload (F5)."""
    if st.session_state.get(RESUME_CHECKED_KEY):
        return None

    st.session_state[RESUME_CHECKED_KEY] = True

    try:
        with _get_client(api_base_url, token) as client:
            history = client.list_sessions(limit=5, offset=0)
            in_progress_session = next(
                (
                    s
                    for s in history.get("items", [])
                    if s.get("status") == "in_progress"
                ),
                None,
            )
            if in_progress_session is None:
                return None

            detail = client.get_session(in_progress_session["id"])
    except (QuizAPIError, ValueError):
        return None

    if detail.get("status") != "in_progress":
        return None

    restored = _normalize_detail_to_active_quiz(detail)
    st.session_state[ACTIVE_QUIZ_KEY] = restored
    st.session_state[RESUMED_NOTICE_KEY] = restored["id"]
    return restored


def _hydrate_quiz_draft_if_needed(
    api_base_url: str,
    token: str,
    session_id: int,
    items: list[dict[str, Any]],
) -> None:
    """Restore saved draft answers & flagged items from backend once per browser reload."""
    loaded_key = f"toeic_draft_loaded_{session_id}"
    if st.session_state.get(loaded_key):
        return
    st.session_state[loaded_key] = True

    valid_item_ids = {int(item["id"]) for item in items}
    try:
        with _get_client(api_base_url, token) as client:
            if not hasattr(client, "get_draft"):
                return
            draft = client.get_draft(session_id)
    except (QuizAPIError, ValueError):
        return

    restored_answers: dict[str, str] = {}
    for raw_k, raw_v in (draft.get("answers") or {}).items():
        if str(raw_k).isdigit() and int(raw_k) in valid_item_ids and raw_v in {"A", "B", "C", "D"}:
            ans_key = f"toeic_answer_{session_id}_{int(raw_k)}"
            if st.session_state.get(ans_key) is None:
                st.session_state[ans_key] = raw_v
            restored_answers[str(int(raw_k))] = raw_v

    restored_flags: list[int] = []
    for fid in draft.get("flagged_item_ids") or []:
        if isinstance(fid, int) and fid in valid_item_ids:
            flag_key = f"toeic_flag_{session_id}_{fid}"
            if flag_key not in st.session_state:
                st.session_state[flag_key] = True
            restored_flags.append(fid)

    st.session_state[f"toeic_draft_synced_{session_id}"] = (
        tuple(sorted(restored_answers.items())),
        tuple(sorted(set(restored_flags))),
    )


def _sync_quiz_draft_if_changed(
    api_base_url: str,
    token: str,
    session_id: int,
    items: list[dict[str, Any]],
) -> None:
    """Auto-save draft answers & flags to backend only when user changed a selection."""
    current_answers: dict[str, str] = {}
    current_flags: list[int] = []
    for item in items:
        iid = int(item["id"])
        ans = st.session_state.get(f"toeic_answer_{session_id}_{iid}")
        if ans in {"A", "B", "C", "D"}:
            current_answers[str(iid)] = ans
        if st.session_state.get(f"toeic_flag_{session_id}_{iid}"):
            current_flags.append(iid)

    signature = (
        tuple(sorted(current_answers.items())),
        tuple(sorted(current_flags)),
    )
    sync_key = f"toeic_draft_synced_{session_id}"
    if st.session_state.get(sync_key) == signature:
        return
    if not current_answers and not current_flags and sync_key not in st.session_state:
        st.session_state[sync_key] = signature
        return

    try:
        with _get_client(api_base_url, token) as client:
            if hasattr(client, "save_draft"):
                client.save_draft(
                    session_id,
                    answers=current_answers,
                    flagged_item_ids=current_flags,
                )
        st.session_state[sync_key] = signature
    except (QuizAPIError, ValueError):
        return


def _render_exam_navigator(
    session_id: int,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Render live progress bar, color-coded question map, and view filter."""
    total = len(items)
    answered_ids: set[int] = set()
    flagged_ids: set[int] = set()
    for item in items:
        iid = int(item["id"])
        if st.session_state.get(f"toeic_answer_{session_id}_{iid}") in {"A", "B", "C", "D"}:
            answered_ids.add(iid)
        if st.session_state.get(f"toeic_flag_{session_id}_{iid}"):
            flagged_ids.add(iid)

    answered_count = len(answered_ids)
    unanswered_count = total - answered_count
    flagged_count = len(flagged_ids)

    st.progress(
        answered_count / total if total else 0.0,
        text=(
            f"Tiến độ: {answered_count}/{total} câu đã trả lời · "
            f"Còn trống: {unanswered_count} · Đánh dấu xem lại: {flagged_count} "
            "(Tự động lưu nháp)"
        ),
    )

    pills: list[str] = []
    for item in items:
        iid = int(item["id"])
        pos = item["position"]
        if iid in flagged_ids:
            bg, fg, bd = "#b45309", "#ffffff", "#f59e0b"
        elif iid in answered_ids:
            bg, fg, bd = "#047857", "#ffffff", "#10b981"
        else:
            bg, fg, bd = "rgba(148,163,184,0.18)", "inherit", "rgba(148,163,184,0.45)"
        pills.append(
            f"<span style='display:inline-flex;align-items:center;justify-content:center;"
            f"min-width:28px;height:24px;padding:0 5px;border-radius:6px;font-size:12px;"
            f"font-weight:600;background:{bg};color:{fg};border:1px solid {bd};'>{pos}</span>"
        )

    with st.expander(
        f"Bảng điều hướng câu hỏi ({answered_count}/{total} đã làm · {flagged_count} đánh dấu)",
        expanded=(total >= 20),
    ):
        st.markdown(
            "<div style='display:flex;flex-wrap:wrap;gap:5px;margin-bottom:6px;'>"
            + "".join(pills)
            + "</div>"
            "<div style='font-size:12px;opacity:0.8;'>"
            "Xanh lá: Đã chọn · Cam: Đánh dấu xem lại · Xám: Chưa làm</div>",
            unsafe_allow_html=True,
        )

    filter_options = [
        f"Tất cả ({total})",
        f"Chưa làm ({unanswered_count})",
        f"Đã đánh dấu ({flagged_count})",
    ]
    present_parts = sorted({int(item.get("part", 5)) for item in items})
    if len(present_parts) > 1:
        for p in present_parts:
            p_cnt = sum(1 for item in items if int(item.get("part", 5)) == p)
            filter_options.append(f"Part {p} ({p_cnt})")

    selected_filter = st.selectbox(
        "Lọc hiển thị câu hỏi",
        options=filter_options,
        index=0,
        key=f"toeic_nav_filter_{session_id}",
    )

    if selected_filter.startswith("Chưa làm"):
        filtered = [i for i in items if int(i["id"]) not in answered_ids]
    elif selected_filter.startswith("Đã đánh dấu"):
        filtered = [i for i in items if int(i["id"]) in flagged_ids]
    elif selected_filter.startswith("Part 5"):
        filtered = [i for i in items if int(i.get("part", 5)) == 5]
    elif selected_filter.startswith("Part 6"):
        filtered = [i for i in items if int(i.get("part", 5)) == 6]
    elif selected_filter.startswith("Part 7"):
        filtered = [i for i in items if int(i.get("part", 5)) == 7]
    else:
        filtered = items

    if not filtered:
        st.info("Không có câu hỏi nào thuộc bộ lọc này.")
    return filtered


def _render_mobile_scrollable_passage(passage: dict[str, Any]) -> None:
    """Render a compact scrollable Part 6/7 passage card optimized for small/mobile screens."""
    title = _html.escape(str(passage.get("title") or f"Đoạn văn Part {passage.get('part', 7)}"))
    docs = passage.get("documents_json")
    body_blocks: list[str] = []
    if isinstance(docs, list) and docs:
        for idx, doc in enumerate(docs, start=1):
            if not isinstance(doc, dict):
                continue
            d_title = _html.escape(str(doc.get("title") or f"Document {idx}"))
            d_content = _html.escape(str(doc.get("content") or "")).replace("\n", "<br>")
            body_blocks.append(
                f"<div style='margin-bottom:10px;'>"
                f"<div style='font-weight:700;margin-bottom:4px;color:#60a5fa;'>{d_title}</div>"
                f"<div style='line-height:1.6;'>{d_content}</div>"
                f"</div>"
            )
    else:
        raw_content = _html.escape(str(passage.get("content") or "")).replace("\n", "<br>")
        body_blocks.append(f"<div style='line-height:1.65;'>{raw_content}</div>")

    box_html = (
        "<div style='border:1px solid rgba(148,163,184,0.35);border-radius:10px;"
        "padding:12px 14px;background:rgba(148,163,184,0.06);margin-bottom:10px;'>"
        f"<div style='font-weight:700;font-size:14px;margin-bottom:8px;'>{title} "
        "<span style='font-weight:400;font-size:12px;opacity:0.75;'>(Cuộn độc lập trên di động)</span></div>"
        "<div style='max-height:260px;overflow-y:auto;padding-right:6px;font-size:14px;'>"
        + "".join(body_blocks)
        + "</div></div>"
    )
    st.markdown(box_html, unsafe_allow_html=True)


def _compute_item_time_spent_map(
    quiz: dict[str, Any],
    items: list[dict[str, Any]],
) -> dict[int, int]:
    """Estimate realistic per-question seconds from session elapsed time weighted by Part 5/6/7."""
    if not items:
        return {}

    session_id = quiz["id"]
    now_ts = time.time()
    started_ts = st.session_state.get(f"toeic_quiz_started_ts_{session_id}")
    if not isinstance(started_ts, (int, float)):
        started_raw = quiz.get("started_at")
        if isinstance(started_raw, str):
            try:
                dt = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                started_ts = dt.timestamp()
            except ValueError:
                started_ts = now_ts
        else:
            started_ts = now_ts

    total_elapsed = max(len(items), min(7200, int(round(now_ts - started_ts))))
    part_weight = {5: 1.0, 6: 1.6, 7: 2.6}
    weights = [part_weight.get(int(item.get("part", 5)), 1.0) for item in items]
    weight_sum = sum(weights) or 1.0

    result: dict[int, int] = {}
    for item, w in zip(items, weights):
        secs = max(1, int(round(total_elapsed * (w / weight_sum))))
        result[int(item["id"])] = secs
    return result


def _render_active_quiz(
    api_base_url: str,
    token: str,
    quiz: dict[str, Any],
) -> None:
    """Render questions (with split-screen for Part 6-7) and answer submission."""

    session_id = quiz["id"]
    items = sorted(
        quiz.get("items", []),
        key=lambda item: item["position"],
    )

    st.subheader(f"Bài luyện #{session_id}")
    st.caption(
        f"{len(items)} câu hỏi · Chọn một đáp án cho mỗi câu. "
        "Sau khi nộp bài, bạn có thể bôi đen văn bản để hỏi Gia sư AI."
    )

    if st.session_state.pop(RESUMED_NOTICE_KEY, None) == session_id:
        st.info(
            f"Đã tự động khôi phục bài luyện đang làm dở (#{session_id}) sau khi tải lại trang."
        )

    if not items:
        st.warning("Bài luyện hiện không có câu hỏi.")
        return

    _hydrate_quiz_draft_if_needed(api_base_url, token, session_id, items)
    _sync_quiz_draft_if_changed(api_base_url, token, session_id, items)

    _render_timer_banner(quiz, len(items))
    visible_items = _render_exam_navigator(session_id, items)

    if f"toeic_quiz_started_ts_{session_id}" not in st.session_state:
        st.session_state[f"toeic_quiz_started_ts_{session_id}"] = time.time()

    grouped_blocks = _group_quiz_items(visible_items)
    has_passages = any(p is not None for p, _ in grouped_blocks)
    reading_layout = "Chia 2 cột (Máy tính)"
    if has_passages:
        reading_layout = st.radio(
            "Chế độ hiển thị đoạn văn Part 6–7",
            options=["Chia 2 cột (Máy tính)", "Đoạn văn thu gọn (Di động)"],
            horizontal=True,
            key=f"toeic_reading_layout_{session_id}",
        )

    for passage, group_items in grouped_blocks:
        if passage is None:
            for item in group_items:
                _render_question_card(session_id, item)
        else:
            first_pos = group_items[0]["position"]
            last_pos = group_items[-1]["position"]
            range_label = (
                f"Câu {first_pos}–{last_pos}"
                if first_pos != last_pos
                else f"Câu {first_pos}"
            )
            with st.container(border=True):
                st.markdown(f"#### {range_label}")
                if reading_layout == "Đoạn văn thu gọn (Di động)":
                    _render_mobile_scrollable_passage(passage)
                    for item in group_items:
                        _render_question_card(session_id, item)
                else:
                    col_passage, col_questions = st.columns([1.15, 1])

                    with col_passage:
                        with st.container(border=True):
                            _render_passage_box(passage)

                    with col_questions:
                        for item in group_items:
                            _render_question_card(session_id, item)

    col_submit, col_leave = st.columns([3, 1])
    with col_submit:
        submit_clicked = st.button(
            "Nộp bài và xem kết quả",
            type="primary",
            use_container_width=True,
            key=f"toeic_submit_quiz_{session_id}",
        )
    with col_leave:
        leave_clicked = st.button(
            "Tạm rời bài này",
            use_container_width=True,
            key=f"toeic_leave_quiz_{session_id}",
        )

    if leave_clicked:
        st.session_state[ACTIVE_QUIZ_KEY] = None
        st.session_state[RESUME_CHECKED_KEY] = True
        st.rerun()

    force_submit_clicked = False
    if st.session_state.get(f"toeic_pending_force_submit_{session_id}"):
        force_submit_clicked = st.button(
            "Hết giờ: Tự chọn đáp án A cho các câu bỏ trống và nộp bài ngay",
            key=f"toeic_force_submit_{session_id}",
            use_container_width=True,
        )

    if force_submit_clicked:
        for item in items:
            a_key = f"toeic_answer_{session_id}_{item['id']}"
            if st.session_state.get(a_key) is None:
                st.session_state[a_key] = "A"
        st.session_state.pop(f"toeic_pending_force_submit_{session_id}", None)
        submit_clicked = True

    if not submit_clicked:
        return

    item_time_map = _compute_item_time_spent_map(quiz, items)
    answers: list[dict[str, Any]] = []
    unanswered_positions: list[int] = []

    for item in items:
        answer_key = f"toeic_answer_{session_id}_{item['id']}"
        selected_key = st.session_state.get(answer_key)

        if selected_key is None:
            unanswered_positions.append(item["position"])
            continue

        answers.append(
            {
                "quiz_item_id": item["id"],
                "selected_option_key": selected_key,
                "time_spent_seconds": item_time_map.get(int(item["id"])),
            }
        )

    if unanswered_positions:
        positions = ", ".join(str(position) for position in unanswered_positions[:25])
        suffix = f" ... (+{len(unanswered_positions) - 25} câu)" if len(unanswered_positions) > 25 else ""
        st.warning(
            f"Bạn còn {len(unanswered_positions)} câu chưa trả lời: {positions}{suffix}. "
            "Hãy chọn bộ lọc 'Chưa làm' ở trên để hoàn thành nhanh, hoặc bấm nút bên dưới nếu đã hết giờ."
        )
        st.session_state[f"toeic_pending_force_submit_{session_id}"] = True
        return

    try:
        with _get_client(api_base_url, token) as client:
            result = client.submit_session(
                session_id=session_id,
                answers=answers,
            )
    except (QuizAPIError, ValueError) as exc:
        st.error(str(exc))
        return

    pacing_by_part: dict[int, list[int]] = {}
    for item in items:
        p_num = int(item.get("part", 5))
        secs = item_time_map.get(int(item["id"]))
        if secs is not None:
            pacing_by_part.setdefault(p_num, []).append(secs)
    result["_pacing_by_part"] = {
        str(p): round(sum(vals) / len(vals), 1)
        for p, vals in sorted(pacing_by_part.items())
        if vals
    }

    st.session_state[RESULT_KEY] = result
    st.session_state[ACTIVE_QUIZ_KEY] = None
    st.session_state.pop(f"toeic_quiz_started_ts_{session_id}", None)

    for item in items:
        st.session_state.pop(f"toeic_answer_{session_id}_{item['id']}", None)
        st.session_state.pop(f"toeic_flag_{session_id}_{item['id']}", None)
    st.session_state.pop(f"toeic_draft_loaded_{session_id}", None)
    st.session_state.pop(f"toeic_draft_synced_{session_id}", None)
    st.session_state.pop(f"toeic_pending_force_submit_{session_id}", None)

    st.rerun()


def _render_review_items(
    items: list[dict[str, Any]],
    *,
    submitted: bool,
    api_base_url: str | None = None,
    token: str | None = None,
    session_id: int | None = None,
    view_context: str = "review",
) -> None:
    """Display questions, passages, review info, post-submit text selection & Gemini."""

    tutor_cache = st.session_state.get(
        TUTOR_EXPLANATIONS_KEY,
        {},
    )

    if not isinstance(tutor_cache, dict):
        tutor_cache = {}

    last_passage_id: int | None = None

    for item in sorted(
        items,
        key=lambda value: value["position"],
    ):
        passage = item.get("passage")
        if isinstance(passage, dict) and passage.get("id") != last_passage_id:
            last_passage_id = passage.get("id")
            passage_label = (
                passage.get("title")
                or f"Part {passage.get('part', '')}"
            )
            with st.expander(
                f"Đoạn văn ({passage_label})",
                expanded=False,
            ):
                _render_passage_box(passage)

        with st.container(border=True):
            part_number = item.get("part", 5)
            st.markdown(
                f"**Câu {item['position']} (Part {part_number})**"
            )

            selected_key = item.get("selected_option_key")
            correct_key = item.get("correct_option_key")
            is_correct = item.get("is_correct")
            quiz_item_id = item.get("quiz_item_id")

            can_select_text = (
                submitted
                and bool(api_base_url)
                and bool(token)
                and session_id is not None
                and not isinstance(quiz_item_id, bool)
                and isinstance(quiz_item_id, int)
                and quiz_item_id > 0
            )

            if can_select_text:
                options_for_selection = []
                for option in item.get("options", []):
                    key = option["option_key"]
                    content = option["content"]
                    if key == correct_key:
                        display_content = f"{content}  ✅ (Đáp án đúng)"
                    elif key == selected_key:
                        display_content = f"{content}  ❌ (Bạn đã chọn)"
                    else:
                        display_content = content
                    options_for_selection.append(
                        {
                            "option_key": key,
                            "content": display_content,
                        }
                    )

                try:
                    selection_event = render_text_selection_component(
                        item["content"],
                        options_for_selection,
                        key=(
                            f"toeic_review_selection_{view_context}_"
                            f"{session_id}_{quiz_item_id}"
                        ),
                        height=240,
                    )
                except (TypeError, ValueError) as exc:
                    st.error(
                        f"Không thể hiển thị vùng chọn văn bản: {exc}"
                    )
                    selection_event = None

                event_key = f"{view_context}:{session_id}:{quiz_item_id}"

                if st.button(
                    "Hỏi Gia sư AI về câu này (hỗ trợ di động)",
                    key=f"toeic_mobile_ask_{view_context}_{session_id}_{quiz_item_id}",
                    use_container_width=True,
                ):
                    selection_event = {
                        "selected_text": item["content"][:300],
                        "source_type": "quiz_question",
                        "surrounding_text": item["content"][:1000],
                        "event_id": f"mobile-ask-{quiz_item_id}-{int(time.time() * 1000)}",
                    }
                processed_events = st.session_state.get(
                    SELECTION_EVENTS_KEY,
                    {},
                )
                if not isinstance(processed_events, dict):
                    processed_events = {}

                if (
                    selection_event is not None
                    and processed_events.get(event_key)
                    != selection_event["event_id"]
                ):
                    processed_events[event_key] = selection_event["event_id"]
                    st.session_state[SELECTION_EVENTS_KEY] = processed_events

                    if selection_event.get("action") == "save_vocab":
                        _render_quick_vocab_saver(
                            api_base_url,
                            token,
                            session_id=session_id,
                            item_id=quiz_item_id,
                            selection=selection_event,
                            view_context=view_context,
                        )
                    else:
                        _render_selection_tutor(
                            api_base_url,
                            token,
                            session_id=session_id,
                            item_id=quiz_item_id,
                            part_number=part_number,
                            selection=selection_event,
                            view_context=view_context,
                        )
                else:
                    existing_qv = st.session_state.get(QUICK_VOCAB_KEY, {})
                    if isinstance(existing_qv, dict) and event_key in existing_qv:
                        saved_qv = existing_qv[event_key]
                        if saved_qv.get("source_word"):
                            _render_quick_vocab_saver(
                                api_base_url,
                                token,
                                session_id=session_id,
                                item_id=quiz_item_id,
                                selection={
                                    "selected_text": saved_qv["source_word"],
                                    "source_type": "quiz_question",
                                    "surrounding_text": "",
                                },
                                view_context=view_context,
                            )

                    chats = st.session_state.get(SELECTION_CHATS_KEY, {})
                    thread = (
                        chats.get(event_key)
                        if isinstance(chats, dict)
                        else None
                    )
                    if isinstance(thread, dict):
                        _render_selection_tutor(
                            api_base_url,
                            token,
                            session_id=session_id,
                            item_id=quiz_item_id,
                            part_number=part_number,
                            selection=thread["selection_context"],
                            view_context=view_context,
                        )
            else:
                st.write(item["content"])
                for option in item.get("options", []):
                    key = option["option_key"]
                    content = option["content"]

                    if submitted and key == correct_key:
                        prefix = "✅ Đáp án đúng"
                    elif submitted and key == selected_key:
                        prefix = "❌ Bạn đã chọn"
                    else:
                        prefix = "•"

                    st.write(f"{prefix} — {key}. {content}")

            if submitted and selected_key is not None:
                if is_correct:
                    st.success("Bạn trả lời đúng.")
                elif correct_key is not None:
                    st.error(
                        f"Bạn chọn {selected_key}; "
                        f"đáp án đúng là {correct_key}."
                    )

            explanation = item.get("explanation")
            if submitted and explanation:
                if re.search(r"[\u4e00-\u9fff]", explanation):
                    st.caption(
                        "Giải thích gốc chưa có bản tiếng Việt. "
                        "Nhấn 'Giải thích bằng Gemini' bên dưới để xem lời giải tiếng Việt chi tiết."
                    )
                else:
                    st.markdown("**Giải thích:**")
                    st.write(explanation)

            skill_codes = item.get("skill_codes", [])
            if skill_codes:
                st.caption("Kỹ năng: " + ", ".join(skill_codes))

            if not submitted:
                continue

            if not api_base_url or not token or session_id is None:
                continue

            question_id = item.get("question_id")

            if (
                isinstance(question_id, bool)
                or not isinstance(question_id, int)
                or question_id <= 0
            ):
                st.warning(
                    "Không tìm thấy question_id hợp lệ cho câu hỏi này."
                )
                continue

            cache_key = f"{session_id}:{question_id}"
            tutor_result = tutor_cache.get(cache_key)

            if tutor_result is None:
                if st.button(
                    "Giải thích bằng Gemini",
                    key=(
                        f"toeic_tutor_{view_context}_"
                        f"{session_id}_{question_id}"
                    ),
                    use_container_width=True,
                ):
                    try:
                        with st.spinner("Gemini đang phân tích câu hỏi..."):
                            with TutorAPIClient(
                                base_url=api_base_url,
                                access_token=token,
                            ) as client:
                                tutor_result = client.explain_question(
                                    question_id
                                )

                    except (TutorAPIError, ValueError) as exc:
                        st.error(str(exc))

                    else:
                        tutor_cache[cache_key] = tutor_result
                        st.session_state[TUTOR_EXPLANATIONS_KEY] = tutor_cache
                        st.rerun()

            else:
                with st.expander(
                    "Gia sư Gemini giải thích",
                    expanded=True,
                ):
                    tutor_correct_key = tutor_result["correct_option_key"]

                    if (
                        correct_key is not None
                        and tutor_correct_key != correct_key
                    ):
                        st.warning(
                            "Đáp án từ Tutor API khác đáp án "
                            "được lưu trong kết quả bài làm. "
                            "Hãy kiểm tra lại dữ liệu câu hỏi."
                        )

                    st.markdown("**Lời giải từ Gemini:**")
                    st.markdown(tutor_result["explanation"])


def _render_result(
    result: dict[str, Any],
    api_base_url: str,
    token: str,
) -> None:
    """Display the score and review after submission."""
    st.divider()
    st.subheader("Kết quả bài luyện")

    total = result["total_questions"]
    answered = result["answered_count"]
    correct = result["correct_count"]
    accuracy = result["accuracy_percent"]

    score_info = estimate_toeic_reading_score(correct, total)
    est_score = result.get("estimated_reading_score") or score_info["estimated_reading_score"]

    col1, col2, col3, col4 = st.columns(4)

    col1.metric("Số câu đúng", f"{correct}/{total}")
    col2.metric("Độ chính xác", f"{accuracy:.2f}%")
    col3.metric(
        "Điểm Reading ước lượng",
        f"{est_score} (±{score_info['margin_of_error']})",
        help=f"Khoảng ước lượng heuristic: {score_info['score_range_label']}/495 (mang tính tham khảo).",
    )
    col4.metric("Mức trình độ", score_info["band_label"])

    calibration_note = (
        f"Ước lượng heuristic từ Full Test 100 câu (khoảng {score_info['score_range_label']}/495)."
        if score_info["is_full_test_calibration"]
        else (
            f"Ước lượng heuristic tham khảo từ {total} câu "
            f"(khoảng {score_info['score_range_label']}/495 · đã trả lời {answered}/{total})."
        )
    )
    st.caption(f"Mã bài luyện: {result['session_id']} · {calibration_note}")

    if total >= 100:
        part_counts: dict[int, list[int]] = {}
        for item in result.get("items", []):
            p = int(item.get("part", 5))
            bucket = part_counts.setdefault(p, [0, 0])
            bucket[0] += 1
            if item.get("is_correct"):
                bucket[1] += 1

        with st.container(border=True):
            st.success(
                f"Đã lưu kết quả Đánh giá đầu vào Reading: **{est_score}/495 ({score_info['band_label']})**."
            )
            if part_counts:
                p_cols = st.columns(len(part_counts))
                for col, p_num in zip(p_cols, sorted(part_counts.keys())):
                    tot_p, cor_p = part_counts[p_num]
                    pct_p = round(cor_p / tot_p * 100.0, 1) if tot_p else 0.0
                    col.metric(f"Part {p_num}", f"{cor_p}/{tot_p} ({pct_p}%)")

            if st.button(
                "Tạo lộ trình học từ điểm đầu vào này",
                key=f"toeic_create_plan_from_placement_{result['session_id']}",
                type="primary",
                use_container_width=True,
            ):
                st.session_state["toeic_plan_current_score"] = int(est_score)
                st.session_state.pop("toeic_plan_rec_sig", None)
                st.session_state["toeic_active_nav"] = "planner"
                st.rerun()

    pacing_map = result.get("_pacing_by_part")
    if isinstance(pacing_map, dict) and pacing_map:
        ets_targets = {"5": 25, "6": 40, "7": 65}
        with st.container(border=True):
            st.markdown("**Phân tích tốc độ làm bài theo Part (giây/câu)**")
            p_cols = st.columns(len(pacing_map))
            for col, (p_key, avg_s) in zip(p_cols, sorted(pacing_map.items())):
                target_s = ets_targets.get(p_key, 30)
                delta_s = round(float(avg_s) - target_s, 1)
                col.metric(
                    f"Part {p_key} (chuẩn ~{target_s}s)",
                    f"{avg_s}s/câu",
                    delta=f"{delta_s:+.1f}s",
                    delta_color="inverse",
                )

    _render_review_items(
        result.get("items", []),
        submitted=True,
        api_base_url=api_base_url,
        token=token,
        session_id=result["session_id"],
        view_context="result",
    )

    if st.button(
        "Ẩn kết quả",
        key="toeic_hide_result",
    ):
        st.session_state[RESULT_KEY] = None
        st.rerun()


def _history_label(item: dict[str, Any]) -> str:
    """Format a quiz session for the history selector."""
    status = STATUS_LABELS.get(
        item["status"],
        item["status"],
    )
    started_at = item.get("started_at", "")
    return f"Bài #{item['id']} · {status} · {started_at}"


def _render_history_detail(
    detail: dict[str, Any],
    api_base_url: str,
    token: str,
) -> None:
    """Display a saved session without revealing unfinished answers."""
    st.divider()
    st.subheader(f"Chi tiết bài luyện #{detail['id']}")

    status = detail["status"]
    total = detail["question_count"]
    answered = detail["answered_count"]

    col1, col2 = st.columns(2)
    col1.metric("Số câu hỏi", total)
    col2.metric("Đã trả lời", answered)

    if status == "submitted":
        score_info = estimate_toeic_reading_score(
            int(detail.get("correct_count") or 0),
            int(total or 0),
        )
        est_score = detail.get("estimated_reading_score") or score_info["estimated_reading_score"]
        col1, col2, col3 = st.columns(3)
        col1.metric(
            "Số câu đúng",
            f"{detail['correct_count']}/{total}",
        )
        accuracy = detail.get("accuracy_percent")
        if accuracy is not None:
            col2.metric("Độ chính xác", f"{accuracy:.2f}%")
        col3.metric("Điểm Reading ước tính", f"{est_score}/495")

        _render_review_items(
            detail.get("items", []),
            submitted=True,
            api_base_url=api_base_url,
            token=token,
            session_id=detail["id"],
            view_context="history",
        )
    else:
        st.info(
            "Bài này chưa được nộp. "
            "Đáp án đúng và lời giải chưa được hiển thị."
        )
        if st.button(
            "Tiếp tục làm bài này",
            type="primary",
            key=f"toeic_resume_from_history_{detail['id']}",
        ):
            st.session_state[ACTIVE_QUIZ_KEY] = _normalize_detail_to_active_quiz(detail)
            st.session_state[RESULT_KEY] = None
            st.session_state[DETAIL_KEY] = None
            st.session_state[RESUME_CHECKED_KEY] = True
            st.rerun()

        _render_review_items(
            detail.get("items", []),
            submitted=False,
        )


def _render_history(
    api_base_url: str,
    token: str,
) -> None:
    """Display the authenticated user's quiz history."""
    st.subheader("Lịch sử luyện tập")

    if st.button(
        "Tải lịch sử",
        key="toeic_load_history",
        type="primary",
    ):
        try:
            with _get_client(api_base_url, token) as client:
                history = client.list_sessions(
                    limit=20,
                    offset=0,
                )
        except (QuizAPIError, ValueError) as exc:
            st.error(str(exc))
        else:
            st.session_state[HISTORY_KEY] = history
            st.session_state[DETAIL_KEY] = None

    history = st.session_state.get(HISTORY_KEY)

    if not history:
        st.info(
            "Nhấn 'Tải lịch sử' để xem các bài luyện đã thực hiện."
        )
        return

    items = history.get("items", [])
    total = history.get("total", len(items))

    st.caption(f"Tìm thấy {total} bài luyện.")

    if not items:
        st.info("Bạn chưa có bài luyện nào.")
        return

    rows = []
    for item in items:
        rows.append(
            {
                "Mã bài": item["id"],
                "Trạng thái": STATUS_LABELS.get(
                    item["status"],
                    item["status"],
                ),
                "Thời gian bắt đầu": item["started_at"],
                "Số câu": item["question_count"],
                "Đã trả lời": item["answered_count"],
                "Số câu đúng": item.get("correct_count"),
                "Độ chính xác (%)": item.get("accuracy_percent"),
            }
        )

    st.dataframe(
        rows,
        use_container_width=True,
        hide_index=True,
    )

    item_by_id = {item["id"]: item for item in items}

    selected_session_id = st.selectbox(
        "Chọn bài luyện muốn xem lại",
        options=list(item_by_id.keys()),
        format_func=lambda session_id, lookup=item_by_id: (
            _history_label(lookup[session_id])
        ),
        key="toeic_history_session_selector",
    )

    if st.button(
        "Xem lại bài đã chọn",
        key="toeic_review_history",
    ):
        try:
            with _get_client(api_base_url, token) as client:
                detail = client.get_session(selected_session_id)
        except (QuizAPIError, ValueError) as exc:
            st.error(str(exc))
        else:
            st.session_state[DETAIL_KEY] = detail

    detail = st.session_state.get(DETAIL_KEY)

    if detail and detail.get("id") == selected_session_id:
        _render_history_detail(
            detail,
            api_base_url,
            token,
        )


def render_quiz_interface(api_base_url: str) -> None:
    """Render the quiz interface for an authenticated user."""
    token = get_active_token(st.session_state)
    if not token:
        st.info(
            "Vui lòng đăng nhập để bắt đầu luyện TOEIC "
            "và xem lịch sử bài làm."
        )
        return

    st.header("Luyện thi TOEIC Reading (Part 5–7)")

    practice_tab, history_tab = st.tabs(
        ["Luyện tập", "Lịch sử bài làm"]
    )

    with practice_tab:
        active_quiz = st.session_state.get(ACTIVE_QUIZ_KEY)

        if not (
            active_quiz
            and active_quiz.get("status") == "in_progress"
        ):
            restored = _try_restore_in_progress_quiz(api_base_url, token)
            if restored is not None:
                active_quiz = restored

        if (
            active_quiz
            and active_quiz.get("status") == "in_progress"
        ):
            _render_active_quiz(
                api_base_url,
                token,
                active_quiz,
            )
        else:
            _render_create_form(
                api_base_url,
                token,
            )

        result = st.session_state.get(RESULT_KEY)

        if result:
            _render_result(result, api_base_url, token)

    with history_tab:
        _render_history(
            api_base_url,
            token,
        )
