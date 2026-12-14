"""ai usage ledger and provider-bound consent (WP-ARCH; was 0006 on wp-arch/providers, see ADR 0005)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13

Adds `ai_usage` (per-call token counts for per-user rate limits and the monthly budget; no prompt/response text).
Rows outlive trip deletion with trip_id NULL, so deleting a trip does not reset the rate limit, and account deletion
with user_id NULL (unlinked from the account), so the monthly budget still counts their tokens; retention unlinks all
rows after 24 hours and deletes them after 400 days. Also adds
`ai_consents.provider_id` / `ai_consents.consent_text_version`. Existing consent rows keep NULL provider_id and so no
longer count: users re-consent to the named provider.
"""
import sqlalchemy as sa

from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('ai_usage',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.String(length=64), nullable=True),
    sa.Column('trip_id', sa.String(length=36), nullable=True),
    sa.Column('provider_id', sa.String(length=40), nullable=False),
    sa.Column('model_id', sa.String(length=80), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('input_tokens', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('output_tokens', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('usage_source', sa.String(length=10), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('reserved', 'ok', 'error', 'invalid')", name='ck_ai_usage_status'),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_ai_usage_created', 'ai_usage', ['created_at'], unique=False)
    op.create_index('ix_ai_usage_user_created', 'ai_usage', ['user_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_ai_usage_trip_id'), 'ai_usage', ['trip_id'], unique=False)
    with op.batch_alter_table('ai_consents', schema=None) as batch_op:
        batch_op.add_column(sa.Column('provider_id', sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column('consent_text_version', sa.String(length=80), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('ai_consents', schema=None) as batch_op:
        batch_op.drop_column('consent_text_version')
        batch_op.drop_column('provider_id')
    op.drop_index(op.f('ix_ai_usage_trip_id'), table_name='ai_usage')
    op.drop_index('ix_ai_usage_user_created', table_name='ai_usage')
    op.drop_index('ix_ai_usage_created', table_name='ai_usage')
    op.drop_table('ai_usage')
