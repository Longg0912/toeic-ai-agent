"""Streamlit UI for Vocabulary Notebook and SM-2 Spaced Repetition Flashcards."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
import streamlit as st

from frontend.auth_ui import TOKEN_KEY

REVEAL_CARD_KEY = "toeic_vocab_reveal_card_id"


def _auth_headers() -> dict[str, str] | None:
    token = st.session_state.get(TOKEN_KEY)
    if not isinstance(token, str) or not token.strip():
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
) -> tuple[dict[str, Any] | None, str | None]:
    headers = _auth_headers()
    if headers is None:
        return None, "Vui lòng đăng nhập để sử dụng Sổ từ vựng."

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
                headers={"Authorization": headers["Authorization"]},
            )
    except httpx.RequestError:
        return None, "Không thể kết nối tới FastAPI Backend."

    if response.status_code >= 400:
        return None, f"Xuất file thất bại (HTTP {response.status_code})."
    return response.content, None


def _format_next_review(ts: float, is_due: bool) -> str:
    if is_due:
        return "Đến hạn ôn ngay"
    dt = datetime.fromtimestamp(ts)
    return dt.strftime("%d/%m/%Y %H:%M")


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

            st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)
            st.caption("Đánh giá mức độ ghi nhớ của bạn:")

            c1, c2, c3, c4 = st.columns(4)
            ratings = [
                (c1, "again", "Quên (Học lại)"),
                (c2, "hard", "Khó"),
                (c3, "good", "Tốt"),
                (c4, "easy", "Dễ"),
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
    params: dict[str, Any] = {"status": status_map[status_label], "limit": 100}
    if search.strip():
        params["search"] = search.strip()

    data, error = _vocab_request("GET", api_base_url, "/vocab", params=params)
    if error:
        st.error(error)
        return

    items = (data or {}).get("items", [])
    c_cap, c_exp = st.columns([2.2, 1])
    with c_cap:
        st.caption(f"Hiển thị {len(items)} / {(data or {}).get('total', len(items))} từ.")
    with c_exp:
        if items:
            csv_bytes, exp_err = _download_anki_csv(
                api_base_url,
                status_filter=status_map[status_label],
            )
            if exp_err:
                st.error(exp_err)
            elif csv_bytes is not None:
                st.download_button(
                    "Xuất Anki CSV",
                    data=csv_bytes,
                    file_name="toeic_vocab_anki.csv",
                    mime="text/csv",
                    key=f"vocab_export_anki_{status_map[status_label]}",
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
                        st.rerun()

            if st.button("Xóa thẻ này", key=f"vocab_delete_{cid}", use_container_width=True):
                _, err = _vocab_request("DELETE", api_base_url, f"/vocab/{cid}")
                if err:
                    st.error(err)
                else:
                    st.rerun()


def _render_add_vocab_tab(api_base_url: str) -> None:
    st.markdown("#### Thêm từ hoặc cụm từ TOEIC mới")
    with st.form("vocab_create_form", clear_on_submit=True):
        c1, c2, c3 = st.columns([2, 1, 1.2])
        with c1:
            word = st.text_input("Từ / Cụm từ tiếng Anh", placeholder="reimbursement")
        with c2:
            part_of_speech = st.selectbox(
                "Từ loại",
                options=["", "noun", "verb", "adj", "adv", "phrase", "prep"],
                index=0,
            )
        with c3:
            phonetic = st.text_input("Phiên âm (tùy chọn)", placeholder="/ˌriː.ɪmˈbɜːrs.mənt/")

        meaning = st.text_input("Nghĩa tiếng Việt", placeholder="sự hoàn tiền, bồi hoàn công tác phí")
        example = st.text_area(
            "Câu ví dụ (tùy chọn)",
            placeholder="Employees must submit receipts to claim travel reimbursement.",
            height=80,
        )
        note = st.text_input("Ghi chú (tùy chọn)", placeholder="Thường gặp trong TOEIC Part 6 & Part 7")

        submitted = st.form_submit_button(
            "Lưu vào Sổ từ vựng",
            type="primary",
            use_container_width=True,
        )

    if not submitted:
        return

    if not word.strip() or not meaning.strip():
        st.error("Vui lòng nhập đầy đủ Từ tiếng Anh và Nghĩa tiếng Việt.")
        return

    created, err = _vocab_request(
        "POST",
        api_base_url,
        "/vocab",
        json_body={
            "word": word.strip(),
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
        st.success(f"Đã thêm '{(created or {}).get('word')}' vào Sổ từ vựng.")


def render_vocab_interface(api_base_url: str) -> None:
    """Render the Vocabulary Notebook & SM-2 Flashcard workspace."""
    st.header("Sổ từ vựng & Ôn tập SRS")
    st.caption(
        "Lưu từ vựng TOEIC quan trọng và ôn tập theo thuật toán lặp lại ngắt quãng (SM-2)."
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
