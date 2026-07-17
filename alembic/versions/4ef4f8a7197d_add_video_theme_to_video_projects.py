"""add_video_theme_to_video_projects

Revision ID: 4ef4f8a7197d
Revises: 7ecf6fbf2d81
Create Date: 2026-07-04 11:53:37.175300

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4ef4f8a7197d'
down_revision: Union[str, Sequence[str], None] = '7ecf6fbf2d81'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('video_projects', sa.Column('video_theme', sa.String(length=50), server_default='dark_mode_blue', nullable=False))


def downgrade() -> None:
    op.drop_column('video_projects', 'video_theme')
