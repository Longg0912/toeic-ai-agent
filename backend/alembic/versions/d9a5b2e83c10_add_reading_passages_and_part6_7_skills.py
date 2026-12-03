"""add reading_passages table and part 6-7 reading skills

Revision ID: d9a5b2e83c10
Revises: c8d4a1f92b70
Create Date: 2026-12-03 11:20:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d9a5b2e83c10"
down_revision: Union[str, Sequence[str], None] = "c8d4a1f92b70"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


PART6_7_READING_SKILLS = [
    (
        "READING_TEXT_COMPLETION",
        "Đọc hiểu - Hoàn thành đoạn văn (Part 6)",
        "reading",
    ),
    (
        "READING_SENTENCE_INSERTION",
        "Đọc hiểu - Điền câu vào đoạn văn (Part 6/7)",
        "reading",
    ),
    (
        "READING_MAIN_IDEA",
        "Đọc hiểu - Ý chính và mục đích văn bản",
        "reading",
    ),
    (
        "READING_DETAIL",
        "Đọc hiểu - Thông tin chi tiết",
        "reading",
    ),
    (
        "READING_INFERENCE",
        "Đọc hiểu - Suy luận và ngụ ý",
        "reading",
    ),
    (
        "READING_VOCAB_IN_CONTEXT",
        "Đọc hiểu - Từ vựng trong ngữ cảnh",
        "reading",
    ),
    (
        "READING_CROSS_TEXT",
        "Đọc hiểu - Liên kết thông tin đa đoạn văn",
        "reading",
    ),
]


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)

    if not inspector.has_table("reading_passages"):
        op.create_table(
            "reading_passages",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=True),
            sa.Column("part", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=True),
            sa.Column(
                "passage_type",
                sa.String(length=32),
                server_default=sa.text("'single'"),
                nullable=False,
            ),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("documents_json", sa.JSON(), nullable=True),
            sa.Column(
                "source_type",
                sa.String(length=32),
                server_default=sa.text("'original'"),
                nullable=False,
            ),
            sa.Column("source_name", sa.String(length=255), nullable=True),
            sa.Column("source_reference", sa.Text(), nullable=True),
            sa.Column("source_license", sa.String(length=200), nullable=True),
            sa.Column(
                "usage_permission_status",
                sa.String(length=20),
                server_default=sa.text("'unknown'"),
                nullable=False,
            ),
            sa.Column(
                "visibility",
                sa.String(length=10),
                server_default=sa.text("'public'"),
                nullable=False,
            ),
            sa.Column("content_hash", sa.String(length=64), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=False),
                server_default=sa.func.current_timestamp(),
                nullable=False,
            ),
            sa.CheckConstraint(
                "part IN (6, 7)",
                name="ck_reading_passages_part",
            ),
            sa.CheckConstraint(
                "passage_type IN ('text_completion', 'single', 'double', 'triple')",
                name="ck_reading_passages_type",
            ),
            sa.CheckConstraint(
                "source_type IN ('original', 'licensed', 'ai_generated', "
                "'user_uploaded', 'third_party')",
                name="ck_reading_passages_source_type",
            ),
            sa.CheckConstraint(
                "usage_permission_status IN ('unknown', 'granted', 'restricted')",
                name="ck_reading_passages_permission",
            ),
            sa.CheckConstraint(
                "visibility IN ('public', 'private')",
                name="ck_reading_passages_visibility",
            ),
            sa.CheckConstraint(
                "visibility = 'public' OR owner_user_id IS NOT NULL",
                name="ck_reading_passages_private_owner",
            ),
            sa.CheckConstraint(
                "length(trim(content)) > 0",
                name="ck_reading_passages_content_not_empty",
            ),
            sa.ForeignKeyConstraint(
                ["owner_user_id"],
                ["users.id"],
                name="fk_reading_passages_owner_user_id",
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
        )

        op.create_index(
            "ix_reading_passages_part_type",
            "reading_passages",
            ["part", "passage_type"],
            unique=False,
        )
        op.create_index(
            "ix_reading_passages_owner_user_id",
            "reading_passages",
            ["owner_user_id"],
            unique=False,
        )
        op.create_index(
            "ix_reading_passages_content_hash",
            "reading_passages",
            ["content_hash"],
            unique=False,
        )

    question_columns = {
        col["name"] for col in inspector.get_columns("questions")
    }

    if "passage_id" not in question_columns:
        is_sqlite = connection.dialect.name == "sqlite"
        if is_sqlite:
            op.execute(sa.text("PRAGMA foreign_keys=OFF"))
        try:
            with op.batch_alter_table("questions") as batch_op:
                batch_op.add_column(
                    sa.Column("passage_id", sa.Integer(), nullable=True)
                )
                batch_op.add_column(
                    sa.Column("question_order", sa.Integer(), nullable=True)
                )
                batch_op.create_foreign_key(
                    "fk_questions_passage_id",
                    "reading_passages",
                    ["passage_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
                batch_op.create_check_constraint(
                    "ck_questions_question_order",
                    "question_order IS NULL OR question_order >= 1",
                )
                batch_op.create_index(
                    "ix_questions_passage_id",
                    ["passage_id"],
                    unique=False,
                )
        finally:
            if is_sqlite:
                op.execute(sa.text("PRAGMA foreign_keys=ON"))

    for code, name, category in PART6_7_READING_SKILLS:
        existing = connection.execute(
            sa.text("SELECT id FROM skills WHERE code = :code"),
            {"code": code},
        ).scalar_one_or_none()

        if existing is None:
            connection.execute(
                sa.text(
                    "INSERT INTO skills (code, name, category) "
                    "VALUES (:code, :name, :category)"
                ),
                {
                    "code": code,
                    "name": name,
                    "category": category,
                },
            )


def downgrade() -> None:
    connection = op.get_bind()
    for code, _, _ in PART6_7_READING_SKILLS:
        connection.execute(
            sa.text("DELETE FROM skills WHERE code = :code"),
            {"code": code},
        )

    is_sqlite = connection.dialect.name == "sqlite"
    if is_sqlite:
        op.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table("questions") as batch_op:
            batch_op.drop_index("ix_questions_passage_id")
            batch_op.drop_constraint(
                "ck_questions_question_order",
                type_="check",
            )
            batch_op.drop_constraint(
                "fk_questions_passage_id",
                type_="foreignkey",
            )
            batch_op.drop_column("question_order")
            batch_op.drop_column("passage_id")
    finally:
        if is_sqlite:
            op.execute(sa.text("PRAGMA foreign_keys=ON"))

    op.drop_index(
        "ix_reading_passages_content_hash",
        table_name="reading_passages",
    )
    op.drop_index(
        "ix_reading_passages_owner_user_id",
        table_name="reading_passages",
    )
    op.drop_index(
        "ix_reading_passages_part_type",
        table_name="reading_passages",
    )
    op.drop_table("reading_passages")
