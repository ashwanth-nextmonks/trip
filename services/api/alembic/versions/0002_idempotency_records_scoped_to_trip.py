"""idempotency records scoped to trip

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-12 17:26:30.830274
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('idempotency_records', schema=None) as batch_op:
        batch_op.add_column(sa.Column('trip_id', sa.String(length=36), nullable=True))
        batch_op.create_index(batch_op.f('ix_idempotency_records_trip_id'), ['trip_id'], unique=False)
        batch_op.create_foreign_key('fk_idempotency_records_trip_id_trips', 'trips', ['trip_id'], ['id'], ondelete='CASCADE')



def downgrade() -> None:
    with op.batch_alter_table('idempotency_records', schema=None) as batch_op:
        batch_op.drop_constraint('fk_idempotency_records_trip_id_trips', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_idempotency_records_trip_id'))
        batch_op.drop_column('trip_id')

