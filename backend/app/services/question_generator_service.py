"""AI-powered TOEIC question generator for backfilling missing skill questions."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from typing import Any

from google import genai
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models.core import (
    Question,
    QuestionOption,
    QuestionSkill,
    ReadingPassage,
    Skill,
)
from backend.app.services.gemini_tutor import DEFAULT_GEMINI_MODEL


logger = logging.getLogger(__name__)
OPTION_KEYS = ("A", "B", "C", "D")
MAX_AI_BATCH_SIZE = 20

GENERATION_SYSTEM_INSTRUCTION = """
Bạn là chuyên gia biên soạn đề thi TOEIC Reading chuẩn ETS.
Nhiệm vụ: Tạo các câu hỏi TOEIC Part 5 (Incomplete Sentences) chất lượng cao,
tự nhiên, mang ngữ cảnh công sở / kinh doanh / giao tiếp chuyên nghiệp.

Quy tắc bắt buộc:
1. Trả về DUY NHẤT một mảng JSON hợp lệ (JSON array), không kèm markdown ```json hay lời giải thích ngoài JSON.
2. Mỗi phần tử trong mảng phải có đúng cấu trúc:
   {
     "content": "Câu tiếng Anh có đúng một chỗ trống dạng _______",
     "options": {
       "A": "Đáp án A",
       "B": "Đáp án B",
       "C": "Đáp án C",
       "D": "Đáp án D"
     },
     "correct_option_key": "A" | "B" | "C" | "D",
     "difficulty": 1 | 2 | 3 | 4 | 5,
     "explanation": "Giải thích ngắn gọn bằng tiếng Việt tại sao đáp án đúng và các đáp án khác sai."
   }
3. Mỗi câu chỉ có DUY NHẤT một đáp án đúng rõ ràng về ngữ pháp và ngữ nghĩa.
4. Các câu hỏi phải đa dạng ngữ cảnh, không lặp lại cấu trúc hay từ vựng y hệt nhau.
"""


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _question_hash(part: int, content: str, options: dict[str, str]) -> str:
    payload = {
        "part": part,
        "content": _normalize_text(content),
        "options": {k: _normalize_text(options[k]) for k in sorted(options)},
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Extract and parse a JSON array from Gemini text output."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []

    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return []

    if not isinstance(parsed, list):
        return []

    return [item for item in parsed if isinstance(item, dict)]


def _validate_generated_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """Validate one AI-generated Part 5 question dict."""
    content = item.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    content = content.strip()

    raw_options = item.get("options")
    if not isinstance(raw_options, dict) or set(raw_options.keys()) != set(OPTION_KEYS):
        return None

    # Require a single clear blank placeholder in Part 5 sentences
    if "___" not in content:
        return None

    options: dict[str, str] = {}
    normalized_options: set[str] = set()
    for key in OPTION_KEYS:
        val = raw_options.get(key)
        if not isinstance(val, str) or not val.strip():
            return None
        cleaned_val = val.strip()
        norm_val = _normalize_text(cleaned_val)
        if norm_val in normalized_options:
            # Reject questions with duplicate answer choices
            return None
        normalized_options.add(norm_val)
        options[key] = cleaned_val

    correct_key = str(item.get("correct_option_key") or "").strip().upper()
    if correct_key not in OPTION_KEYS:
        return None

    difficulty = item.get("difficulty")
    if isinstance(difficulty, bool) or not isinstance(difficulty, int) or not 1 <= difficulty <= 5:
        difficulty = 3

    explanation = item.get("explanation")
    if isinstance(explanation, str) and explanation.strip():
        explanation = explanation.strip()
    else:
        explanation = None

    return {
        "content": content,
        "options": options,
        "correct_option_key": correct_key,
        "difficulty": difficulty,
        "explanation": explanation,
    }


def _call_gemini_for_part5(
    *,
    count: int,
    skill_code: str | None,
    skill_name: str | None,
    existing_samples: list[str],
) -> list[dict[str, Any]]:
    """Call Gemini API to generate a batch of TOEIC Part 5 questions."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    if not api_key:
        return []

    skill_desc = (
        f"kỹ năng '{skill_name}' (mã: {skill_code})"
        if skill_code and skill_name
        else f"kỹ năng '{skill_code}'"
        if skill_code
        else "tổng hợp ngữ pháp và từ vựng TOEIC Part 5"
    )

    sample_block = ""
    if existing_samples:
        joined = "\n".join(f"- {s}" for s in existing_samples[:5])
        sample_block = (
            "\nTránh lặp lại các câu đã có sau đây:\n"
            f"{joined}\n"
        )

    prompt = (
        f"Hãy tạo đúng {count} câu hỏi TOEIC Part 5 mới tập trung vào {skill_desc}."
        f"{sample_block}"
        "Trả về duy nhất JSON array đúng định dạng đã quy định."
    )

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config={
            "system_instruction": GENERATION_SYSTEM_INSTRUCTION,
            "temperature": 0.7,
            "response_mime_type": "application/json",
        },
    )

    raw_text = (response.text or "").strip()
    if not raw_text:
        return []

    raw_items = _extract_json_array(raw_text)
    validated: list[dict[str, Any]] = []
    for raw_item in raw_items:
        clean = _validate_generated_item(raw_item)
        if clean is not None:
            validated.append(clean)
    return validated


VERIFICATION_SYSTEM_INSTRUCTION = """
Bạn là giám khảo kiểm định đề thi TOEIC Reading Part 5.
Nhiệm vụ: Giải độc lập câu hỏi Part 5 sau (không được biết đáp án tác giả chọn)
và đánh giá xem câu hỏi có DUY NHẤT một đáp án đúng rõ ràng hay không.

Trả về DUY NHẤT một JSON object hợp lệ (không markdown):
{
  "selected_option_key": "A" | "B" | "C" | "D",
  "is_unambiguous": true | false
}
"""


def _verify_part5_item_with_gemini(item: dict[str, Any]) -> bool:
    """Independently solve one generated Part 5 question and verify single unambiguous key."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if not api_key:
        return False

    prompt = json.dumps(
        {
            "content": item["content"],
            "options": item["options"],
        },
        ensure_ascii=False,
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config={
                "system_instruction": VERIFICATION_SYSTEM_INSTRUCTION,
                "temperature": 0.0,
            },
        )
        raw = (response.text or "").strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return False
        parsed = json.loads(raw[start : end + 1])
        if not isinstance(parsed, dict):
            return False
        solved_key = str(parsed.get("selected_option_key") or "").strip().upper()
        is_unambiguous = parsed.get("is_unambiguous") is True
        return is_unambiguous and solved_key == item["correct_option_key"]
    except Exception:
        logger.warning("Independent AI verification failed for generated Part 5 item.")
        return False


def generate_missing_part5_questions(
    db: Session,
    *,
    needed_count: int,
    skill_code: str | None = None,
    owner_user_id: int | None = None,
    verify_with_ai: bool = False,
) -> list[Question]:
    """Generate and persist missing TOEIC Part 5 questions using Gemini.

    Returns the newly created Question ORM objects (already flushed).
    Returns an empty list safely if GEMINI_API_KEY is missing or generation fails.
    """
    if needed_count <= 0:
        return []

    batch_count = min(needed_count + 2, MAX_AI_BATCH_SIZE)

    skill: Skill | None = None
    if skill_code is not None:
        skill = db.scalar(select(Skill).where(Skill.code == skill_code))
        if skill is None:
            return []

    existing_hashes = set(
        db.scalars(select(Question.content_hash)).all()
    )
    existing_samples = list(
        db.scalars(
            select(Question.content)
            .where(Question.part == 5)
            .order_by(Question.id.desc())
            .limit(5)
        ).all()
    )

    try:
        generated_items = _call_gemini_for_part5(
            count=batch_count,
            skill_code=skill_code,
            skill_name=skill.name if skill is not None else None,
            existing_samples=existing_samples,
        )
    except Exception:
        logger.exception(
            "AI Part 5 question generation failed for skill=%s",
            skill_code,
        )
        return []

    created_questions: list[Question] = []

    for item in generated_items:
        if len(created_questions) >= needed_count:
            break

        if verify_with_ai and not _verify_part5_item_with_gemini(item):
            continue

        c_hash = _question_hash(5, item["content"], item["options"])
        if c_hash in existing_hashes:
            continue

        existing_hashes.add(c_hash)
        question = Question(
            part=5,
            content=item["content"],
            correct_option_key=item["correct_option_key"],
            difficulty=item["difficulty"],
            explanation=item["explanation"],
            review_status="approved",
            source_type="ai_generated",
            source_name="gemini-auto-generator",
            usage_permission_status="granted",
            # Respect DB CHECK constraint ck_questions_private_owner:
            # private questions must have an owner_user_id; unowned AI questions are
            # immediately available in the public approved question bank.
            visibility="private" if owner_user_id is not None else "public",
            owner_user_id=owner_user_id,
            content_hash=c_hash,
            options=[
                QuestionOption(
                    option_key=key,
                    content=item["options"][key],
                )
                for key in OPTION_KEYS
            ],
        )
        db.add(question)
        db.flush()

        if skill is not None:
            db.add(
                QuestionSkill(
                    question_id=question.id,
                    skill_id=skill.id,
                )
            )
            db.flush()

        created_questions.append(question)

    return created_questions


MAX_AI_PASSAGE_BATCH_SIZE = 5

PART6_GENERATION_SYSTEM_INSTRUCTION = """
Bạn là chuyên gia biên soạn đề thi TOEIC Reading Part 6 (Text Completion) chuẩn ETS.
Nhiệm vụ: Tạo các đoạn văn công sở ngắn (email, thông báo, thư, bài báo nội bộ) có đúng 4 chỗ trống đánh số [1] _______, [2] _______, [3] _______, [4] _______ kèm đúng 4 câu hỏi trắc nghiệm tương ứng.

Quy tắc bắt buộc:
1. Trả về DUY NHẤT một mảng JSON hợp lệ (JSON array), không kèm markdown hay lời giải thích ngoài JSON.
2. Mỗi phần tử trong mảng là một đoạn văn có cấu trúc:
   {
     "title": "Tiêu đề ngắn bằng tiếng Anh (ví dụ: Memo: Office Policy Update)",
     "passage_type": "text_completion",
     "content": "Nội dung đoạn văn tiếng Anh chứa đủ 4 chỗ trống [1] _______, [2] _______, [3] _______, [4] _______",
     "questions": [
       {
         "question_order": 1,
         "content": "Choose the best answer for blank [1].",
         "options": {"A": "...", "B": "...", "C": "...", "D": "..."},
         "correct_option_key": "A" | "B" | "C" | "D",
         "difficulty": 1 | 2 | 3 | 4 | 5,
         "explanation": "Giải thích ngắn gọn bằng tiếng Việt."
       }
     ]
   }
3. Mỗi câu hỏi có 4 phương án A, B, C, D khác nhau hoàn toàn và duy nhất 1 đáp án đúng.
"""

PART7_GENERATION_SYSTEM_INSTRUCTION = """
Bạn là chuyên gia biên soạn đề thi TOEIC Reading Part 7 (Reading Comprehension) chuẩn ETS.
Nhiệm vụ: Tạo các đoạn văn đọc hiểu công sở tự nhiên (email, quảng cáo, thông báo, lịch trình, bài báo) kèm 3-4 câu hỏi đọc hiểu tương ứng.

Quy tắc bắt buộc:
1. Trả về DUY NHẤT một mảng JSON hợp lệ (JSON array), không kèm markdown hay lời giải thích ngoài JSON.
2. Mỗi phần tử trong mảng là một đoạn văn có cấu trúc:
   {
     "title": "Tiêu đề ngắn bằng tiếng Anh (ví dụ: Email: Annual Conference Schedule)",
     "passage_type": "single",
     "content": "Nội dung đoạn văn đọc hiểu tiếng Anh rõ ràng, đầy đủ thông tin để trả lời câu hỏi.",
     "questions": [
       {
         "question_order": 1,
         "content": "Câu hỏi đọc hiểu tiếng Anh rõ ràng (ví dụ: What is the main purpose of the email?)",
         "options": {"A": "...", "B": "...", "C": "...", "D": "..."},
         "correct_option_key": "A" | "B" | "C" | "D",
         "difficulty": 1 | 2 | 3 | 4 | 5,
         "explanation": "Giải thích ngắn gọn bằng tiếng Việt kèm dẫn chứng trong đoạn văn."
       }
     ]
   }
3. Mỗi câu hỏi có 4 phương án A, B, C, D khác nhau hoàn toàn và duy nhất 1 đáp án đúng dựa trực tiếp trên đoạn văn.
"""


def _passage_hash(part: int, title: str | None, content: str) -> str:
    payload = {
        "part": part,
        "title": _normalize_text(title or ""),
        "content": _normalize_text(content),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_passage_question_item(item: dict[str, Any], default_order: int) -> dict[str, Any] | None:
    """Validate one child question inside a Part 6 or Part 7 passage bundle."""
    content = item.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    content = content.strip()

    raw_options = item.get("options")
    if not isinstance(raw_options, dict) or set(raw_options.keys()) != set(OPTION_KEYS):
        return None

    options: dict[str, str] = {}
    normalized_options: set[str] = set()
    for key in OPTION_KEYS:
        val = raw_options.get(key)
        if not isinstance(val, str) or not val.strip():
            return None
        cleaned_val = val.strip()
        norm_val = _normalize_text(cleaned_val)
        if norm_val in normalized_options:
            return None
        normalized_options.add(norm_val)
        options[key] = cleaned_val

    correct_key = str(item.get("correct_option_key") or "").strip().upper()
    if correct_key not in OPTION_KEYS:
        return None

    difficulty = item.get("difficulty")
    if isinstance(difficulty, bool) or not isinstance(difficulty, int) or not 1 <= difficulty <= 5:
        difficulty = 3

    order_val = item.get("question_order")
    if isinstance(order_val, bool) or not isinstance(order_val, int) or order_val < 1:
        order_val = default_order

    explanation = item.get("explanation")
    if isinstance(explanation, str) and explanation.strip():
        explanation = explanation.strip()
    else:
        explanation = None

    return {
        "question_order": order_val,
        "content": content,
        "options": options,
        "correct_option_key": correct_key,
        "difficulty": difficulty,
        "explanation": explanation,
    }


def _validate_generated_passage_bundle(
    item: dict[str, Any],
    *,
    part: int,
) -> dict[str, Any] | None:
    """Validate one AI-generated Part 6 or Part 7 passage + child questions."""
    content = item.get("content")
    if not isinstance(content, str) or len(content.strip()) < 30:
        return None
    content = content.strip()

    raw_title = item.get("title")
    title = (
        raw_title.strip()[:255]
        if isinstance(raw_title, str) and raw_title.strip()
        else f"TOEIC Part {part} Passage"
    )

    passage_type = "text_completion" if part == 6 else "single"

    raw_questions = item.get("questions")
    if not isinstance(raw_questions, list) or len(raw_questions) < 2:
        return None

    valid_questions: list[dict[str, Any]] = []
    for idx, raw_q in enumerate(raw_questions, start=1):
        if not isinstance(raw_q, dict):
            continue
        clean_q = _validate_passage_question_item(raw_q, default_order=idx)
        if clean_q is not None:
            valid_questions.append(clean_q)

    if len(valid_questions) < 2:
        return None

    return {
        "title": title,
        "passage_type": passage_type,
        "content": content,
        "questions": valid_questions,
    }


def _call_gemini_for_passages(
    *,
    part: int,
    passage_count: int,
    questions_per_passage: int,
    skill_code: str | None,
    skill_name: str | None,
) -> list[dict[str, Any]]:
    """Call Gemini API to generate a batch of TOEIC Part 6 or Part 7 passages + questions."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    if not api_key:
        return []

    skill_desc = (
        f"ưu tiên kỹ năng '{skill_name}' (mã: {skill_code})"
        if skill_code and skill_name
        else f"ưu tiên kỹ năng '{skill_code}'"
        if skill_code
        else f"tổng hợp kỹ năng TOEIC Part {part}"
    )

    system_instruction = (
        PART6_GENERATION_SYSTEM_INSTRUCTION
        if part == 6
        else PART7_GENERATION_SYSTEM_INSTRUCTION
    )

    prompt = (
        f"Hãy tạo đúng {passage_count} đoạn văn TOEIC Part {part} mới "
        f"(mỗi đoạn kèm đúng {questions_per_passage} câu hỏi), {skill_desc}. "
        "Trả về duy nhất JSON array đúng định dạng đã quy định."
    )

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config={
            "system_instruction": system_instruction,
            "temperature": 0.7,
            "response_mime_type": "application/json",
        },
    )

    raw_text = (response.text or "").strip()
    if not raw_text:
        return []

    raw_items = _extract_json_array(raw_text)
    validated: list[dict[str, Any]] = []
    for raw_item in raw_items:
        clean = _validate_generated_passage_bundle(raw_item, part=part)
        if clean is not None:
            validated.append(clean)
    return validated


def generate_missing_passage_questions(
    db: Session,
    *,
    part: int,
    needed_count: int,
    skill_code: str | None = None,
    owner_user_id: int | None = None,
) -> list[Question]:
    """Generate and persist missing TOEIC Part 6 or Part 7 passages and child questions.

    Returns the newly created Question ORM objects (already flushed).
    Returns an empty list safely if GEMINI_API_KEY is missing or generation fails.
    """
    if part not in (6, 7) or needed_count <= 0:
        return []

    skill: Skill | None = None
    if skill_code is not None:
        skill = db.scalar(select(Skill).where(Skill.code == skill_code))
        if skill is None:
            return []

    questions_per_passage = 4 if part == 6 else (4 if needed_count >= 4 else 3)
    passage_count = min(
        max(1, math.ceil(needed_count / questions_per_passage)),
        MAX_AI_PASSAGE_BATCH_SIZE,
    )

    existing_passage_hashes = set(
        db.scalars(select(ReadingPassage.content_hash)).all()
    )
    existing_question_hashes = set(
        db.scalars(select(Question.content_hash)).all()
    )

    try:
        bundles = _call_gemini_for_passages(
            part=part,
            passage_count=passage_count,
            questions_per_passage=questions_per_passage,
            skill_code=skill_code,
            skill_name=skill.name if skill is not None else None,
        )
    except Exception:
        logger.exception(
            "AI Part %s passage generation failed for skill=%s",
            part,
            skill_code,
        )
        return []

    created_questions: list[Question] = []

    for bundle in bundles:
        p_hash = _passage_hash(part, bundle["title"], bundle["content"])
        if p_hash in existing_passage_hashes:
            continue

        # Filter out any duplicate child questions before persisting the passage
        unique_q_entries: list[tuple[dict[str, Any], str]] = []
        for q_item in bundle["questions"]:
            c_hash = _question_hash(part, q_item["content"], q_item["options"])
            if c_hash in existing_question_hashes:
                continue
            existing_question_hashes.add(c_hash)
            unique_q_entries.append((q_item, c_hash))

        if len(unique_q_entries) < 2:
            continue

        existing_passage_hashes.add(p_hash)
        passage = ReadingPassage(
            part=part,
            title=bundle["title"],
            passage_type=bundle["passage_type"],
            content=bundle["content"],
            source_type="ai_generated",
            source_name="gemini-auto-generator",
            usage_permission_status="granted",
            visibility="private" if owner_user_id is not None else "public",
            owner_user_id=owner_user_id,
            content_hash=p_hash,
        )
        db.add(passage)
        db.flush()

        for order_idx, (q_item, c_hash) in enumerate(unique_q_entries, start=1):
            question = Question(
                part=part,
                passage_id=passage.id,
                question_order=order_idx,
                content=q_item["content"],
                correct_option_key=q_item["correct_option_key"],
                difficulty=q_item["difficulty"],
                explanation=q_item["explanation"],
                review_status="approved",
                source_type="ai_generated",
                source_name="gemini-auto-generator",
                usage_permission_status="granted",
                visibility="private" if owner_user_id is not None else "public",
                owner_user_id=owner_user_id,
                content_hash=c_hash,
                options=[
                    QuestionOption(
                        option_key=key,
                        content=q_item["options"][key],
                    )
                    for key in OPTION_KEYS
                ],
            )
            db.add(question)
            db.flush()

            if skill is not None:
                db.add(
                    QuestionSkill(
                        question_id=question.id,
                        skill_id=skill.id,
                    )
                )
                db.flush()

            created_questions.append(question)

    return created_questions
