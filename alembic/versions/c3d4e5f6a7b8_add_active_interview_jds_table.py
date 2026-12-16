"""add active_interview_jds table

Revision ID: c3d4e5f6a7b8
Revises: 521139d5f0c4
Create Date: 2026-12-14 19:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3d4e5f6a7b8'
down_revision: Union[str, Sequence[str], None] = '521139d5f0c4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table('active_interview_jds'):
        op.create_table(
            'active_interview_jds',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=True),
            sa.Column('jd_filename', sa.String(), nullable=False),
            sa.Column('questions_json', sa.JSON(), nullable=True),
            sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=True),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index(op.f('ix_active_interview_jds_id'), 'active_interview_jds', ['id'], unique=False)
        op.create_index(op.f('ix_active_interview_jds_user_id'), 'active_interview_jds', ['user_id'], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table('active_interview_jds'):
        op.drop_index(op.f('ix_active_interview_jds_user_id'), table_name='active_interview_jds')
        op.drop_index(op.f('ix_active_interview_jds_id'), table_name='active_interview_jds')
        op.drop_table('active_interview_jds')
