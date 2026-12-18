"""Export public, approved TOEIC Reading (Part 5-7) question bank to portable JSON.

Usage (from project root):
    python scripts/export_question_bank.py

Exports only public, approved, usage-granted content (no users, attempts, or private items)
to `scripts/seed_data/toeic_question_bank.json` so any fresh clone can seed the full bank.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "toeic.sqlite3"
DEFAULT_OUTPUT_PATH = PROJECT_ROOT / "scripts" / "seed_data" / "toeic_question_bank.json"


def export_question_bank(
    db_path: Path = DEFAULT_DB_PATH,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> dict[str, Any]:
    """Read public approved skills, passages, and Part 5-7 questions from SQLite and write JSON."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        # 1. Export all skills
        skill_rows = conn.execute(
            "SELECT id, code, name, category FROM skills ORDER BY code ASC"
        ).fetchall()
        skill_id_to_code: dict[int, str] = {}
        skills: list[dict[str, Any]] = []
        for row in skill_rows:
            skill_id_to_code[int(row["id"])] = str(row["code"])
            skills.append(
                {
                    "code": str(row["code"]),
                    "name": str(row["name"]),
                    "category": str(row["category"]),
                }
            )

        # 2. Export public, usage-granted reading passages (Part 6 & 7)
        passage_rows = conn.execute(
            """
            SELECT
                id, part, title, passage_type, content, documents_json,
                source_type, source_name, source_reference, source_license,
                usage_permission_status, visibility, content_hash
            FROM reading_passages
            WHERE visibility = 'public'
              AND usage_permission_status = 'granted'
            ORDER BY part ASC, id ASC
            """
        ).fetchall()

        passage_id_to_hash: dict[int, str] = {}
        seen_passage_hashes: set[str] = set()
        passages: list[dict[str, Any]] = []
        for row in passage_rows:
            pid = int(row["id"])
            p_hash = str(row["content_hash"])
            passage_id_to_hash[pid] = p_hash
            if p_hash in seen_passage_hashes:
                continue
            seen_passage_hashes.add(p_hash)

            docs_val: Any = row["documents_json"]
            if isinstance(docs_val, str) and docs_val.strip():
                try:
                    docs_val = json.loads(docs_val)
                except ValueError:
                    docs_val = None
            elif not docs_val:
                docs_val = None

            passages.append(
                {
                    "part": int(row["part"]),
                    "title": row["title"],
                    "passage_type": str(row["passage_type"]),
                    "content": str(row["content"]),
                    "documents_json": docs_val,
                    "source_type": str(row["source_type"]),
                    "source_name": row["source_name"],
                    "source_reference": row["source_reference"],
                    "source_license": row["source_license"],
                    "usage_permission_status": str(row["usage_permission_status"]),
                    "visibility": "public",
                    "content_hash": p_hash,
                }
            )

        # 3. Preload options and question-skill links
        options_by_qid: dict[int, list[dict[str, str]]] = {}
        for row in conn.execute(
            """
            SELECT question_id, option_key, content
            FROM question_options
            ORDER BY question_id ASC, option_key ASC
            """
        ).fetchall():
            qid = int(row["question_id"])
            options_by_qid.setdefault(qid, []).append(
                {
                    "option_key": str(row["option_key"]),
                    "content": str(row["content"]),
                }
            )

        skills_by_qid: dict[int, list[str]] = {}
        for row in conn.execute(
            """
            SELECT question_id, skill_id
            FROM question_skills
            ORDER BY question_id ASC, skill_id ASC
            """
        ).fetchall():
            qid = int(row["question_id"])
            code = skill_id_to_code.get(int(row["skill_id"]))
            if code:
                skills_by_qid.setdefault(qid, []).append(code)

        # 4. Export public, approved, usage-granted questions with complete A-D options
        question_rows = conn.execute(
            """
            SELECT
                id, passage_id, question_order, part, content, explanation,
                correct_option_key, difficulty, review_status,
                source_type, source_name, source_reference, source_license,
                usage_permission_status, visibility, content_hash
            FROM questions
            WHERE visibility = 'public'
              AND review_status = 'approved'
              AND usage_permission_status = 'granted'
            ORDER BY part ASC, COALESCE(passage_id, 0) ASC, COALESCE(question_order, 0) ASC, id ASC
            """
        ).fetchall()

        seen_q_hashes: set[str] = set()
        questions: list[dict[str, Any]] = []
        part_counts = {5: 0, 6: 0, 7: 0}

        for row in question_rows:
            qid = int(row["id"])
            q_hash = str(row["content_hash"])
            if q_hash in seen_q_hashes:
                continue

            opts = options_by_qid.get(qid, [])
            if {o["option_key"] for o in opts} != {"A", "B", "C", "D"}:
                continue

            raw_passage_id = row["passage_id"]
            passage_hash: str | None = None
            if raw_passage_id is not None:
                passage_hash = passage_id_to_hash.get(int(raw_passage_id))
                if passage_hash is None:
                    # Skip questions referencing non-public passages
                    continue

            seen_q_hashes.add(q_hash)
            part = int(row["part"])
            if part in part_counts:
                part_counts[part] += 1

            questions.append(
                {
                    "part": part,
                    "passage_content_hash": passage_hash,
                    "question_order": row["question_order"],
                    "content": str(row["content"]),
                    "explanation": row["explanation"],
                    "correct_option_key": str(row["correct_option_key"]),
                    "difficulty": row["difficulty"],
                    "review_status": "approved",
                    "source_type": str(row["source_type"]),
                    "source_name": row["source_name"],
                    "source_reference": row["source_reference"],
                    "source_license": row["source_license"],
                    "usage_permission_status": "granted",
                    "visibility": "public",
                    "content_hash": q_hash,
                    "options": opts,
                    "skill_codes": sorted(set(skills_by_qid.get(qid, []))),
                }
            )
    finally:
        conn.close()

    payload = {
        "schema_version": 1,
        "skills": skills,
        "reading_passages": passages,
        "questions": questions,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "output_path": str(output_path),
        "skills": len(skills),
        "reading_passages": len(passages),
        "questions": len(questions),
        "part_counts": part_counts,
        "size_kb": round(output_path.stat().st_size / 1024.0, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export public approved TOEIC Part 5-7 question bank to JSON."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to source SQLite database (default: data/toeic.sqlite3)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Output JSON path (default: scripts/seed_data/toeic_question_bank.json)",
    )
    args = parser.parse_args()

    stats = export_question_bank(db_path=args.db, output_path=args.output)
    pc = stats["part_counts"]
    print(
        f"Exported question bank -> {stats['output_path']} ({stats['size_kb']} KB)\n"
        f"  Skills:           {stats['skills']}\n"
        f"  Reading passages: {stats['reading_passages']}\n"
        f"  Questions total:  {stats['questions']} "
        f"(Part 5: {pc[5]}, Part 6: {pc[6]}, Part 7: {pc[7]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
