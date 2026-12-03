
"""Add Study Plan and Quiz Session integration.

Revision ID: c8d4a1f92b70
Revises: f2f8eab7a67a
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c8d4a1f92b70"

down_revision: Union[str, Sequence[str], None] = (
    "f2f8eab7a67a"
)

branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Connect quiz sessions to study plan tasks."""

    # Existing tasks receive the default threshold of 80%.
    with op.batch_alter_table(
        "study_plan_tasks",
        recreate="always",
    ) as batch_op:
        batch_op.add_column(
            sa.Column(
                "completion_threshold_percent",
                sa.Integer(),
                server_default=sa.text("80"),
                nullable=False,
            )
        )

        batch_op.create_check_constraint(
            "ck_study_plan_tasks_completion_threshold_percent",
            "completion_threshold_percent BETWEEN 0 AND 100",
        )

    # A task can have multiple quiz sessions.
    # Independent quiz sessions keep this column NULL.
    with op.batch_alter_table(
        "quiz_sessions",
        recreate="always",
    ) as batch_op:
        batch_op.add_column(
            sa.Column(
                "study_plan_task_id",
                sa.Integer(),
                nullable=True,
            )
        )

        batch_op.create_foreign_key(
            "fk_quiz_sessions_study_plan_task_id_study_plan_tasks",
            "study_plan_tasks",
            ["study_plan_task_id"],
            ["id"],
            ondelete="SET NULL",
        )

        batch_op.create_index(
            "ix_quiz_sessions_study_plan_task_started",
            ["study_plan_task_id", "started_at"],
            unique=False,
        )


def downgrade() -> None:
    """Remove Study Plan and Quiz Session integration."""

    with op.batch_alter_table(
        "quiz_sessions",
        recreate="always",
    ) as batch_op:
        batch_op.drop_index(
            "ix_quiz_sessions_study_plan_task_started"
        )

        batch_op.drop_constraint(
            "fk_quiz_sessions_study_plan_task_id_study_plan_tasks",
            type_="foreignkey",
        )

        batch_op.drop_column("study_plan_task_id")

    with op.batch_alter_table(
        "study_plan_tasks",
        recreate="always",
    ) as batch_op:
        batch_op.drop_constraint(
            "ck_study_plan_tasks_completion_threshold_percent",
            type_="check",
        )

        batch_op.drop_column(
            "completion_threshold_percent"
        )
