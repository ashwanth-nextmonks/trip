"""trip tombstones and server instance id (WP-OFFLINE)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13

Adds `trip_tombstones` (trip id, owner id, deletion time; no trip content) so the owner's devices get positive
confirmation that a trip was deleted on this server, and the singleton `server_instance` row whose random id
changes when the database is replaced. See docs/adr/0003-confirmed-deletion-tombstones.md.
"""
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('trip_tombstones',
    sa.Column('trip_id', sa.String(length=36), nullable=False),
    sa.Column('owner_id', sa.String(length=64), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('trip_id')
    )
    op.create_index(op.f('ix_trip_tombstones_owner_id'), 'trip_tombstones', ['owner_id'], unique=False)
    server_instance = op.create_table('server_instance',
    sa.Column('singleton', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('instance_id', sa.String(length=36), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('singleton = 1', name='ck_server_instance_singleton'),
    sa.PrimaryKeyConstraint('singleton')
    )
    # Migration time is the real wall clock on purpose: app.clock is an application seam, not a schema concern.
    op.bulk_insert(server_instance, [
        {'singleton': 1, 'instance_id': str(uuid.uuid4()), 'created_at': datetime.now(UTC)},
    ])


def downgrade() -> None:
    op.drop_table('server_instance')
    op.drop_index(op.f('ix_trip_tombstones_owner_id'), table_name='trip_tombstones')
    op.drop_table('trip_tombstones')
