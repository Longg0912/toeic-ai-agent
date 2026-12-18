"""Business logic for Vocabulary Notebook and SM-2 Spaced Repetition (SRS)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

SECONDS_PER_DAY = 86_400
MASTERED_INTERVAL_DAYS = 21


class VocabDuplicateError(Exception):
    """Raised when a user adds a word that already exists in their notebook."""


class VocabNotFoundError(Exception):
    """Raised when a vocab card does not exist or does not belong to the user."""


def _ensure_vocab_table(session: Session) -> None:
    """Create the vocab_cards table if it does not already exist."""
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS vocab_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                word TEXT NOT NULL,
                phonetic TEXT,
                part_of_speech TEXT,
                meaning TEXT NOT NULL,
                example TEXT,
                note TEXT,
                repetition INTEGER NOT NULL DEFAULT 0,
                interval_days INTEGER NOT NULL DEFAULT 0,
                ease_factor REAL NOT NULL DEFAULT 2.5,
                next_review_at REAL NOT NULL,
                last_reviewed_at REAL,
                created_at REAL NOT NULL,
                UNIQUE(user_id, word COLLATE NOCASE)
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS ix_vocab_cards_user_next_review
            ON vocab_cards (user_id, next_review_at)
            """
        )
    )


def _row_to_dict(row: Any, now: float) -> dict[str, Any]:
    interval_days = int(row[9])
    next_review_at = float(row[11])
    is_due = next_review_at <= now
    is_mastered = interval_days >= MASTERED_INTERVAL_DAYS
    return {
        "id": int(row[0]),
        "word": str(row[2]),
        "phonetic": row[3],
        "part_of_speech": row[4],
        "meaning": str(row[5]),
        "example": row[6],
        "note": row[7],
        "repetition": int(row[8]),
        "interval_days": interval_days,
        "ease_factor": round(float(row[10]), 2),
        "next_review_at": next_review_at,
        "last_reviewed_at": float(row[12]) if row[12] is not None else None,
        "created_at": float(row[13]),
        "is_due": is_due,
        "is_mastered": is_mastered,
    }


_SELECT_COLS = """
    id, user_id, word, phonetic, part_of_speech, meaning, example, note,
    repetition, interval_days, ease_factor, next_review_at, last_reviewed_at, created_at
"""


def get_vocab_summary(
    session: Session,
    *,
    user_id: int,
    now: float | None = None,
) -> dict[str, int]:
    """Return high-level SRS metrics for the user's vocabulary notebook."""
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now

    rows = session.execute(
        text(
            """
            SELECT interval_days, next_review_at
            FROM vocab_cards
            WHERE user_id = :user_id
            """
        ),
        {"user_id": user_id},
    ).fetchall()

    total = len(rows)
    due_count = 0
    mastered_count = 0
    for interval_days, next_review_at in rows:
        if float(next_review_at) <= current_time:
            due_count += 1
        if int(interval_days) >= MASTERED_INTERVAL_DAYS:
            mastered_count += 1

    learning_count = max(0, total - mastered_count)
    return {
        "total_cards": total,
        "due_count": due_count,
        "learning_count": learning_count,
        "mastered_count": mastered_count,
    }


def list_vocab_cards(
    session: Session,
    *,
    user_id: int,
    search: str | None = None,
    status_filter: str = "all",
    limit: int = 100,
    now: float | None = None,
) -> dict[str, Any]:
    """List the user's vocabulary cards with optional search and SRS status filter."""
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now

    rows = session.execute(
        text(
            f"""
            SELECT {_SELECT_COLS}
            FROM vocab_cards
            WHERE user_id = :user_id
            ORDER BY created_at DESC, id DESC
            """
        ),
        {"user_id": user_id},
    ).fetchall()

    needle = search.strip().lower() if search and search.strip() else None
    items: list[dict[str, Any]] = []

    for row in rows:
        card = _row_to_dict(row, current_time)
        if needle is not None:
            haystack = f"{card['word']} {card['meaning']} {card.get('example') or ''}".lower()
            if needle not in haystack:
                continue

        if status_filter == "due" and not card["is_due"]:
            continue
        if status_filter == "mastered" and not card["is_mastered"]:
            continue
        if status_filter == "learning" and card["is_mastered"]:
            continue

        items.append(card)

    return {
        "total": len(items),
        "items": items[:limit],
    }


def create_vocab_card(
    session: Session,
    *,
    user_id: int,
    word: str,
    meaning: str,
    phonetic: str | None = None,
    part_of_speech: str | None = None,
    example: str | None = None,
    note: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Create a new vocabulary card scheduled for immediate first review."""
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now
    cleaned_word = word.strip()
    cleaned_meaning = meaning.strip()

    existing = session.execute(
        text(
            """
            SELECT id FROM vocab_cards
            WHERE user_id = :user_id AND lower(word) = lower(:word)
            """
        ),
        {"user_id": user_id, "word": cleaned_word},
    ).fetchone()

    if existing is not None:
        raise VocabDuplicateError(f"Từ '{cleaned_word}' đã có trong sổ từ vựng của bạn.")

    result = session.execute(
        text(
            """
            INSERT INTO vocab_cards (
                user_id, word, phonetic, part_of_speech, meaning, example, note,
                repetition, interval_days, ease_factor, next_review_at, last_reviewed_at, created_at
            )
            VALUES (
                :user_id, :word, :phonetic, :part_of_speech, :meaning, :example, :note,
                0, 0, 2.5, :next_review_at, NULL, :created_at
            )
            """
        ),
        {
            "user_id": user_id,
            "word": cleaned_word,
            "phonetic": phonetic.strip() if phonetic and phonetic.strip() else None,
            "part_of_speech": part_of_speech.strip() if part_of_speech and part_of_speech.strip() else None,
            "meaning": cleaned_meaning,
            "example": example.strip() if example and example.strip() else None,
            "note": note.strip() if note and note.strip() else None,
            "next_review_at": current_time,
            "created_at": current_time,
        },
    )
    session.commit()

    new_id = result.lastrowid
    row = session.execute(
        text(f"SELECT {_SELECT_COLS} FROM vocab_cards WHERE id = :id"),
        {"id": new_id},
    ).fetchone()
    return _row_to_dict(row, current_time)


def update_vocab_card(
    session: Session,
    *,
    user_id: int,
    card_id: int,
    meaning: str | None = None,
    phonetic: str | None = None,
    part_of_speech: str | None = None,
    example: str | None = None,
    note: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Update editable fields on an owned vocabulary card."""
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now

    row = session.execute(
        text(
            f"SELECT {_SELECT_COLS} FROM vocab_cards WHERE id = :id AND user_id = :user_id"
        ),
        {"id": card_id, "user_id": user_id},
    ).fetchone()

    if row is None:
        raise VocabNotFoundError("Không tìm thấy thẻ từ vựng.")

    new_meaning = meaning.strip() if meaning is not None else str(row[5])
    new_phonetic = (phonetic.strip() or None) if phonetic is not None else row[3]
    new_pos = (part_of_speech.strip() or None) if part_of_speech is not None else row[4]
    new_example = (example.strip() or None) if example is not None else row[6]
    new_note = (note.strip() or None) if note is not None else row[7]

    session.execute(
        text(
            """
            UPDATE vocab_cards
            SET meaning = :meaning,
                phonetic = :phonetic,
                part_of_speech = :part_of_speech,
                example = :example,
                note = :note
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {
            "meaning": new_meaning,
            "phonetic": new_phonetic,
            "part_of_speech": new_pos,
            "example": new_example,
            "note": new_note,
            "id": card_id,
            "user_id": user_id,
        },
    )
    session.commit()

    updated = session.execute(
        text(f"SELECT {_SELECT_COLS} FROM vocab_cards WHERE id = :id"),
        {"id": card_id},
    ).fetchone()
    return _row_to_dict(updated, current_time)


def delete_vocab_card(
    session: Session,
    *,
    user_id: int,
    card_id: int,
) -> None:
    """Delete an owned vocabulary card."""
    _ensure_vocab_table(session)
    result = session.execute(
        text("DELETE FROM vocab_cards WHERE id = :id AND user_id = :user_id"),
        {"id": card_id, "user_id": user_id},
    )
    session.commit()
    if result.rowcount == 0:
        raise VocabNotFoundError("Không tìm thấy thẻ từ vựng.")


def get_review_queue(
    session: Session,
    *,
    user_id: int,
    limit: int = 20,
    now: float | None = None,
) -> dict[str, Any]:
    """Return vocabulary cards currently due for SRS review."""
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now

    rows = session.execute(
        text(
            f"""
            SELECT {_SELECT_COLS}
            FROM vocab_cards
            WHERE user_id = :user_id AND next_review_at <= :now
            ORDER BY next_review_at ASC, id ASC
            LIMIT :limit
            """
        ),
        {"user_id": user_id, "now": current_time, "limit": limit},
    ).fetchall()

    items = [_row_to_dict(row, current_time) for row in rows]
    return {
        "total_due": len(items),
        "items": items,
    }


def review_vocab_card(
    session: Session,
    *,
    user_id: int,
    card_id: int,
    rating: str,
    now: float | None = None,
) -> dict[str, Any]:
    """Apply SM-2 spaced repetition scheduling based on user rating.

    Ratings:
    - again: reset repetition to 0, interval = 0 (review again immediately)
    - hard:  quality = 3
    - good:  quality = 4
    - easy:  quality = 5
    """
    _ensure_vocab_table(session)
    current_time = time.time() if now is None else now

    row = session.execute(
        text(
            f"SELECT {_SELECT_COLS} FROM vocab_cards WHERE id = :id AND user_id = :user_id"
        ),
        {"id": card_id, "user_id": user_id},
    ).fetchone()

    if row is None:
        raise VocabNotFoundError("Không tìm thấy thẻ từ vựng.")

    repetition = int(row[8])
    interval_days = int(row[9])
    ease_factor = float(row[10])

    if rating == "again":
        new_repetition = 0
        new_interval = 0
        new_ease = max(1.3, ease_factor - 0.2)
        next_review_at = current_time
    else:
        quality_map = {"hard": 3, "good": 4, "easy": 5}
        q = quality_map[rating]

        new_ease = ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
        new_ease = max(1.3, new_ease)

        new_repetition = repetition + 1
        if new_repetition == 1:
            new_interval = 1 if rating != "easy" else 4
        elif new_repetition == 2:
            new_interval = 6 if rating != "hard" else 3
        else:
            factor = new_ease * (0.8 if rating == "hard" else (1.3 if rating == "easy" else 1.0))
            new_interval = max(1, round(interval_days * factor))

        next_review_at = current_time + new_interval * SECONDS_PER_DAY

    session.execute(
        text(
            """
            UPDATE vocab_cards
            SET repetition = :repetition,
                interval_days = :interval_days,
                ease_factor = :ease_factor,
                next_review_at = :next_review_at,
                last_reviewed_at = :last_reviewed_at
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {
            "repetition": new_repetition,
            "interval_days": new_interval,
            "ease_factor": round(new_ease, 4),
            "next_review_at": next_review_at,
            "last_reviewed_at": current_time,
            "id": card_id,
            "user_id": user_id,
        },
    )
    session.commit()

    updated = session.execute(
        text(f"SELECT {_SELECT_COLS} FROM vocab_cards WHERE id = :id"),
        {"id": card_id},
    ).fetchone()
    return _row_to_dict(updated, current_time)


def export_vocab_anki_csv(
    session: Session,
    *,
    user_id: int,
    status_filter: str = "all",
    now: float | None = None,
) -> bytes:
    """Export the authenticated user's vocabulary notebook as an Anki-ready UTF-8 CSV."""
    data = list_vocab_cards(
        session,
        user_id=user_id,
        status_filter=status_filter,
        limit=5000,
        now=now,
    )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Front", "Back", "Tags"])

    for card in data["items"]:
        front_parts = [card["word"]]
        meta = [
            p
            for p in (card.get("part_of_speech"), card.get("phonetic"))
            if p
        ]
        if meta:
            front_parts.append(f"({' · '.join(meta)})")
        front = " ".join(front_parts)

        back_lines = [card["meaning"]]
        if card.get("example"):
            back_lines.append(f"Ví dụ: {card['example']}")
        if card.get("note"):
            back_lines.append(f"Ghi chú: {card['note']}")
        back = "\n".join(back_lines)

        tags = ["toeic_srs"]
        if card.get("part_of_speech"):
            tags.append(str(card["part_of_speech"]).strip().lower().replace(" ", "_"))
        if card.get("is_mastered"):
            tags.append("mastered")
        elif card.get("is_due"):
            tags.append("due")
        else:
            tags.append("learning")

        writer.writerow([front, back, " ".join(tags)])

    # UTF-8 with BOM so both Anki and Microsoft Excel display Vietnamese cleanly
    return buffer.getvalue().encode("utf-8-sig")


class VocabAutofillError(Exception):
    """Raised when Gemini AI autofill for a vocabulary word is unavailable or fails."""


def predict_sm2_intervals(
    *,
    repetition: int,
    interval_days: int,
    ease_factor: float,
) -> dict[str, int]:
    """Predict next review interval (in days) for each rating without mutating DB."""
    predictions: dict[str, int] = {"again": 0}
    for rating, q in (("hard", 3), ("good", 4), ("easy", 5)):
        new_ease = max(1.3, ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)))
        new_rep = repetition + 1
        if new_rep == 1:
            new_interval = 1 if rating != "easy" else 4
        elif new_rep == 2:
            new_interval = 6 if rating != "hard" else 3
        else:
            factor = new_ease * (0.8 if rating == "hard" else (1.3 if rating == "easy" else 1.0))
            new_interval = max(1, round(interval_days * factor))
        predictions[rating] = new_interval
    return predictions


_AUTOFILL_SYSTEM_INSTRUCTION = """
Bạn là chuyên gia từ vựng TOEIC Business English cho người Việt.
Hãy trả về DUY NHẤT một JSON object hợp lệ (không markdown) với các trường:
{
  "word": "từ/cụm từ tiếng Anh đã chuẩn hóa",
  "part_of_speech": "noun" | "verb" | "adjective" | "adverb" | "preposition" | "conjunction" | "phrase",
  "phonetic": "phiên âm IPA chuẩn (ví dụ /ˌriː.ɪmˈbɜːrs.mənt/)",
  "meaning": "nghĩa tiếng Việt ngắn gọn, sát ngữ cảnh TOEIC công sở",
  "example": "1 câu ví dụ tiếng Anh bối cảnh công sở TOEIC có chứa từ đó",
  "note": "mẹo nhớ hoặc collocation hay gặp trong đề TOEIC (1 câu ngắn tiếng Việt)"
}
"""


def autofill_vocab_with_ai(
    *,
    word: str,
    context: str | None = None,
) -> dict[str, Any]:
    """Use Gemini API to auto-populate POS, IPA phonetic, Vietnamese meaning, and TOEIC example."""
    cleaned_word = word.strip()
    if not cleaned_word:
        raise VocabAutofillError("Vui lòng nhập từ tiếng Anh cần tra cứu.")

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise VocabAutofillError("Chưa cấu hình GEMINI_API_KEY để tự động điền từ vựng.")

    from google import genai
    from backend.app.services.gemini_tutor import DEFAULT_GEMINI_MODEL

    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    ctx_block = (
        f"\nNgữ cảnh trong bài đọc TOEIC: {context.strip()[:500]}"
        if context and context.strip()
        else ""
    )
    prompt = f"Từ/cụm từ cần điền thẻ flashcard TOEIC: '{cleaned_word}'.{ctx_block}"

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config={
                "system_instruction": _AUTOFILL_SYSTEM_INSTRUCTION,
                "temperature": 0.2,
                "response_mime_type": "application/json",
            },
        )
        raw = (response.text or "").strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("Invalid JSON response")
        parsed = json.loads(raw[start : end + 1])
        if not isinstance(parsed, dict) or not str(parsed.get("meaning") or "").strip():
            raise ValueError("Missing meaning in AI response")
    except Exception as exc:
        raise VocabAutofillError(
            "Không thể tự động tra cứu từ này bằng Gemini lúc này. Bạn có thể tự nhập thủ công."
        ) from exc

    allowed_pos = {"noun", "verb", "adjective", "adverb", "preposition", "conjunction", "phrase"}
    raw_pos = str(parsed.get("part_of_speech") or "").strip().lower()
    pos = raw_pos if raw_pos in allowed_pos else "phrase"

    return {
        "word": str(parsed.get("word") or cleaned_word).strip()[:120],
        "part_of_speech": pos,
        "phonetic": str(parsed.get("phonetic") or "").strip()[:100] or None,
        "meaning": str(parsed.get("meaning") or "").strip()[:500],
        "example": str(parsed.get("example") or "").strip()[:1000] or None,
        "note": str(parsed.get("note") or "").strip()[:1000] or None,
    }
