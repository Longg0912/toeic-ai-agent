"""Business logic for the TOEIC Mistake Notebook & Mistake Drill."""

from __future__ import annotations

import html as html_lib
import io
import re
from collections import Counter
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text, select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Attempt,
    Question,
    QuizItem,
    QuizSession,
    ReadingPassage,
)


class NoMistakesAvailableError(Exception):
    """Raised when the user has no matching mistakes to build a drill."""


def _serialize_passage(passage: ReadingPassage | None) -> dict[str, Any] | None:
    if passage is None:
        return None
    return {
        "id": passage.id,
        "part": passage.part,
        "title": passage.title,
        "passage_type": passage.passage_type,
        "content": passage.content,
        "documents": passage.documents_json,
    }


def _collect_user_mistake_records(
    session: Session,
    *,
    user_id: int,
) -> list[dict[str, Any]]:
    """Aggregate all questions the user has ever answered incorrectly.

    A question is considered:
    - unresolved: if the user's most recent attempt on that question_id is incorrect.
    - resolved: if the user missed it before, but their most recent attempt is correct.
    """
    rows = session.execute(
        select(Attempt, QuizItem)
        .join(QuizItem, Attempt.quiz_item_id == QuizItem.id)
        .where(Attempt.user_id == user_id)
        .order_by(Attempt.submitted_at.asc(), Attempt.id.asc())
    ).all()

    by_question: dict[int, dict[str, Any]] = {}

    for attempt, quiz_item in rows:
        qid = quiz_item.question_id
        snapshot = quiz_item.question_snapshot or {}
        record = by_question.get(qid)
        if record is None:
            record = {
                "question_id": qid,
                "wrong_count": 0,
                "total_attempts": 0,
                "last_is_correct": False,
                "last_selected_option_key": attempt.selected_option_key,
                "correct_option_key": quiz_item.answer_key_snapshot,
                "last_attempted_at": attempt.submitted_at,
                "snapshot": snapshot,
            }
            by_question[qid] = record

        record["total_attempts"] += 1
        if not attempt.is_correct:
            record["wrong_count"] += 1
        record["last_is_correct"] = bool(attempt.is_correct)
        record["last_selected_option_key"] = attempt.selected_option_key
        record["correct_option_key"] = quiz_item.answer_key_snapshot
        record["last_attempted_at"] = attempt.submitted_at
        if snapshot:
            record["snapshot"] = snapshot

    mistakes = [
        rec for rec in by_question.values() if rec["wrong_count"] > 0
    ]

    # Sort: unresolved first, then most recently attempted, then highest wrong_count
    mistakes.sort(
        key=lambda rec: (
            rec["last_is_correct"],  # False (unresolved) comes before True
            -(rec["last_attempted_at"].timestamp() if isinstance(rec["last_attempted_at"], datetime) else 0.0),
            -rec["wrong_count"],
        )
    )
    return mistakes


def get_mistake_summary(
    session: Session,
    *,
    user_id: int,
) -> dict[str, Any]:
    """Return high-level mistake metrics grouped by TOEIC Part and skill."""
    records = _collect_user_mistake_records(session, user_id=user_id)

    unresolved_count = sum(1 for r in records if not r["last_is_correct"])
    resolved_count = sum(1 for r in records if r["last_is_correct"])

    part_counts = {5: 0, 6: 0, 7: 0}
    unresolved_by_part = {5: 0, 6: 0, 7: 0}
    skill_counter: Counter[str] = Counter()

    for rec in records:
        snap = rec["snapshot"]
        part = int(snap.get("part", 5))
        if part in part_counts:
            part_counts[part] += 1
            if not rec["last_is_correct"]:
                unresolved_by_part[part] += 1

        if not rec["last_is_correct"]:
            for code in snap.get("skill_codes", []) or []:
                if isinstance(code, str) and code.strip():
                    skill_counter[code.strip()] += 1

    top_weak_skills = [
        {"skill_code": code, "mistake_count": count}
        for code, count in skill_counter.most_common(5)
    ]

    return {
        "total_mistakes": len(records),
        "unresolved_count": unresolved_count,
        "resolved_count": resolved_count,
        "by_part": {
            "part_5": part_counts[5],
            "part_6": part_counts[6],
            "part_7": part_counts[7],
        },
        "unresolved_by_part": {
            "part_5": unresolved_by_part[5],
            "part_6": unresolved_by_part[6],
            "part_7": unresolved_by_part[7],
        },
        "top_weak_skills": top_weak_skills,
    }


def list_user_mistakes(
    session: Session,
    *,
    user_id: int,
    part: int | None = None,
    status_filter: str = "unresolved",
    limit: int = 50,
) -> dict[str, Any]:
    """Return a filtered list of the user's missed questions."""
    records = _collect_user_mistake_records(session, user_id=user_id)
    notes_map = _load_user_mistake_notes(session, user_id=user_id)

    filtered: list[dict[str, Any]] = []
    for rec in records:
        snap = rec["snapshot"]
        rec_part = int(snap.get("part", 5))
        is_resolved = bool(rec["last_is_correct"])

        if part is not None and rec_part != part:
            continue
        if status_filter == "unresolved" and is_resolved:
            continue
        if status_filter == "resolved" and not is_resolved:
            continue

        filtered.append(
            {
                "question_id": rec["question_id"],
                "part": rec_part,
                "content": snap.get("content", ""),
                "difficulty": snap.get("difficulty"),
                "options": snap.get("options", []),
                "skill_codes": snap.get("skill_codes", []),
                "passage": snap.get("passage"),
                "explanation": snap.get("explanation"),
                "wrong_count": rec["wrong_count"],
                "total_attempts": rec["total_attempts"],
                "last_selected_option_key": rec["last_selected_option_key"],
                "correct_option_key": rec["correct_option_key"],
                "is_resolved": is_resolved,
                "last_attempted_at": rec["last_attempted_at"],
                "reason_tag": notes_map.get(rec["question_id"], {}).get("reason_tag"),
                "personal_note": notes_map.get(rec["question_id"], {}).get("personal_note"),
            }
        )

    total = len(filtered)
    return {
        "total": total,
        "items": filtered[:limit],
    }


def create_mistake_drill_session(
    session: Session,
    *,
    user_id: int,
    question_count: int = 10,
    part: int | None = None,
    include_resolved: bool = False,
) -> dict[str, Any]:
    """Create a real QuizSession composed exclusively of the user's mistakes."""
    records = _collect_user_mistake_records(session, user_id=user_id)

    candidates = []
    for rec in records:
        rec_part = int(rec["snapshot"].get("part", 5))
        if part is not None and rec_part != part:
            continue
        if not include_resolved and rec["last_is_correct"]:
            continue
        candidates.append(rec)

    if not candidates:
        raise NoMistakesAvailableError(
            "Không có câu lỗi sai nào phù hợp để tạo bài ôn tập."
        )

    selected = candidates[:question_count]
    question_ids = [rec["question_id"] for rec in selected]

    # Load fresh Question rows from DB when available so snapshots stay complete
    db_questions = session.scalars(
        select(Question)
        .where(Question.id.in_(question_ids))
        .options(
            selectinload(Question.options),
            selectinload(Question.skill_links),
            selectinload(Question.passage),
        )
    ).all()
    questions_by_id = {q.id: q for q in db_questions}

    now = datetime.now(timezone.utc)
    quiz_session = QuizSession(
        user_id=user_id,
        status="in_progress",
        started_at=now,
    )
    session.add(quiz_session)
    session.flush()

    quiz_items: list[QuizItem] = []
    for position, rec in enumerate(selected, start=1):
        qid = rec["question_id"]
        q = questions_by_id.get(qid)
        if q is not None:
            options = [
                {"option_key": opt.option_key, "content": opt.content}
                for opt in sorted(q.options, key=lambda o: o.option_key)
            ]
            snapshot = {
                "part": q.part,
                "content": q.content,
                "difficulty": q.difficulty,
                "options": options,
                "skill_codes": rec["snapshot"].get("skill_codes", []),
                "passage": _serialize_passage(q.passage),
                "explanation": q.explanation,
            }
            answer_key = q.correct_option_key
        else:
            snapshot = dict(rec["snapshot"])
            answer_key = rec["correct_option_key"]

        quiz_item = QuizItem(
            quiz_session_id=quiz_session.id,
            question_id=qid,
            position=position,
            question_snapshot=snapshot,
            answer_key_snapshot=answer_key,
        )
        session.add(quiz_item)
        quiz_items.append(quiz_item)

    session.commit()
    for item in quiz_items:
        session.refresh(item)

    response_items = []
    for item in quiz_items:
        snap = item.question_snapshot
        response_items.append(
            {
                "quiz_item_id": item.id,
                "question_id": item.question_id,
                "position": item.position,
                "part": snap.get("part", 5),
                "content": snap.get("content", ""),
                "difficulty": snap.get("difficulty"),
                "options": snap.get("options", []),
                "skill_codes": snap.get("skill_codes", []),
                "passage": snap.get("passage"),
            }
        )

    return {
        "session_id": quiz_session.id,
        "status": quiz_session.status,
        "started_at": quiz_session.started_at,
        "question_count": len(response_items),
        "items": response_items,
    }


def _clean_vi_explanation(explanation: str | None) -> str | None:
    if not explanation or not explanation.strip():
        return None
    if re.search(r"[\u4e00-\u9fff]", explanation):
        return None
    return explanation.strip()


def export_mistakes_markdown(
    session: Session,
    *,
    user_id: int,
    part: int | None = None,
    status_filter: str = "unresolved",
) -> bytes:
    """Export the user's Mistake Notebook as a clean Markdown study sheet."""
    summary = get_mistake_summary(session, user_id=user_id)
    data = list_user_mistakes(
        session,
        user_id=user_id,
        part=part,
        status_filter=status_filter,
        limit=500,
    )

    now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    lines = [
        "# Sổ Tay Lỗi Sai TOEIC Reading",
        "",
        f"- **Ngày xuất:** {now_str}",
        f"- **Tổng câu từng sai:** {summary['total_mistakes']} "
        f"(Cần ôn lại: {summary['unresolved_count']} · Đã khắc phục: {summary['resolved_count']})",
        f"- **Số câu trong báo cáo này:** {len(data['items'])}",
        "",
    ]

    weak_skills = summary.get("top_weak_skills") or []
    if weak_skills:
        skill_str = ", ".join(
            f"{s['skill_code']} ({s['mistake_count']} lỗi)" for s in weak_skills
        )
        lines.append(f"- **Kỹ năng hay sai nhất:** {skill_str}")
        lines.append("")

    lines.append("---")
    lines.append("")

    if not data["items"]:
        lines.append("_Không có câu lỗi sai nào phù hợp với bộ lọc hiện tại._")
    else:
        for idx, item in enumerate(data["items"], start=1):
            status_label = "Đã khắc phục" if item["is_resolved"] else "Cần ôn lại"
            lines.append(
                f"## Câu {idx} — ID #{item['question_id']} "
                f"(Part {item['part']} · Sai {item['wrong_count']} lần · {status_label})"
            )
            lines.append("")
            passage = item.get("passage")
            if isinstance(passage, dict) and passage.get("content"):
                if passage.get("title"):
                    lines.append(f"**Đoạn văn: {passage['title']}**")
                    lines.append("")
                lines.append(passage["content"])
                lines.append("")

            lines.append(f"**Câu hỏi:** {item['content']}")
            lines.append("")
            for opt in item.get("options", []):
                key = opt.get("option_key", "")
                text = opt.get("content", "")
                tag = ""
                if key == item.get("correct_option_key"):
                    tag = " **[Đáp án đúng]**"
                elif key == item.get("last_selected_option_key"):
                    tag = " *(Bạn đã chọn)*"
                lines.append(f"- **{key}.** {text}{tag}")
            lines.append("")

            exp = _clean_vi_explanation(item.get("explanation"))
            if exp:
                lines.append(f"**Giải thích:** {exp}")
                lines.append("")

            skills = item.get("skill_codes") or []
            if skills:
                lines.append(f"*Kỹ năng:* {', '.join(skills)}")
                lines.append("")

            lines.append("---")
            lines.append("")

    return "\n".join(lines).encode("utf-8")


def export_mistakes_html(
    session: Session,
    *,
    user_id: int,
    part: int | None = None,
    status_filter: str = "unresolved",
) -> bytes:
    """Export the user's Mistake Notebook as a print-ready HTML report (Save as PDF)."""
    summary = get_mistake_summary(session, user_id=user_id)
    data = list_user_mistakes(
        session,
        user_id=user_id,
        part=part,
        status_filter=status_filter,
        limit=500,
    )
    now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")

    cards_html: list[str] = []
    for idx, item in enumerate(data["items"], start=1):
        status_label = "Đã khắc phục" if item["is_resolved"] else "Cần ôn lại"
        badge_cls = "badge-ok" if item["is_resolved"] else "badge-warn"

        passage_html = ""
        passage = item.get("passage")
        if isinstance(passage, dict) and passage.get("content"):
            p_title = (
                f"<div class='passage-title'>{html_lib.escape(str(passage['title']))}</div>"
                if passage.get("title")
                else ""
            )
            passage_html = (
                f"<div class='passage'>{p_title}"
                f"<pre>{html_lib.escape(str(passage['content']))}</pre></div>"
            )

        opts_html = []
        for opt in item.get("options", []):
            key = html_lib.escape(str(opt.get("option_key", "")))
            text = html_lib.escape(str(opt.get("content", "")))
            cls = "opt"
            suffix = ""
            if opt.get("option_key") == item.get("correct_option_key"):
                cls += " opt-correct"
                suffix = " (Đáp án đúng)"
            elif opt.get("option_key") == item.get("last_selected_option_key"):
                cls += " opt-wrong"
                suffix = " (Bạn đã chọn)"
            opts_html.append(f"<li class='{cls}'><strong>{key}.</strong> {text}{suffix}</li>")

        exp = _clean_vi_explanation(item.get("explanation"))
        exp_html = (
            f"<div class='exp'><strong>Giải thích:</strong> {html_lib.escape(exp)}</div>"
            if exp
            else ""
        )

        cards_html.append(
            f"<article class='card'>"
            f"<div class='card-head'>"
            f"<span>Câu {idx} · ID #{item['question_id']} · Part {item['part']} · Sai {item['wrong_count']} lần</span>"
            f"<span class='badge {badge_cls}'>{status_label}</span>"
            f"</div>"
            f"{passage_html}"
            f"<p class='question'>{html_lib.escape(str(item['content']))}</p>"
            f"<ul class='options'>{''.join(opts_html)}</ul>"
            f"{exp_html}"
            f"</article>"
        )

    body_content = (
        "".join(cards_html)
        if cards_html
        else "<p class='empty'>Không có câu lỗi sai nào phù hợp với bộ lọc hiện tại.</p>"
    )

    doc_html = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<title>Sổ Tay Lỗi Sai TOEIC Reading</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; color: #1e293b; max-width: 860px; margin: 24px auto; padding: 0 20px; line-height: 1.55; }}
  h1 {{ margin: 0 0 6px 0; color: #0f172a; font-size: 24px; }}
  .meta {{ color: #475569; font-size: 13px; margin-bottom: 18px; }}
  .stats {{ display: flex; gap: 14px; margin-bottom: 22px; }}
  .stat {{ flex: 1; border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 14px; background: #f8fafc; }}
  .stat-val {{ font-size: 20px; font-weight: 700; color: #1d4ed8; }}
  .stat-lbl {{ font-size: 12px; color: #64748b; }}
  .card {{ border: 1px solid #cbd5e1; border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; page-break-inside: avoid; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: center; font-size: 13px; font-weight: 600; color: #334155; margin-bottom: 8px; }}
  .badge {{ padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .badge-warn {{ background: #fef3c7; color: #92400e; }}
  .badge-ok {{ background: #dcfce7; color: #166534; }}
  .passage {{ background: #f8fafc; border-left: 3px solid #3b82f6; padding: 10px 12px; margin-bottom: 10px; font-size: 13px; }}
  .passage-title {{ font-weight: 700; margin-bottom: 4px; }}
  .passage pre {{ white-space: pre-wrap; font-family: inherit; margin: 0; }}
  .question {{ font-weight: 600; margin: 6px 0 8px 0; }}
  .options {{ list-style: none; padding-left: 0; margin: 0 0 8px 0; }}
  .opt {{ padding: 4px 8px; border-radius: 6px; margin-bottom: 4px; }}
  .opt-correct {{ background: #dcfce7; color: #14532d; }}
  .opt-wrong {{ background: #fee2e2; color: #7f1d1d; }}
  .exp {{ font-size: 13px; color: #334155; background: #f1f5f9; padding: 8px 10px; border-radius: 6px; }}
  @media print {{ body {{ margin: 0; max-width: none; }} .no-print {{ display: none; }} }}
</style>
</head>
<body>
  <h1>Sổ Tay Lỗi Sai TOEIC Reading</h1>
  <div class="meta">Ngày xuất: {now_str} · Gợi ý: Nhấn Ctrl+P và chọn "Save as PDF" để lưu thành file PDF sắc nét.</div>
  <div class="stats">
    <div class="stat"><div class="stat-val">{summary['unresolved_count']}</div><div class="stat-lbl">Cần ôn lại</div></div>
    <div class="stat"><div class="stat-val">{summary['resolved_count']}</div><div class="stat-lbl">Đã khắc phục</div></div>
    <div class="stat"><div class="stat-val">{summary['total_mistakes']}</div><div class="stat-lbl">Tổng câu từng sai</div></div>
    <div class="stat"><div class="stat-val">{len(data['items'])}</div><div class="stat-lbl">Câu trong báo cáo</div></div>
  </div>
  {body_content}
</body>
</html>
"""
    return doc_html.encode("utf-8")


def export_mistakes_docx(
    session: Session,
    *,
    user_id: int,
    part: int | None = None,
    status_filter: str = "unresolved",
) -> bytes:
    """Export the user's Mistake Notebook as a formatted Microsoft Word (.docx) document."""
    from docx import Document as DocxDocument

    summary = get_mistake_summary(session, user_id=user_id)
    data = list_user_mistakes(
        session,
        user_id=user_id,
        part=part,
        status_filter=status_filter,
        limit=500,
    )

    doc = DocxDocument()
    doc.add_heading("Sổ Tay Lỗi Sai TOEIC Reading", level=0)

    now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    doc.add_paragraph(
        f"Ngày xuất: {now_str} | "
        f"Tổng câu từng sai: {summary['total_mistakes']} | "
        f"Cần ôn lại: {summary['unresolved_count']} | "
        f"Đã khắc phục: {summary['resolved_count']}"
    )

    weak_skills = summary.get("top_weak_skills") or []
    if weak_skills:
        skill_str = ", ".join(
            f"{s['skill_code']} ({s['mistake_count']} lỗi)" for s in weak_skills
        )
        doc.add_paragraph(f"Nhóm kỹ năng hay sai nhất: {skill_str}")

    if not data["items"]:
        doc.add_paragraph("Không có câu lỗi sai nào phù hợp với bộ lọc hiện tại.")
    else:
        for idx, item in enumerate(data["items"], start=1):
            status_label = "Đã khắc phục" if item["is_resolved"] else "Cần ôn lại"
            doc.add_heading(
                f"Câu {idx} — ID #{item['question_id']} (Part {item['part']} · Sai {item['wrong_count']} lần · {status_label})",
                level=2,
            )

            passage = item.get("passage")
            if isinstance(passage, dict) and passage.get("content"):
                if passage.get("title"):
                    p_title = doc.add_paragraph()
                    p_title.add_run(f"Đoạn văn: {passage['title']}").bold = True
                doc.add_paragraph(str(passage["content"]))

            q_para = doc.add_paragraph()
            q_para.add_run("Câu hỏi: ").bold = True
            q_para.add_run(str(item["content"]))

            for opt in item.get("options", []):
                key = str(opt.get("option_key", ""))
                text = str(opt.get("content", ""))
                marker = ""
                if key == item.get("correct_option_key"):
                    marker = " [Đáp án đúng]"
                elif key == item.get("last_selected_option_key"):
                    marker = " (Bạn đã chọn)"
                opt_p = doc.add_paragraph(style="List Bullet")
                run_k = opt_p.add_run(f"{key}. ")
                run_k.bold = True
                opt_p.add_run(f"{text}{marker}")

            exp = _clean_vi_explanation(item.get("explanation"))
            if exp:
                exp_p = doc.add_paragraph()
                exp_p.add_run("Giải thích: ").bold = True
                exp_p.add_run(exp)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


ALLOWED_MISTAKE_REASONS: frozenset[str] = frozenset(
    {
        "careless_reading",
        "vocabulary_gap",
        "grammar_gap",
        "paraphrase_trap",
        "time_pressure",
        "other",
    }
)


def _ensure_mistake_notes_table(session: Session) -> None:
    cols = session.execute(text("PRAGMA table_info(mistake_notes)")).fetchall()
    if cols:
        return
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS mistake_notes (
                user_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                reason_tag TEXT,
                personal_note TEXT,
                updated_at REAL NOT NULL,
                PRIMARY KEY (user_id, question_id)
            )
            """
        )
    )


def _load_user_mistake_notes(
    session: Session,
    *,
    user_id: int,
) -> dict[int, dict[str, str | None]]:
    cols = session.execute(text("PRAGMA table_info(mistake_notes)")).fetchall()
    if not cols:
        return {}
    rows = session.execute(
        text(
            """
            SELECT question_id, reason_tag, personal_note
            FROM mistake_notes
            WHERE user_id = :user_id
            """
        ),
        {"user_id": user_id},
    ).fetchall()
    return {
        int(row[0]): {
            "reason_tag": row[1],
            "personal_note": row[2],
        }
        for row in rows
    }


def upsert_mistake_note(
    session: Session,
    *,
    user_id: int,
    question_id: int,
    reason_tag: str | None = None,
    personal_note: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Save or update a student's mistake reflection tag and note for one question."""
    _ensure_mistake_notes_table(session)
    clean_reason = reason_tag.strip() if isinstance(reason_tag, str) and reason_tag.strip() else None
    if clean_reason is not None and clean_reason not in ALLOWED_MISTAKE_REASONS:
        raise ValueError("Invalid mistake reason tag.")
    clean_note = (
        personal_note.strip()[:500]
        if isinstance(personal_note, str) and personal_note.strip()
        else None
    )
    updated_at = time.time() if now is None else now
    session.execute(
        text(
            """
            INSERT INTO mistake_notes (user_id, question_id, reason_tag, personal_note, updated_at)
            VALUES (:user_id, :question_id, :reason_tag, :personal_note, :updated_at)
            ON CONFLICT(user_id, question_id) DO UPDATE SET
                reason_tag = excluded.reason_tag,
                personal_note = excluded.personal_note,
                updated_at = excluded.updated_at
            """
        ),
        {
            "user_id": user_id,
            "question_id": question_id,
            "reason_tag": clean_reason,
            "personal_note": clean_note,
            "updated_at": updated_at,
        },
    )
    session.commit()
    return {
        "question_id": question_id,
        "reason_tag": clean_reason,
        "personal_note": clean_note,
        "updated_at": updated_at,
    }
