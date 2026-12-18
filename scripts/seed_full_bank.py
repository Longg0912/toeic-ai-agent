"""Idempotent seeder for the full TOEIC Reading (Part 5-7) question bank from JSON.

Usage (from project root):
    alembic upgrade head
    python scripts/seed_full_bank.py

Safe to run multiple times: existing skills, reading passages, and questions are
skipped automatically by unique code / content_hash without creating duplicates.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.db.models import (  # noqa: E402
    Question,
    QuestionOption,
    QuestionSkill,
    ReadingPassage,
    Skill,
)
from backend.app.db.session import SessionLocal  # noqa: E402

DEFAULT_SEED_PATH = PROJECT_ROOT / "scripts" / "seed_data" / "toeic_question_bank.json"


def seed_full_bank(
    session: Session,
    seed_path: Path = DEFAULT_SEED_PATH,
) -> dict[str, int]:
    """Load skills, reading passages, and Part 5-7 questions idempotently into SQLite."""
    if not seed_path.is_file():
        raise FileNotFoundError(f"Seed data file not found: {seed_path}")

    payload: dict[str, Any] = json.loads(seed_path.read_text(encoding="utf-8"))

    # 1. Seed skills (deduplicated by Skill.code)
    existing_skills = {
        s.code: s for s in session.scalars(select(Skill)).all()
    }
    skills_inserted = 0
    for item in payload.get("skills", []):
        code = str(item["code"]).strip()
        if code in existing_skills:
            continue
        skill = Skill(
            code=code,
            name=str(item["name"]).strip(),
            category=str(item["category"]).strip(),
        )
        session.add(skill)
        session.flush()
        existing_skills[code] = skill
        skills_inserted += 1

    # 2. Seed reading passages (deduplicated by ReadingPassage.content_hash)
    existing_passages = {
        p.content_hash: p
        for p in session.scalars(select(ReadingPassage)).all()
    }
    passages_inserted = 0
    passages_skipped = 0
    for item in payload.get("reading_passages", []):
        p_hash = str(item["content_hash"])
        if p_hash in existing_passages:
            passages_skipped += 1
            continue
        passage = ReadingPassage(
            part=int(item["part"]),
            title=item.get("title"),
            passage_type=str(item.get("passage_type") or "single"),
            content=str(item["content"]),
            documents_json=item.get("documents_json"),
            source_type=str(item.get("source_type") or "original"),
            source_name=item.get("source_name"),
            source_reference=item.get("source_reference"),
            source_license=item.get("source_license"),
            usage_permission_status=str(item.get("usage_permission_status") or "granted"),
            visibility="public",
            content_hash=p_hash,
        )
        session.add(passage)
        session.flush()
        existing_passages[p_hash] = passage
        passages_inserted += 1

    # 3. Seed questions + options + skill links (deduplicated by Question.content_hash)
    existing_q_hashes = set(
        session.scalars(select(Question.content_hash)).all()
    )
    questions_inserted = 0
    questions_skipped = 0

    for item in payload.get("questions", []):
        q_hash = str(item["content_hash"])
        if q_hash in existing_q_hashes:
            questions_skipped += 1
            continue

        passage_hash = item.get("passage_content_hash")
        passage_id: int | None = None
        if passage_hash:
            linked_passage = existing_passages.get(str(passage_hash))
            if linked_passage is None:
                continue
            passage_id = linked_passage.id

        options_data = item.get("options", [])
        if {o["option_key"] for o in options_data} != {"A", "B", "C", "D"}:
            continue

        question = Question(
            part=int(item["part"]),
            passage_id=passage_id,
            question_order=item.get("question_order"),
            content=str(item["content"]),
            explanation=item.get("explanation"),
            correct_option_key=str(item["correct_option_key"]),
            difficulty=item.get("difficulty"),
            review_status=str(item.get("review_status") or "approved"),
            source_type=str(item.get("source_type") or "original"),
            source_name=item.get("source_name"),
            source_reference=item.get("source_reference"),
            source_license=item.get("source_license"),
            usage_permission_status=str(item.get("usage_permission_status") or "granted"),
            visibility="public",
            content_hash=q_hash,
            options=[
                QuestionOption(
                    option_key=str(opt["option_key"]),
                    content=str(opt["content"]),
                )
                for opt in options_data
            ],
        )
        session.add(question)
        session.flush()

        for skill_code in item.get("skill_codes", []):
            skill = existing_skills.get(str(skill_code))
            if skill is not None:
                session.add(
                    QuestionSkill(
                        question_id=question.id,
                        skill_id=skill.id,
                    )
                )

        existing_q_hashes.add(q_hash)
        questions_inserted += 1

    try:
        session.commit()
    except Exception:
        session.rollback()
        raise

    return {
        "skills_inserted": skills_inserted,
        "passages_inserted": passages_inserted,
        "passages_skipped": passages_skipped,
        "questions_inserted": questions_inserted,
        "questions_skipped": questions_skipped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed full TOEIC Reading (Part 5-7) question bank from JSON."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_SEED_PATH,
        help="Path to seed JSON file (default: scripts/seed_data/toeic_question_bank.json)",
    )
    parser.add_argument(
        "--if-exists",
        action="store_true",
        help="Exit 0 quietly if the seed JSON file does not exist yet.",
    )
    args = parser.parse_args()

    if not args.input.is_file():
        if args.if_exists:
            print(f"Seed file not found ({args.input}); skipping auto-seed.")
            return 0
        print(f"Error: seed file not found: {args.input}", file=sys.stderr)
        return 1

    (PROJECT_ROOT / "data").mkdir(parents=True, exist_ok=True)
    with SessionLocal() as session:
        stats = seed_full_bank(session, seed_path=args.input)

    print(
        "Seed full TOEIC question bank completed:\n"
        f"  Skills inserted:    {stats['skills_inserted']}\n"
        f"  Passages inserted:  {stats['passages_inserted']} (skipped: {stats['passages_skipped']})\n"
        f"  Questions inserted: {stats['questions_inserted']} (skipped: {stats['questions_skipped']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
