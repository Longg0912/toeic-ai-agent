"""Streamlit UI for TOEIC Vocabulary Notebook & SM-2 Spaced Repetition (SRS)."""

from __future__ import annotations

import json as _json
from datetime import datetime
from typing import Any

import httpx
import streamlit as st
import streamlit.components.v1 as components

from backend.app.services.vocab_service import predict_sm2_intervals
from frontend.auth_ui import get_active_token

REVEAL_CARD_KEY = "toeic_vocab_revealed_card_id"
ANKI_CACHE_KEY = "toeic_vocab_anki_export_cache"
AUTOFILL_DRAFT_KEY = "toeic_vocab_autofill_draft"


def _auth_headers() -> dict[str, str] | None:
    token = get_active_token(st.session_state)
    if not token:
        return None
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }


def _vocab_request(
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
        return None, "Vui lòng đăng nhập để sử dụng Sổ từ vựng."

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=timeout,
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


def _download_anki_csv(
    api_base_url: str,
    *,
    status_filter: str = "all",
) -> tuple[bytes | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để xuất file Anki."

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=20.0,
            trust_env=False,
        ) as client:
            response = client.get(
                "/vocab/export/anki",
                params={"status": status_filter},
                headers=headers,
            )
    except httpx.RequestError:
        return None, "Không thể kết nối tới Backend để xuất Anki CSV."

    if response.status_code >= 400:
        return None, f"Xuất Anki CSV thất bại (HTTP {response.status_code})."
    return response.content, None


def _format_next_review(ts: float, is_due: bool) -> str:
    if is_due:
        return "Đến hạn ngay bây giờ"
    dt = datetime.fromtimestamp(ts)
    return dt.strftime("%d/%m/%Y %H:%M")


def _format_interval_hint(days: int) -> str:
    if days <= 0:
        return "Hôm nay"
    if days == 1:
        return "1 ngày"
    return f"{days} ngày"


def _render_pronunciation_buttons(word: str, example: str | None = None) -> None:
    """Render zero-cost browser Web Speech API pronunciation buttons (US & UK)."""
    word_js = _json.dumps(word)
    ex_js = _json.dumps(example or "")
    has_ex = bool(example and example.strip())
    ex_btn = (
        "<button type=\"button\" class=\"tts-btn\" onclick=\"speakText(EX, 'en-US')\">Nghe câu ví dụ</button>"
        if has_ex
        else ""
    )
    html_code = f"""
    <style>
      .tts-row {{
        display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      }}
      .tts-btn {{
        border: 1px solid rgba(148,163,184,0.45);
        background: rgba(37,99,235,0.14);
        color: #60a5fa;
        border-radius: 8px;
        padding: 5px 11px;
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
      }}
      .tts-btn:hover {{ background: rgba(37,99,235,0.28); }}
    </style>
    <div class="tts-row">
      <button type="button" class="tts-btn" onclick="speakText(WORD, 'en-US')">Nghe phát âm (US)</button>
      <button type="button" class="tts-btn" onclick="speakText(WORD, 'en-GB')">Nghe phát âm (UK)</button>
      {ex_btn}
    </div>
    <script>
      const WORD = {word_js};
      const EX = {ex_js};
      function speakText(text, lang) {{
        if (!text || !("speechSynthesis" in window)) return;
        window.speechSynthesis.cancel();
        const u = new SpeechSynthesisUtterance(text);
        u.lang = lang;
        u.rate = 0.95;
        window.speechSynthesis.speak(u);
      }}
    </script>
    """
    components.html(html_code, height=40)


def _render_flashcard_review_tab(api_base_url: str) -> None:
    data, error = _vocab_request("GET", api_base_url, "/vocab/review-queue", params={"limit": 20})
    if error:
        st.error(error)
        return

    items = (data or {}).get("items", [])
    if not items:
        st.success("Bạn đã hoàn thành tất cả thẻ từ vựng đến hạn hôm nay.")
        st.caption("Hãy thêm từ mới ở tab 'Thêm từ mới' để tiếp tục mở rộng vốn từ TOEIC.")
        return

    card = items[0]
    card_id = card["id"]
    st.caption(f"Còn {len(items)} thẻ cần ôn trong phiên này.")

    with st.container(border=True):
        st.markdown(f"### {card['word']}")
        meta_parts = []
        if card.get("part_of_speech"):
            meta_parts.append(card["part_of_speech"])
        if card.get("phonetic"):
            meta_parts.append(card["phonetic"])
        if meta_parts:
            st.caption(" · ".join(meta_parts))

        revealed = st.session_state.get(REVEAL_CARD_KEY) == card_id
        _render_pronunciation_buttons(
            card["word"],
            card.get("example") if revealed else None,
        )

        if not revealed:
            if st.button(
                "Hiện nghĩa & ví dụ",
                key=f"vocab_reveal_{card_id}",
                type="primary",
                use_container_width=True,
            ):
                st.session_state[REVEAL_CARD_KEY] = card_id
                st.rerun()
        else:
            st.divider()
            st.markdown(f"**Nghĩa:** {card['meaning']}")
            if card.get("example"):
                st.markdown(f"**Ví dụ:** {card['example']}")
            if card.get("note"):
                st.caption(f"Ghi chú: {card['note']}")

            st.markdown("<div style='height: 0.4rem;'></div>", unsafe_allow_html=True)
            st.caption("Đánh giá mức độ ghi nhớ (hiển thị chu kỳ ôn SM-2 dự kiến):")

            intervals = predict_sm2_intervals(
                repetition=int(card.get("repetition", 0)),
                interval_days=int(card.get("interval_days", 0)),
                ease_factor=float(card.get("ease_factor", 2.5)),
            )

            c1, c2, c3, c4 = st.columns(4)
            ratings = [
                (c1, "again", f"Quên ({_format_interval_hint(intervals['again'])})"),
                (c2, "hard", f"Khó ({_format_interval_hint(intervals['hard'])})"),
                (c3, "good", f"Tốt ({_format_interval_hint(intervals['good'])})"),
                (c4, "easy", f"Dễ ({_format_interval_hint(intervals['easy'])})"),
            ]
            for col, rating_key, label in ratings:
                with col:
                    if st.button(
                        label,
                        key=f"vocab_rate_{card_id}_{rating_key}",
                        type="primary" if rating_key == "good" else "secondary",
                        use_container_width=True,
                    ):
                        _, err = _vocab_request(
                            "POST",
                            api_base_url,
                            f"/vocab/{card_id}/review",
                            json_body={"rating": rating_key},
                        )
                        if err:
                            st.error(err)
                        else:
                            st.session_state.pop(REVEAL_CARD_KEY, None)
                            st.rerun()


def _render_vocab_list_tab(api_base_url: str) -> None:
    col_search, col_status = st.columns([2, 1])
    with col_search:
        search = st.text_input(
            "Tìm từ hoặc nghĩa",
            placeholder="Nhập từ tiếng Anh hoặc nghĩa tiếng Việt...",
            key="vocab_list_search",
        )
    with col_status:
        status_label = st.selectbox(
            "Trạng thái",
            options=["Tất cả", "Cần ôn", "Đang học", "Đã thuộc"],
            key="vocab_list_status",
        )

    status_map = {
        "Tất cả": "all",
        "Cần ôn": "due",
        "Đang học": "learning",
        "Đã thuộc": "mastered",
    }
    current_status = status_map[status_label]
    params: dict[str, Any] = {"status": current_status, "limit": 100}
    if search.strip():
        params["search"] = search.strip()

    data, error = _vocab_request("GET", api_base_url, "/vocab", params=params)
    if error:
        st.error(error)
        return

    items = (data or {}).get("items", [])
    c_cap, c_exp = st.columns([2.0, 1.2])
    with c_cap:
        st.caption(f"Hiển thị {len(items)} / {(data or {}).get('total', len(items))} từ.")
    with c_exp:
        if items:
            cache = st.session_state.get(ANKI_CACHE_KEY, {})
            if not isinstance(cache, dict):
                cache = {}
            cached_bytes = cache.get(current_status)
            if cached_bytes is None:
                if st.button(
                    "Tạo file Anki CSV",
                    key=f"vocab_prepare_anki_{current_status}",
                    use_container_width=True,
                ):
                    csv_bytes, exp_err = _download_anki_csv(
                        api_base_url,
                        status_filter=current_status,
                    )
                    if exp_err:
                        st.error(exp_err)
                    elif csv_bytes is not None:
                        cache[current_status] = csv_bytes
                        st.session_state[ANKI_CACHE_KEY] = cache
                        st.rerun()
            else:
                st.download_button(
                    "Tải Anki CSV (.csv)",
                    data=cached_bytes,
                    file_name="toeic_vocab_anki.csv",
                    mime="text/csv",
                    key=f"vocab_export_anki_{current_status}",
                    type="primary",
                    use_container_width=True,
                )

    if not items:
        st.info("Chưa có từ vựng nào khớp bộ lọc.")
        return

    for card in items:
        cid = card["id"]
        badge = "Đã thuộc" if card["is_mastered"] else ("Cần ôn" if card["is_due"] else "Đang học")
        header = f"{card['word']} — {card['meaning']} · {badge}"
        with st.expander(header, expanded=False):
            st.caption(
                f"Chu kỳ hiện tại: {card['interval_days']} ngày · "
                f"Lần ôn tiếp theo: {_format_next_review(card['next_review_at'], card['is_due'])}"
            )
            with st.form(f"vocab_edit_form_{cid}"):
                c1, c2 = st.columns(2)
                with c1:
                    new_pos = st.text_input(
                        "Từ loại",
                        value=card.get("part_of_speech") or "",
                        key=f"vocab_edit_pos_{cid}",
                    )
                with c2:
                    new_phonetic = st.text_input(
                        "Phiên âm",
                        value=card.get("phonetic") or "",
                        key=f"vocab_edit_ph_{cid}",
                    )
                new_meaning = st.text_input(
                    "Nghĩa tiếng Việt",
                    value=card.get("meaning") or "",
                    key=f"vocab_edit_mean_{cid}",
                )
                new_example = st.text_area(
                    "Ví dụ",
                    value=card.get("example") or "",
                    key=f"vocab_edit_ex_{cid}",
                    height=70,
                )
                new_note = st.text_input(
                    "Ghi chú",
                    value=card.get("note") or "",
                    key=f"vocab_edit_note_{cid}",
                )
                save = st.form_submit_button("Lưu thay đổi", type="primary", use_container_width=True)

            if save:
                if not new_meaning.strip():
                    st.error("Nghĩa không được để trống.")
                else:
                    _, err = _vocab_request(
                        "PATCH",
                        api_base_url,
                        f"/vocab/{cid}",
                        json_body={
                            "meaning": new_meaning.strip(),
                            "part_of_speech": new_pos.strip(),
                            "phonetic": new_phonetic.strip(),
                            "example": new_example.strip(),
                            "note": new_note.strip(),
                        },
                    )
                    if err:
                        st.error(err)
                    else:
                        st.session_state.pop(ANKI_CACHE_KEY, None)
                        st.rerun()

            confirm_del_key = f"vocab_confirm_del_{cid}"
            if not st.session_state.get(confirm_del_key):
                if st.button("Xóa thẻ này", key=f"vocab_delete_{cid}", use_container_width=True):
                    st.session_state[confirm_del_key] = True
                    st.rerun()
            else:
                st.warning(f"Xác nhận xóa vĩnh viễn thẻ '{card['word']}'?")
                cd1, cd2 = st.columns(2)
                if cd1.button(
                    "Xác nhận xóa",
                    key=f"vocab_delete_yes_{cid}",
                    type="primary",
                    use_container_width=True,
                ):
                    st.session_state.pop(confirm_del_key, None)
                    _, err = _vocab_request("DELETE", api_base_url, f"/vocab/{cid}")
                    if err:
                        st.error(err)
                    else:
                        st.session_state.pop(ANKI_CACHE_KEY, None)
                        st.rerun()
                if cd2.button(
                    "Hủy",
                    key=f"vocab_delete_no_{cid}",
                    use_container_width=True,
                ):
                    st.session_state.pop(confirm_del_key, None)
                    st.rerun()


def _render_add_vocab_tab(api_base_url: str) -> None:
    st.markdown("#### Thêm từ hoặc cụm từ TOEIC mới")
    st.caption(
        "Nhập từ tiếng Anh rồi bấm **AI điền nhanh** để Gemini tự điền từ loại, phiên âm IPA, "
        "nghĩa sát ngữ cảnh TOEIC và câu ví dụ."
    )

    draft = st.session_state.get(AUTOFILL_DRAFT_KEY)
    if not isinstance(draft, dict):
        draft = {
            "word": "",
            "part_of_speech": "",
            "phonetic": "",
            "meaning": "",
            "example": "",
            "note": "",
        }

    c_w, c_ai = st.columns([2.6, 1.4])
    with c_w:
        word_input = st.text_input(
            "Từ / Cụm từ tiếng Anh",
            value=draft["word"],
            placeholder="reimbursement",
            key="vocab_add_word_input",
        )
    with c_ai:
        st.markdown("<div style='height: 1.75rem;'></div>", unsafe_allow_html=True)
        if st.button(
            "AI điền nhanh",
            key="vocab_ai_autofill_btn",
            use_container_width=True,
        ):
            if not word_input.strip():
                st.warning("Hãy nhập từ tiếng Anh trước khi bấm AI điền nhanh.")
            else:
                with st.spinner("Gemini đang điền thẻ từ vựng..."):
                    filled, err = _vocab_request(
                        "POST",
                        api_base_url,
                        "/vocab/ai-autofill",
                        json_body={"word": word_input.strip()},
                        timeout=25.0,
                    )
                if err:
                    st.warning(err)
                elif filled:
                    st.session_state[AUTOFILL_DRAFT_KEY] = {
                        "word": filled.get("word") or word_input.strip(),
                        "part_of_speech": filled.get("part_of_speech") or "",
                        "phonetic": filled.get("phonetic") or "",
                        "meaning": filled.get("meaning") or "",
                        "example": filled.get("example") or "",
                        "note": filled.get("note") or "",
                    }
                    st.session_state["vocab_add_word_input"] = filled.get("word") or word_input.strip()
                    st.session_state["vocab_add_pos_input"] = filled.get("part_of_speech") or ""
                    st.session_state["vocab_add_ipa_input"] = filled.get("phonetic") or ""
                    st.session_state["vocab_add_meaning_input"] = filled.get("meaning") or ""
                    st.session_state["vocab_add_example_input"] = filled.get("example") or ""
                    st.session_state["vocab_add_note_input"] = filled.get("note") or ""
                    st.rerun()

    pos_options = ["", "noun", "verb", "adjective", "adverb", "preposition", "conjunction", "phrase"]
    current_pos = st.session_state.get("vocab_add_pos_input", draft.get("part_of_speech", ""))
    if current_pos not in pos_options:
        pos_options.append(current_pos)

    c2, c3 = st.columns([1, 1.4])
    with c2:
        part_of_speech = st.selectbox(
            "Từ loại",
            options=pos_options,
            index=pos_options.index(current_pos),
            key="vocab_add_pos_input",
        )
    with c3:
        phonetic = st.text_input(
            "Phiên âm IPA (tùy chọn)",
            value=draft["phonetic"],
            placeholder="/ˌriː.ɪmˈbɜːrs.mənt/",
            key="vocab_add_ipa_input",
        )

    meaning = st.text_input(
        "Nghĩa tiếng Việt",
        value=draft["meaning"],
        placeholder="sự hoàn tiền, bồi hoàn công tác phí",
        key="vocab_add_meaning_input",
    )
    example = st.text_area(
        "Câu ví dụ (tùy chọn)",
        value=draft["example"],
        placeholder="Employees must submit receipts to claim travel reimbursement.",
        height=80,
        key="vocab_add_example_input",
    )
    note = st.text_input(
        "Ghi chú (tùy chọn)",
        value=draft["note"],
        placeholder="Thường gặp trong TOEIC Part 6 & Part 7",
        key="vocab_add_note_input",
    )

    if st.button(
        "Lưu vào Sổ từ vựng",
        type="primary",
        use_container_width=True,
        key="vocab_add_save_btn",
    ):
        if not word_input.strip() or not meaning.strip():
            st.error("Vui lòng nhập đầy đủ Từ tiếng Anh và Nghĩa tiếng Việt.")
            return

        created, err = _vocab_request(
            "POST",
            api_base_url,
            "/vocab",
            json_body={
                "word": word_input.strip(),
                "meaning": meaning.strip(),
                "part_of_speech": part_of_speech or None,
                "phonetic": phonetic.strip() or None,
                "example": example.strip() or None,
                "note": note.strip() or None,
            },
        )
        if err:
            st.error(err)
        else:
            st.session_state.pop(AUTOFILL_DRAFT_KEY, None)
            st.session_state.pop(ANKI_CACHE_KEY, None)
            for k in (
                "vocab_add_word_input",
                "vocab_add_pos_input",
                "vocab_add_ipa_input",
                "vocab_add_meaning_input",
                "vocab_add_example_input",
                "vocab_add_note_input",
            ):
                st.session_state.pop(k, None)
            st.success(f"Đã thêm '{(created or {}).get('word')}' vào Sổ từ vựng.")


def render_vocab_interface(api_base_url: str) -> None:
    """Render the Vocabulary Notebook & SM-2 Flashcard workspace."""
    st.header("Sổ từ vựng & Ôn tập SRS")
    st.caption(
        "Lưu từ vựng TOEIC quan trọng, nghe phát âm và ôn tập theo thuật toán lặp lại ngắt quãng (SM-2)."
    )

    summary, error = _vocab_request("GET", api_base_url, "/vocab/summary")
    if error:
        st.error(error)
        return

    summary = summary or {}
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Cần ôn hôm nay", summary.get("due_count", 0))
    m2.metric("Đang học", summary.get("learning_count", 0))
    m3.metric("Đã thuộc", summary.get("mastered_count", 0))
    m4.metric("Tổng từ vựng", summary.get("total_cards", 0))

    st.divider()

    tab_review, tab_list, tab_add = st.tabs(
        ["Ôn tập Flashcard", "Danh sách từ vựng", "Thêm từ mới"]
    )
    with tab_review:
        _render_flashcard_review_tab(api_base_url)
    with tab_list:
        _render_vocab_list_tab(api_base_url)
    with tab_add:
        _render_add_vocab_tab(api_base_url)
