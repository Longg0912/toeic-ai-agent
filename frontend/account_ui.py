"""Streamlit UI for Student Account Settings, Quota Telemetry, and Password Change."""

from __future__ import annotations

from typing import Any

import httpx
import streamlit as st

from frontend.auth_ui import get_active_token

COMMON_TIMEZONES = [
    "Asia/Ho_Chi_Minh",
    "Asia/Bangkok",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Singapore",
    "UTC",
    "Europe/London",
    "America/New_York",
    "America/Los_Angeles",
    "Australia/Sydney",
]


def _account_request(
    method: str,
    api_base_url: str,
    endpoint: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    token = get_active_token(st.session_state)
    if not token:
        return None, "Vui lòng đăng nhập để quản lý tài khoản."

    try:
        with httpx.Client(
            base_url=api_base_url.rstrip("/"),
            timeout=15.0,
            trust_env=False,
        ) as client:
            resp = client.request(
                method,
                endpoint,
                json=json_body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
            )
    except httpx.RequestError:
        return None, "Không thể kết nối tới FastAPI Backend."

    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
            if isinstance(detail, str):
                return None, detail
        except Exception:
            pass
        return None, f"Yêu cầu thất bại (HTTP {resp.status_code})."

    try:
        return resp.json(), None
    except ValueError:
        return None, "Phản hồi từ Backend không hợp lệ."


def render_account_interface(api_base_url: str) -> None:
    """Render the centralized Account Settings, Quotas, and Security workspace."""
    st.header("Hồ sơ & Cài đặt tài khoản")
    st.caption(
        "Cập nhật mục tiêu TOEIC Reading (0–495), múi giờ học tập, theo dõi hạn mức AI "
        "và đổi mật khẩu ngay trong phiên đăng nhập."
    )

    settings_data, err = _account_request("GET", api_base_url, "/auth/account-settings")
    if err or not settings_data:
        st.error(err or "Không thể tải thông tin tài khoản.")
        return

    with st.container(border=True):
        st.subheader("Hạn mức sử dụng & Lưu trữ")
        ai_used = int(settings_data.get("ai_quota_used_today", 0))
        ai_limit = max(1, int(settings_data.get("ai_quota_daily_limit", 100)))
        docs_cnt = int(settings_data.get("personal_docs_count", 0))
        docs_max = max(1, int(settings_data.get("personal_docs_max", 20)))
        used_mb = round(int(settings_data.get("personal_storage_used_bytes", 0)) / (1024 * 1024), 2)
        max_mb = round(max(1, int(settings_data.get("personal_storage_max_bytes", 50 * 1024 * 1024))) / (1024 * 1024), 1)

        c1, c2, c3 = st.columns(3)
        c1.metric("Tài khoản", settings_data.get("email", ""))
        c2.metric("Lượt hỏi AI hôm nay", f"{ai_used}/{ai_limit}")
        c3.metric("Tài liệu cá nhân", f"{docs_cnt}/{docs_max} tệp ({used_mb}/{max_mb} MB)")

        st.progress(
            min(1.0, ai_used / ai_limit),
            text=f"Hạn mức Gia sư AI trong ngày: {ai_used}/{ai_limit} lượt",
        )
        st.progress(
            min(1.0, used_mb / max_mb if max_mb > 0 else 0.0),
            text=f"Dung lượng Personal RAG đã dùng: {used_mb} MB / {max_mb} MB",
        )

    st.divider()

    col_pref, col_pwd = st.columns(2, gap="large")

    with col_pref:
        with st.container(border=True):
            st.subheader("Mục tiêu & Cá nhân hóa")
            raw_target = settings_data.get("target_score")
            if isinstance(raw_target, int) and 0 <= raw_target <= 495:
                default_target = raw_target
            else:
                default_target = 350

            cur_tz = settings_data.get("timezone") or "Asia/Ho_Chi_Minh"
            tz_options = list(COMMON_TIMEZONES)
            if cur_tz not in tz_options:
                tz_options.insert(0, cur_tz)

            with st.form("account_preferences_form"):
                new_target = st.number_input(
                    "Điểm TOEIC Reading mục tiêu (0–495)",
                    min_value=0,
                    max_value=495,
                    value=default_target,
                    step=5,
                )
                new_tz = st.selectbox(
                    "Múi giờ học tập (tính chuỗi ngày học & lịch nhiệm vụ)",
                    options=tz_options,
                    index=tz_options.index(cur_tz),
                )
                save_pref = st.form_submit_button(
                    "Lưu cài đặt học tập",
                    type="primary",
                    use_container_width=True,
                )

            if save_pref:
                _, u_err = _account_request(
                    "PATCH",
                    api_base_url,
                    "/auth/account-settings",
                    json_body={
                        "target_score": int(new_target),
                        "timezone": new_tz,
                    },
                )
                if u_err:
                    st.error(u_err)
                else:
                    st.success("Đã cập nhật mục tiêu học tập và múi giờ thành công!")
                    st.rerun()

    with col_pwd:
        with st.container(border=True):
            st.subheader("Đổi mật khẩu")
            with st.form("account_change_password_form", clear_on_submit=True):
                current_pwd = st.text_input("Mật khẩu hiện tại", type="password")
                new_pwd = st.text_input("Mật khẩu mới (12–128 ký tự)", type="password")
                confirm_pwd = st.text_input("Xác nhận mật khẩu mới", type="password")
                save_pwd = st.form_submit_button(
                    "Cập nhật mật khẩu",
                    type="primary",
                    use_container_width=True,
                )

            if save_pwd:
                if not current_pwd or not new_pwd or not confirm_pwd:
                    st.error("Vui lòng điền đầy đủ các trường mật khẩu.")
                elif new_pwd != confirm_pwd:
                    st.error("Mật khẩu mới và mật khẩu xác nhận không khớp.")
                elif not 12 <= len(new_pwd) <= 128:
                    st.error("Mật khẩu mới phải có từ 12 đến 128 ký tự.")
                else:
                    res, p_err = _account_request(
                        "POST",
                        api_base_url,
                        "/auth/change-password",
                        json_body={
                            "current_password": current_pwd,
                            "new_password": new_pwd,
                        },
                    )
                    if p_err:
                        st.error(p_err)
                    else:
                        st.success((res or {}).get("message", "Đổi mật khẩu thành công."))
