"""Enrich, balance, and backfill the TOEIC Reading (Part 5-7) question bank.

Run from the project root (D:\toeic-ai-agent):
    python scripts/enrich_question_bank.py --stats
    python scripts/enrich_question_bank.py --balance
    python scripts/enrich_question_bank.py --generate --target-part5 200 --target-part6 160 --target-part7 200
    python scripts/enrich_question_bank.py --backfill --batch-size 10
    python scripts/enrich_question_bank.py --all --export

All database updates commit per batch so the script is safe to stop and resume.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
from google import genai
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    QuestionSkill,
    ReadingPassage,
    Skill,
)
from backend.app.db.session import DEFAULT_DB_PATH, SessionLocal
from backend.app.services.gemini_tutor import DEFAULT_GEMINI_MODEL
from backend.app.services.question_generator_service import (
    OPTION_KEYS,
    _extract_json_array,
    _question_hash,
    generate_missing_part5_questions,
    generate_missing_passage_questions,
)

load_dotenv(PROJECT_ROOT / ".env", override=False)

PART5_SKILL_CODES: tuple[str, ...] = (
    "GRAMMAR_PARALLELISM",
    "GRAMMAR_PASSIVE_VOICE",
    "GRAMMAR_SUBJUNCTIVE",
    "GRAMMAR_GERUNDS",
    "GRAMMAR_COMPARISON",
    "GRAMMAR_PRONOUNS",
    "GRAMMAR_INVERSION",
    "GRAMMAR_INFINITIVES",
    "GRAMMAR_SUBJECT_VERB_AGREEMENT",
    "GRAMMAR_QUANTIFIERS_DETERMINERS",
    "GRAMMAR_PARTICIPLE_CLAUSES",
    "GRAMMAR_RELATIVE_CLAUSES",
    "GRAMMAR_CLAUSES_CONJUNCTIONS",
    "GRAMMAR_WORD_FORM",
    "GRAMMAR_TENSES",
    "VOCAB_BUSINESS",
    "GRAMMAR_PREPOSITIONS",
)

PART6_SKILL_CODES: tuple[str, ...] = (
    "READING_SENTENCE_INSERTION",
    "READING_TEXT_COMPLETION",
)

PART7_SKILL_CODES: tuple[str, ...] = (
    "READING_VOCAB_IN_CONTEXT",
    "READING_CROSS_TEXT",
    "READING_INFERENCE",
    "READING_MAIN_IDEA",
    "READING_DETAIL",
)

BACKFILL_SYSTEM_INSTRUCTION = """
Bạn là chuyên gia biên soạn và chấm đề TOEIC Reading (Part 5, 6, 7) chuẩn ETS.
Nhiệm vụ: Với mỗi câu hỏi được cung cấp (đã có sẵn đáp án đúng), hãy đánh giá độ khó và viết lời giải tiếng Việt ngắn gọn, rõ ràng, dễ hiểu cho học viên Việt Nam.

Quy tắc bắt buộc:
1. Trả về DUY NHẤT một mảng JSON hợp lệ (JSON array), không markdown, không văn bản ngoài JSON.
2. Mỗi phần tử có cấu trúc chính xác:
   {
     "id": 123,
     "difficulty": 1 | 2 | 3 | 4 | 5,
     "explanation": "Lời giải tiếng Việt ngắn gọn (2-4 câu): nêu rõ quy tắc ngữ pháp/từ vựng hoặc dẫn chứng trong đoạn văn giải thích vì sao đáp án đúng chính xác và loại trừ nhanh phương án nhiễu."
   }
3. Thang độ khó: 1 (rất dễ / A2), 2 (dễ / B1 thấp), 3 (trung bình / B1-B2), 4 (khá khó / B2+), 5 (rất khó / bẫy C1).
4. Không dùng chữ Hán/Trung Quốc; viết hoàn toàn bằng tiếng Việt kết hợp thuật ngữ/từ trích dẫn tiếng Anh trong đề.
"""


def _public_approved_questions(db: Session, part: int | None = None) -> list[Question]:
    stmt = (
        select(Question)
        .where(
            Question.visibility == "public",
            Question.review_status == "approved",
            Question.usage_permission_status == "granted",
        )
        .options(
            selectinload(Question.options),
            selectinload(Question.passage),
            selectinload(Question.skill_links).joinedload(QuestionSkill.skill),
        )
        .order_by(Question.part.asc(), Question.id.asc())
    )
    if part is not None:
        stmt = stmt.where(Question.part == part)
    return list(db.scalars(stmt).all())


def print_inventory_stats(db: Session) -> dict[str, Any]:
    """Print an inventory report matching Table 4.2 + A/B/C/D answer distribution."""
    questions = _public_approved_questions(db)
    passages = list(
        db.scalars(
            select(ReadingPassage).where(
                ReadingPassage.visibility == "public",
                ReadingPassage.usage_permission_status == "granted",
            )
        ).all()
    )

    print("\n" + "=" * 72)
    print("KIỂM KÊ NGÂN HÀNG CÂU HỎI PUBLIC & APPROVED (ĐỐI CHIẾU BẢNG 4.2)")
    print("=" * 72)
    print(f"{'Phần':<10} | {'Câu hỏi':>8} | {'Bài đọc':>8} | {'Có lời giải':>12} | {'Có độ khó':>10}")
    print("-" * 72)

    tot_q = tot_p = tot_exp = tot_diff = 0
    summary: dict[str, Any] = {"parts": {}, "answer_dist": {}}

    for part in (5, 6, 7):
        p_qs = [q for q in questions if q.part == part]
        p_ps = [p for p in passages if p.part == part]
        with_exp = sum(1 for q in p_qs if (q.explanation or "").strip())
        with_diff = sum(1 for q in p_qs if q.difficulty is not None)

        tot_q += len(p_qs)
        tot_p += len(p_ps)
        tot_exp += with_exp
        tot_diff += with_diff

        summary["parts"][part] = {
            "questions": len(p_qs),
            "passages": len(p_ps),
            "with_explanation": with_exp,
            "with_difficulty": with_diff,
        }
        print(
            f"Part {part:<5} | {len(p_qs):>8} | {len(p_ps):>8} | "
            f"{with_exp:>12} | {with_diff:>10}"
        )

    print("-" * 72)
    exp_pct = (tot_exp / tot_q * 100.0) if tot_q else 0.0
    diff_pct = (tot_diff / tot_q * 100.0) if tot_q else 0.0
    print(f"{'Tổng':<10} | {tot_q:>8} | {tot_p:>8} | {tot_exp:>12} | {tot_diff:>10}")
    print(f"Tỷ lệ phủ lời giải: {exp_pct:.2f}% | Tỷ lệ phủ độ khó: {diff_pct:.2f}%")

    print("\nPhân bố khóa đáp án A / B / C / D:")
    for part in (5, 6, 7):
        p_qs = [q for q in questions if q.part == part]
        cnt = Counter(q.correct_option_key for q in p_qs)
        summary["answer_dist"][part] = {k: cnt.get(k, 0) for k in OPTION_KEYS}
        n = len(p_qs) or 1
        dist_str = " | ".join(
            f"{k}: {cnt.get(k, 0):3d} ({cnt.get(k, 0) / n * 100:5.1f}%)"
            for k in OPTION_KEYS
        )
        print(f"  Part {part}: {dist_str}")

    print("=" * 72 + "\n")
    return summary


def balance_answer_keys(db: Session, *, seed: int = 42) -> int:
    """Rebalance A/B/C/D answer keys on questions that do not yet have explanations.

    Skipping questions with existing explanations avoids breaking any letter
    references (e.g., '(A)', 'đáp án B') inside written explanations.
    Updates QuestionOption.content in-place (preserving UNIQUE(question_id, option_key))
    and recalculates Question.content_hash.
    """
    rng = random.Random(seed)
    all_questions = _public_approved_questions(db)
    existing_hashes = {q.content_hash for q in all_questions}
    updated = 0

    for part in (5, 6, 7):
        part_qs = [q for q in all_questions if q.part == part]
        if not part_qs:
            continue

        # Count keys on locked questions (already having explanations)
        counts = Counter(
            q.correct_option_key
            for q in part_qs
            if (q.explanation or "").strip()
        )

        # Eligible questions: 4 valid options & no explanation text yet
        eligible = [
            q
            for q in part_qs
            if not (q.explanation or "").strip() and len(q.options) == 4
        ]
        rng.shuffle(eligible)

        for q in eligible:
            min_count = min(counts.get(k, 0) for k in OPTION_KEYS)
            least_keys = [k for k in OPTION_KEYS if counts.get(k, 0) == min_count]
            target_key = rng.choice(least_keys)

            opt_by_key = {opt.option_key: opt for opt in q.options}
            if set(opt_by_key.keys()) != set(OPTION_KEYS):
                continue

            cur_correct_key = q.correct_option_key
            if cur_correct_key == target_key:
                counts[target_key] += 1
                continue

            old_correct_text = opt_by_key[cur_correct_key].content
            old_target_text = opt_by_key[target_key].content

            new_options_map = {k: opt_by_key[k].content for k in OPTION_KEYS}
            new_options_map[target_key] = old_correct_text
            new_options_map[cur_correct_key] = old_target_text

            new_hash = _question_hash(q.part, q.content, new_options_map)
            if new_hash in existing_hashes and new_hash != q.content_hash:
                counts[cur_correct_key] += 1
                continue

            existing_hashes.discard(q.content_hash)
            existing_hashes.add(new_hash)

            opt_by_key[target_key].content = old_correct_text
            opt_by_key[cur_correct_key].content = old_target_text
            q.correct_option_key = target_key
            q.content_hash = new_hash

            counts[target_key] += 1
            updated += 1

    db.commit()
    print(f"[BALANCE] Đã cân bằng khóa đáp án A/B/C/D cho {updated} câu hỏi.")
    return updated


def _count_questions_by_skill(db: Session, part: int) -> dict[str, int]:
    rows = db.execute(
        select(Skill.code, func.count(Question.id))
        .join(QuestionSkill, QuestionSkill.skill_id == Skill.id)
        .join(Question, Question.id == QuestionSkill.question_id)
        .where(
            Question.part == part,
            Question.visibility == "public",
            Question.review_status == "approved",
            Question.usage_permission_status == "granted",
        )
        .group_by(Skill.code)
    ).all()
    return {str(code): int(cnt) for code, cnt in rows}


def generate_additional_questions(
    db: Session,
    *,
    target_part5: int,
    target_part6: int,
    target_part7: int,
    sleep_seconds: float = 2.0,
) -> dict[int, int]:
    """Generate missing Part 5, 6, 7 questions via Gemini, prioritizing scarce skills."""
    if not os.getenv("GEMINI_API_KEY", "").strip():
        raise RuntimeError(
            "Thiếu GEMINI_API_KEY trong file .env. Hãy cấu hình trước khi chạy --generate."
        )

    existing_skills = set(db.scalars(select(Skill.code)).all())
    added = {5: 0, 6: 0, 7: 0}

    # --- Part 5 ---
    cur_p5 = len(_public_approved_questions(db, part=5))
    need_p5 = max(0, target_part5 - cur_p5)
    print(f"[GENERATE] Part 5 hiện có {cur_p5}/{target_part5} (cần sinh thêm {need_p5} câu).")
    p5_pool = [c for c in PART5_SKILL_CODES if c in existing_skills] or [None]
    attempts = 0
    while need_p5 > 0 and attempts < 25:
        attempts += 1
        skill_counts = _count_questions_by_skill(db, part=5)
        skill_code = min(p5_pool, key=lambda c: skill_counts.get(c or "", 0))
        batch = min(8, need_p5)
        print(f"  -> Part 5 lô #{attempts}: sinh {batch} câu cho kỹ năng {skill_code}...")
        created = generate_missing_part5_questions(
            db,
            needed_count=batch,
            skill_code=skill_code,
        )
        db.commit()
        if created:
            added[5] += len(created)
            need_p5 = max(0, need_p5 - len(created))
            print(f"     Đã lưu +{len(created)} câu Part 5 (còn thiếu {need_p5}).")
        else:
            print("     Lô này không trả về câu mới hợp lệ, thử lại...")
        if need_p5 > 0:
            time.sleep(sleep_seconds)

    # --- Part 6 & Part 7 ---
    for part, target_cnt, skill_list in (
        (6, target_part6, PART6_SKILL_CODES),
        (7, target_part7, PART7_SKILL_CODES),
    ):
        cur_cnt = len(_public_approved_questions(db, part=part))
        need_cnt = max(0, target_cnt - cur_cnt)
        print(f"[GENERATE] Part {part} hiện có {cur_cnt}/{target_cnt} (cần sinh thêm {need_cnt} câu).")
        pool = [c for c in skill_list if c in existing_skills] or [None]
        attempts = 0
        while need_cnt > 0 and attempts < 30:
            attempts += 1
            skill_counts = _count_questions_by_skill(db, part=part)
            skill_code = min(pool, key=lambda c: skill_counts.get(c or "", 0))
            batch = min(12, need_cnt)  # ~3 passages per Gemini call
            print(f"  -> Part {part} lô #{attempts}: sinh ~{batch} câu cho kỹ năng {skill_code}...")
            created = generate_missing_passage_questions(
                db,
                part=part,
                needed_count=batch,
                skill_code=skill_code,
            )
            db.commit()
            if created:
                added[part] += len(created)
                need_cnt = max(0, need_cnt - len(created))
                print(f"     Đã lưu +{len(created)} câu Part {part} (còn thiếu {need_cnt}).")
            else:
                print(f"     Lô Part {part} này không trả về đoạn văn hợp lệ, thử lại...")
            if need_cnt > 0:
                time.sleep(sleep_seconds)

    print(f"[GENERATE] Hoàn tất: +Part 5: {added[5]}, +Part 6: {added[6]}, +Part 7: {added[7]}.")
    return added


def _call_gemini_backfill_batch(batch_payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if not api_key:
        raise RuntimeError(
            "Thiếu GEMINI_API_KEY trong file .env. Hãy cấu hình trước khi chạy --backfill."
        )

    prompt = (
        "Hãy gán độ khó (1-5) và viết lời giải tiếng Việt cho từng câu hỏi TOEIC sau:\n"
        + json.dumps(batch_payload, ensure_ascii=False)
    )

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config={
            "system_instruction": BACKFILL_SYSTEM_INSTRUCTION,
            "temperature": 0.2,
            "response_mime_type": "application/json",
        },
    )
    raw = (response.text or "").strip()
    if not raw:
        return []
    return _extract_json_array(raw)


def backfill_explanations_and_difficulty(
    db: Session,
    *,
    batch_size: int = 10,
    sleep_seconds: float = 1.5,
    max_batches: int | None = None,
) -> int:
    """Fill missing Vietnamese explanation and difficulty (1-5) for all approved questions."""
    questions = _public_approved_questions(db)
    pending = [
        q
        for q in questions
        if not (q.explanation or "").strip() or q.difficulty is None
    ]
    print(f"[BACKFILL] Có {len(pending)} câu đang thiếu lời giải hoặc độ khó.")
    if not pending:
        return 0

    total_updated = 0
    batch_idx = 0
    for start in range(0, len(pending), batch_size):
        if max_batches is not None and batch_idx >= max_batches:
            break
        batch_idx += 1
        chunk = pending[start : start + batch_size]
        by_id = {q.id: q for q in chunk}

        payload = []
        for q in chunk:
            opts = {o.option_key: o.content for o in sorted(q.options, key=lambda x: x.option_key)}
            entry: dict[str, Any] = {
                "id": q.id,
                "part": q.part,
                "content": q.content,
                "options": opts,
                "correct_option_key": q.correct_option_key,
            }
            if q.passage is not None and q.passage.content:
                entry["passage_excerpt"] = q.passage.content[:900]
            payload.append(entry)

        print(
            f"  -> Backfill lô #{batch_idx} "
            f"({start + 1}..{start + len(chunk)} / {len(pending)} câu)..."
        )
        try:
            results = _call_gemini_backfill_batch(payload)
        except Exception as exc:
            print(f"     Lỗi gọi Gemini ở lô #{batch_idx}: {exc}. Bỏ qua lô này để tiếp tục.")
            time.sleep(sleep_seconds * 2)
            continue

        batch_updated = 0
        for item in results:
            if not isinstance(item, dict):
                continue
            qid = item.get("id")
            if not isinstance(qid, int) or qid not in by_id:
                continue
            q_obj = by_id[qid]

            changed = False
            diff = item.get("difficulty")
            if (
                q_obj.difficulty is None
                and isinstance(diff, int)
                and not isinstance(diff, bool)
                and 1 <= diff <= 5
            ):
                q_obj.difficulty = diff
                changed = True

            expl = item.get("explanation")
            if (
                not (q_obj.explanation or "").strip()
                and isinstance(expl, str)
                and len(expl.strip()) >= 15
                and not re.search(r"[\u4e00-\u9fff]", expl)
            ):
                q_obj.explanation = expl.strip()
                changed = True

            if changed:
                batch_updated += 1

        db.commit()
        total_updated += batch_updated
        print(f"     Đã cập nhật {batch_updated}/{len(chunk)} câu trong lô #{batch_idx}.")
        if start + batch_size < len(pending):
            time.sleep(sleep_seconds)

    print(f"[BACKFILL] Hoàn tất: đã bổ sung lời giải/độ khó cho {total_updated} câu.")
    return total_updated


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cân bằng đáp án, sinh bù Part 5-7 và điền lời giải/độ khó cho ngân hàng đề TOEIC."
    )
    parser.add_argument("--stats", action="store_true", help="Chỉ in thống kê kiểm kê Bảng 4.2.")
    parser.add_argument("--balance", action="store_true", help="Cân bằng khóa đáp án A/B/C/D cho câu chưa có lời giải.")
    parser.add_argument("--generate", action="store_true", help="Sinh bù thêm câu hỏi Part 5, 6, 7 bằng Gemini.")
    parser.add_argument("--backfill", action="store_true", help="Điền lời giải tiếng Việt và độ khó (1-5) cho câu còn thiếu.")
    parser.add_argument("--export", action="store_true", help="Xuất lại scripts/seed_data/toeic_question_bank.json sau khi xong.")
    parser.add_argument("--all", action="store_true", help="Chạy trọn bộ: balance -> generate -> backfill -> export -> stats.")
    parser.add_argument("--target-part5", type=int, default=200, help="Mục tiêu tổng số câu Part 5 (mặc định: 200).")
    parser.add_argument("--target-part6", type=int, default=160, help="Mục tiêu tổng số câu Part 6 (mặc định: 160).")
    parser.add_argument("--target-part7", type=int, default=200, help="Mục tiêu tổng số câu Part 7 (mặc định: 200).")
    parser.add_argument("--batch-size", type=int, default=10, help="Số câu mỗi lượt gọi Gemini backfill (mặc định: 10).")
    parser.add_argument("--sleep", type=float, default=1.8, help="Thời gian nghỉ (giây) giữa các lượt gọi Gemini.")
    args = parser.parse_args()

    run_balance = args.all or args.balance
    run_generate = args.all or args.generate
    run_backfill = args.all or args.backfill
    run_export = args.all or args.export

    if not any([args.stats, run_balance, run_generate, run_backfill, run_export]):
        args.stats = True

    with SessionLocal() as db:
        print("Trạng thái TRƯỚC khi xử lý:")
        print_inventory_stats(db)

        # Quan trọng: Cân bằng đáp án TRƯỚC khi sinh lời giải để không làm lệch chữ cái trong lời giải
        if run_balance:
            balance_answer_keys(db)

        if run_generate:
            generate_additional_questions(
                db,
                target_part5=args.target_part5,
                target_part6=args.target_part6,
                target_part7=args.target_part7,
                sleep_seconds=args.sleep,
            )

        if run_backfill:
            backfill_explanations_and_difficulty(
                db,
                batch_size=args.batch_size,
                sleep_seconds=args.sleep,
            )

        if run_balance or run_generate or run_backfill:
            print("Trạng thái SAU khi xử lý:")
            print_inventory_stats(db)

    if run_export:
        from scripts.export_question_bank import export_question_bank

        out = export_question_bank(db_path=DEFAULT_DB_PATH)
        print(
            "[EXPORT] Đã xuất lại scripts/seed_data/toeic_question_bank.json: "
            f"{out.get('questions', 0)} câu hỏi, "
            f"{out.get('reading_passages', 0)} bài đọc."
        )


if __name__ == "__main__":
    main()
