"""single_row_jsonb_chunks

Revision ID: 7ecf6fbf2d81
Revises: 518ba85855d6
Create Date: 2026-07-02 23:11:57.197942

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "7ecf6fbf2d81"
down_revision: Union[str, Sequence[str], None] = "518ba85855d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Drop old per-chunk table entirely
    op.drop_table("video_chunks")

    # Add new columns to video_projects
    op.add_column("video_projects", sa.Column("file_type", sa.String(20), nullable=False, server_default="pdf"))
    op.add_column("video_projects", sa.Column("refined_script", sa.Text, nullable=True))
    op.add_column("video_projects", sa.Column("chunks_json", postgresql.JSONB, nullable=True))

    # Drop the graphictype enum — no longer a DB-level enum (stored inside JSONB now)
    op.execute("DROP TYPE IF EXISTS graphictype")


def downgrade() -> None:
    op.drop_column("video_projects", "chunks_json")
    op.drop_column("video_projects", "refined_script")
    op.drop_column("video_projects", "file_type")
