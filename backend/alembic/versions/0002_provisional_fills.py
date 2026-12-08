"""Provisional fills from TWS, and the reviews a confirmation could not carry.

Additive only: columns that default to the state every existing row is
already in (not provisional, not superseded, not unconfirmed), and two
new tables. No row is written. See ad_journal.flex.provisional.

The review vocabularies already exist as types on PostgreSQL, so they
are named here without being created again; on SQLite the same
declaration is a VARCHAR with its CHECK, as everywhere else.

Revision ID: 5b3c1d0e7a92
Revises: aea81a41c460
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from ad_journal.db.enums import ExitReason, FollowedPlan, Grade, Mistake, MovedStop, Sizing
from ad_journal.db.enums import ENUM_TYPE_NAMES

revision: str = '5b3c1d0e7a92'
down_revision: str | None = 'aea81a41c460'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _existing(vocabulary) -> postgresql.ENUM:
    """A vocabulary 0001 created: its CHECK on SQLite, its type reused on
    PostgreSQL rather than created a second time."""
    return postgresql.ENUM(
        *[member.value for member in vocabulary],
        name=ENUM_TYPE_NAMES[vocabulary],
        create_type=False,
        create_constraint=True,
    )


def upgrade() -> None:
    op.add_column('executions', sa.Column('provisional', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('executions', sa.Column('superseded_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('executions', sa.Column('confirmed_by_execution_id', sa.Integer(), nullable=True))
    op.add_column('executions', sa.Column('unconfirmed', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('trades', sa.Column('is_provisional', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('sync_runs', sa.Column('statement_from_date', sa.Date(), nullable=True))
    op.add_column('sync_runs', sa.Column('statement_to_date', sa.Date(), nullable=True))

    op.create_table('held_reviews',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('held_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('trade_ref', sa.String(length=24), nullable=False),
    sa.Column('symbol', sa.String(length=40), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('opening_execution_id', sa.Integer(), nullable=True),
    sa.Column('followed_plan', _existing(FollowedPlan), nullable=True),
    sa.Column('exit_reason', _existing(ExitReason), nullable=True),
    sa.Column('moved_stop', _existing(MovedStop), nullable=True),
    sa.Column('sizing', _existing(Sizing), nullable=True),
    sa.Column('grade', _existing(Grade), nullable=True),
    sa.Column('lesson', sa.String(length=90), nullable=True),
    sa.Column('mfe_r', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('mae_r', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('held_review_mistakes',
    sa.Column('held_review_id', sa.Integer(), nullable=False),
    sa.Column('mistake', _existing(Mistake), nullable=False),
    sa.ForeignKeyConstraint(['held_review_id'], ['held_reviews.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('held_review_id', 'mistake')
    )


def downgrade() -> None:
    op.drop_table('held_review_mistakes')
    op.drop_table('held_reviews')
    with op.batch_alter_table('sync_runs', schema=None) as batch_op:
        batch_op.drop_column('statement_to_date')
        batch_op.drop_column('statement_from_date')
    with op.batch_alter_table('trades', schema=None) as batch_op:
        batch_op.drop_column('is_provisional')
    with op.batch_alter_table('executions', schema=None) as batch_op:
        batch_op.drop_column('unconfirmed')
        batch_op.drop_column('confirmed_by_execution_id')
        batch_op.drop_column('superseded_at')
        batch_op.drop_column('provisional')
