"""Safely import TOEIC Reading Part 6-7 passages and questions into SQLite."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.db.models.core import (
    Question,
    QuestionOption,
    QuestionSkill,
    ReadingPassage,
    Skill,
)
from backend.app.db.session import SessionLocal, engine


PROJECT_ROOT = Path(__file__).resolve().parents[2]
OPTION_KEYS = ("A", "B", "C", "D")

DEFAULT_INPUT = (
    PROJECT_ROOT
    / "data"
    / "raw"
    / "toeic-question-ocean"
    / "toeic-question-ocean-main"
    / "toeic-question-ocean-main"
    / "modules"
    / "reading-exercise-guides.js"
)

DEFAULT_REPORT = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / "toeic-reading-part6-7-import-report.json"
)


def normalize_text(value: str) -> str:
    """Normalize whitespace and case for deterministic hashing."""
    return re.sub(r"\s+", " ", value).strip().casefold()


def sha256_json(payload: Any) -> str:
    """Return a stable SHA-256 hex digest for a JSON-serializable payload."""
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_reading_guides_js(source_text: str) -> dict[str, Any]:
    """Extract the JSON object assigned to window.TOEIC_READING_EXERCISE_GUIDES."""
    match = re.search(
        r"window\.TOEIC_READING_EXERCISE_GUIDES\s*=\s*",
        source_text,
    )
    if not match:
        raise ValueError(
            "Could not find window.TOEIC_READING_EXERCISE_GUIDES assignment."
        )

    decoder = json.JSONDecoder()
    data, _ = decoder.raw_decode(source_text, match.end())

    if not isinstance(data, dict):
        raise ValueError("TOEIC_READING_EXERCISE_GUIDES must be a JSON object.")

    return data


def infer_passage_type(part: int, document: dict[str, Any]) -> str:
    """Determine passage_type for Part 6 or Part 7."""
    if part == 6:
        return "text_completion"

    raw_type = str(
        document.get("passageType")
        or document.get("sourceType")
        or ""
    ).lower()

    if "triple" in raw_type or "三" in raw_type:
        return "triple"
    if "double" in raw_type or "雙" in raw_type or "双" in raw_type:
        return "double"
    return "single"


def infer_reading_skill_codes(
    part: int,
    prompt: str,
    test_point: str,
    passage_type: str,
) -> list[str]:
    """Map a Part 6-7 question to seeded reading skill codes."""
    combined = f"{prompt} {test_point}".lower()
    codes: list[str] = []

    if part == 6:
        codes.append("READING_TEXT_COMPLETION")
        if (
            "sentence" in combined
            or "句子插入" in combined
            or "插入" in combined
        ):
            codes.append("READING_SENTENCE_INSERTION")
        return codes

    # Part 7 skill heuristics
    if passage_type in {"double", "triple"} or "跨" in combined or "整合" in combined:
        codes.append("READING_CROSS_TEXT")
    if (
        "main" in combined
        or "purpose" in combined
        or "主旨" in combined
        or "目的" in combined
    ):
        codes.append("READING_MAIN_IDEA")
    if (
        "infer" in combined
        or "imply" in combined
        or "suggest" in combined
        or "推論" in combined
        or "意圖" in combined
    ):
        codes.append("READING_INFERENCE")
    if (
        "closest in meaning" in combined
        or "word" in combined
        or "字義" in combined
        or "詞義" in combined
    ):
        codes.append("READING_VOCAB_IN_CONTEXT")
    if "insert" in combined or "句子插入" in combined:
        codes.append("READING_SENTENCE_INSERTION")

    if not codes:
        codes.append("READING_DETAIL")

    return codes


def extract_passages_from_guides(
    guides: dict[str, Any],
    *,
    parts: tuple[int, ...] = (6, 7),
) -> list[dict[str, Any]]:
    """Flatten reading-exercise-guides into structured passage + question dicts."""
    extracted: list[dict[str, Any]] = []

    for part in parts:
        guide = guides.get(str(part))
        if not isinstance(guide, dict):
            continue

        source_name = str(guide.get("sourceName") or "toeic-question-ocean").strip()[:255]
        exercises = guide.get("exercises") or []

        for exercise in exercises:
            if not isinstance(exercise, dict):
                continue

            exercise_num = exercise.get("exercise")
            source_url = str(exercise.get("sourceUrl") or "").strip()
            documents = exercise.get("documents") or []

            for doc_idx, document in enumerate(documents, start=1):
                if not isinstance(document, dict):
                    continue

                doc_num = document.get("document", doc_idx)
                content = str(document.get("text") or "").strip()
                if not content:
                    continue

                title = str(document.get("title") or "").strip()[:255] or None
                passage_type = infer_passage_type(part, document)
                passage_ref = (
                    f"{source_url}#P{part}-E{exercise_num}-D{doc_num}"
                    if source_url
                    else f"toeic-reading-guides:P{part}-E{exercise_num}-D{doc_num}"
                )
                passage_hash = sha256_json(
                    {
                        "part": part,
                        "content": normalize_text(content),
                    }
                )

                raw_questions = document.get("questions") or []
                parsed_questions: list[dict[str, Any]] = []

                for q_order, q in enumerate(raw_questions, start=1):
                    if not isinstance(q, dict):
                        continue

                    prompt = str(q.get("prompt") or "").strip()
                    choices = q.get("choices")
                    correct_opt = str(q.get("correctOption") or "").strip().upper()

                    if (
                        not prompt
                        or not isinstance(choices, list)
                        or len(choices) != 4
                        or not all(isinstance(c, str) and c.strip() for c in choices)
                        or correct_opt not in OPTION_KEYS
                    ):
                        continue

                    options = {
                        key: choice.strip()
                        for key, choice in zip(OPTION_KEYS, choices)
                    }

                    explanation_parts = [
                        str(q.get("explanation") or "").strip(),
                        (
                            f"Evidence: {q['evidenceNote'].strip()}"
                            if isinstance(q.get("evidenceNote"), str)
                            and q["evidenceNote"].strip()
                            else ""
                        ),
                        str(q.get("distractorAnalysis") or "").strip(),
                    ]
                    explanation = "\n".join(p for p in explanation_parts if p) or None

                    test_point = str(q.get("testPoint") or "").strip()
                    q_num = q.get("number", q_order)
                    q_ref = f"{passage_ref}-Q{q_num}"
                    q_hash = sha256_json(
                        {
                            "part": part,
                            "passage_hash": passage_hash,
                            "content": normalize_text(prompt),
                            "options": {
                                k: normalize_text(v)
                                for k, v in sorted(options.items())
                            },
                        }
                    )

                    parsed_questions.append(
                        {
                            "question_order": q_order,
                            "part": part,
                            "content": prompt,
                            "options": options,
                            "correct_option_key": correct_opt,
                            "explanation": explanation,
                            "source_name": source_name,
                            "source_reference": q_ref,
                            "content_hash": q_hash,
                            "skill_codes": infer_reading_skill_codes(
                                part,
                                prompt,
                                test_point,
                                passage_type,
                            ),
                        }
                    )

                if not parsed_questions:
                    continue

                extracted.append(
                    {
                        "part": part,
                        "title": title,
                        "passage_type": passage_type,
                        "content": content,
                        "source_name": source_name,
                        "source_reference": passage_ref,
                        "content_hash": passage_hash,
                        "questions": parsed_questions,
                    }
                )

    return extracted


def resolve_owner_user_id(
    session: Session,
    requested_owner_id: int | None,
) -> int:
    """Resolve the owner_user_id for private third-party records."""
    user_ids = list(
        session.execute(
            text("SELECT id FROM users ORDER BY id")
        ).scalars()
    )

    if requested_owner_id is not None:
        if requested_owner_id not in user_ids:
            raise ValueError(
                f"Owner user ID={requested_owner_id} not found."
            )
        return requested_owner_id

    if len(user_ids) == 1:
        return user_ids[0]

    raise ValueError(
        "Please specify --owner-user-id because the database does not "
        "contain exactly one user."
    )


def import_passages_into_session(
    session: Session,
    passages_data: list[dict[str, Any]],
    *,
    owner_user_id: int,
    apply: bool = False,
) -> dict[str, Any]:
    """Import extracted passages and questions into an active SQLAlchemy session."""
    existing_passage_hashes = set(
        session.scalars(select(ReadingPassage.content_hash)).all()
    )
    existing_question_hashes = set(
        session.scalars(select(Question.content_hash)).all()
    )

    skills_by_code = {
        skill.code: skill
        for skill in session.scalars(select(Skill)).all()
    }

    inserted_passages = 0
    skipped_passages = 0
    inserted_questions = 0
    skipped_questions = 0

    for p_data in passages_data:
        if p_data["content_hash"] in existing_passage_hashes:
            skipped_passages += 1
            skipped_questions += len(p_data["questions"])
            continue

        new_questions_data = [
            q_data
            for q_data in p_data["questions"]
            if q_data["content_hash"] not in existing_question_hashes
        ]
        skipped_questions += len(p_data["questions"]) - len(new_questions_data)

        if not new_questions_data:
            skipped_passages += 1
            continue

        inserted_passages += 1
        inserted_questions += len(new_questions_data)
        existing_passage_hashes.add(p_data["content_hash"])

        if not apply:
            for q_data in new_questions_data:
                existing_question_hashes.add(q_data["content_hash"])
            continue

        passage = ReadingPassage(
            owner_user_id=owner_user_id,
            part=p_data["part"],
            title=p_data["title"],
            passage_type=p_data["passage_type"],
            content=p_data["content"],
            source_type="third_party",
            source_name=p_data["source_name"],
            source_reference=p_data["source_reference"],
            usage_permission_status="unknown",
            visibility="private",
            content_hash=p_data["content_hash"],
        )
        session.add(passage)
        session.flush()

        for q_data in new_questions_data:
            existing_question_hashes.add(q_data["content_hash"])
            question = Question(
                owner_user_id=owner_user_id,
                passage_id=passage.id,
                question_order=q_data["question_order"],
                part=q_data["part"],
                content=q_data["content"],
                correct_option_key=q_data["correct_option_key"],
                explanation=q_data["explanation"],
                review_status="pending_review",
                source_type="third_party",
                source_name=q_data["source_name"],
                source_reference=q_data["source_reference"],
                usage_permission_status="unknown",
                visibility="private",
                content_hash=q_data["content_hash"],
                options=[
                    QuestionOption(
                        option_key=key,
                        content=q_data["options"][key],
                    )
                    for key in OPTION_KEYS
                ],
            )
            session.add(question)
            session.flush()

            for code in q_data["skill_codes"]:
                skill = skills_by_code.get(code)
                if skill is not None:
                    session.add(
                        QuestionSkill(
                            question_id=question.id,
                            skill_id=skill.id,
                        )
                    )

        session.flush()

    return {
        "mode": "apply" if apply else "dry_run",
        "owner_user_id": owner_user_id,
        "input_passages": len(passages_data),
        "input_questions": sum(len(p["questions"]) for p in passages_data),
        "would_insert_passages": inserted_passages,
        "would_insert_questions": inserted_questions,
        "inserted_passages": inserted_passages if apply else 0,
        "inserted_questions": inserted_questions if apply else 0,
        "skipped_passages": skipped_passages,
        "skipped_questions": skipped_questions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely import TOEIC Reading Part 6-7 passages and questions."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT,
        help="Path to reading-exercise-guides.js",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT,
        help="Path to output JSON report",
    )
    parser.add_argument(
        "--part",
        type=int,
        choices=[6, 7],
        default=None,
        help="Import only Part 6 or Part 7 (default: both 6 and 7)",
    )
    parser.add_argument(
        "--owner-user-id",
        type=int,
        default=None,
        help="Owner user ID for imported private third-party records.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist records to the database. Without this flag, runs dry-run.",
    )

    args = parser.parse_args()

    input_path = args.input if args.input.is_absolute() else PROJECT_ROOT / args.input
    report_path = args.report if args.report.is_absolute() else PROJECT_ROOT / args.report

    if not input_path.is_file():
        print(f"ERROR: Input file not found: {input_path}", file=sys.stderr)
        return 1

    parts = (args.part,) if args.part is not None else (6, 7)

    try:
        source_text = input_path.read_text(encoding="utf-8-sig")
        guides = parse_reading_guides_js(source_text)
        passages_data = extract_passages_from_guides(guides, parts=parts)

        with SessionLocal() as session:
            with session.begin():
                owner_id = resolve_owner_user_id(session, args.owner_user_id)
                report = import_passages_into_session(
                    session,
                    passages_data,
                    owner_user_id=owner_id,
                    apply=args.apply,
                )

        report["database"] = str(engine.url)
        report["input_file"] = str(input_path)
        report["parts"] = list(parts)

        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        print("Mode:", report["mode"])
        print("Parts:", report["parts"])
        print("Input passages:", report["input_passages"])
        print("Input questions:", report["input_questions"])
        print("Would insert passages:", report["would_insert_passages"])
        print("Would insert questions:", report["would_insert_questions"])
        print("Inserted passages:", report["inserted_passages"])
        print("Inserted questions:", report["inserted_questions"])
        print("Skipped passages:", report["skipped_passages"])
        print("Report:", report_path)
        return 0

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
