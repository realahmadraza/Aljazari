"""initial_schema

Revision ID: 518ba85855d6
Revises: 
Create Date: 2026-06-29 00:18:22.260272

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "518ba85855d6"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create PostgreSQL enum types first
    projectstatus = postgresql.ENUM(
        "pending", "processing", "completed", "failed",
        name="projectstatus", create_type=True,
    )
    graphictype = postgresql.ENUM(
        "STATIC", "DYNAMIC",
        name="graphictype", create_type=True,
    )
    projectstatus.create(op.get_bind(), checkfirst=True)
    graphictype.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "video_projects",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("raw_script", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("total_chunks", sa.Integer, nullable=False, server_default="0"),
        sa.Column("estimated_duration_seconds", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_video_projects_status", "video_projects", ["status"])
    op.create_index("ix_video_projects_created_at", "video_projects", ["created_at"])

    op.create_table(
        "video_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "project_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("video_projects.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("chunk_id", sa.String(50), nullable=False),
        sa.Column("order_index", sa.Integer, nullable=False),
        sa.Column("timestamp_start", sa.String(20), nullable=False),
        sa.Column("timestamp_end", sa.String(20), nullable=False),
        sa.Column("audio_script", sa.Text, nullable=False),
        sa.Column("graphic_type", sa.Text, nullable=False),
        sa.Column("generation_parameters", sa.JSON, nullable=False),
        sa.Column("duration_seconds", sa.Integer, nullable=False, server_default="5"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_video_chunks_project_id", "video_chunks", ["project_id"])
    op.create_index("ix_video_chunks_project_order", "video_chunks", ["project_id", "order_index"])


def downgrade() -> None:
    op.drop_index("ix_video_chunks_project_order", "video_chunks")
    op.drop_index("ix_video_chunks_project_id", "video_chunks")
    op.drop_table("video_chunks")
    op.drop_index("ix_video_projects_created_at", "video_projects")
    op.drop_index("ix_video_projects_status", "video_projects")
    op.drop_table("video_projects")
    op.execute("DROP TYPE IF EXISTS graphictype")
    op.execute("DROP TYPE IF EXISTS projectstatus")
