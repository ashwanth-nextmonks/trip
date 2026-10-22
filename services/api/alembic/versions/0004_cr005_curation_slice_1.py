"""cr005 curation slice 1

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-21 22:33:48.084171
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('curation_audit_events',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('actor', sa.String(length=64), nullable=False),
    sa.Column('action', sa.String(length=60), nullable=False),
    sa.Column('entity_type', sa.String(length=30), nullable=False),
    sa.Column('entity_id', sa.String(length=64), nullable=False),
    sa.Column('payload', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('curation_audit_events', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_curation_audit_events_actor'), ['actor'], unique=False)
        batch_op.create_index(batch_op.f('ix_curation_audit_events_at'), ['at'], unique=False)
        batch_op.create_index(batch_op.f('ix_curation_audit_events_entity_id'), ['entity_id'], unique=False)

    op.create_table('user_roles',
    sa.Column('user_id', sa.String(length=64), nullable=False),
    sa.Column('role', sa.String(length=30), nullable=False),
    sa.Column('granted_by', sa.String(length=64), nullable=False),
    sa.Column('granted_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("role IN ('curator', 'curation_admin')", name='ck_user_role'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'role')
    )
    op.create_table('source_snapshots',
    sa.Column('source_id', sa.String(length=36), nullable=False),
    sa.Column('media_type', sa.String(length=100), nullable=False),
    sa.Column('content_text', sa.Text(), nullable=False),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('byte_length', sa.Integer(), nullable=False),
    sa.Column('stored_by', sa.String(length=64), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('source_id')
    )
    op.create_table('place_fact_proposals',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('fact_key', sa.String(length=60), nullable=False),
    sa.Column('language', sa.String(length=20), nullable=False),
    sa.Column('value', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('value_status', sa.String(length=10), nullable=False),
    sa.Column('claim_status', sa.String(length=20), nullable=False),
    sa.Column('evidence', sa.Text(), nullable=True),
    sa.Column('curator_note', sa.Text(), nullable=True),
    sa.Column('source_id', sa.String(length=36), nullable=True),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('evidence_check', sa.String(length=20), nullable=False),
    sa.Column('conflicts', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('proposed_by', sa.String(length=64), nullable=False),
    sa.Column('auth_mode', sa.String(length=20), nullable=False),
    sa.Column('proposed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decided_by', sa.String(length=64), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.Text(), nullable=True),
    sa.Column('conflicts_acknowledged', sa.Boolean(), nullable=False),
    sa.Column('published_fact_id', sa.String(length=36), nullable=True),
    sa.CheckConstraint("(status = 'approved') = (published_fact_id IS NOT NULL)", name='ck_proposal_published'),
    sa.CheckConstraint("(status = 'pending') = (decided_by IS NULL)", name='ck_proposal_decided'),
    sa.CheckConstraint("claim_status <> 'verified' OR evidence IS NOT NULL", name='ck_proposal_verified_evidence'),
    sa.CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name='ck_proposal_sourced'),
    sa.CheckConstraint("claim_status IN ('verified', 'disputed', 'folklore', 'unverified')", name='ck_proposal_claim'),
    sa.CheckConstraint("evidence_check IN ('matched_snapshot', 'no_snapshot', 'no_evidence')", name='ck_proposal_evidence_check'),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name='ck_proposal_status'),
    sa.CheckConstraint("value_status = 'known' OR value IS NULL", name='ck_proposal_unknown_has_no_value'),
    sa.CheckConstraint("value_status IN ('known', 'unknown')", name='ck_proposal_value_status'),
    sa.CheckConstraint('decided_by IS NULL OR decided_by <> proposed_by', name='ck_proposal_four_eyes'),
    sa.CheckConstraint('expires_at IS NULL OR expires_at > checked_at', name='ck_proposal_expiry_order'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['published_fact_id'], ['place_facts.id'], ),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('place_fact_proposals', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_fact_proposals_place_id'), ['place_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_place_fact_proposals_status'), ['status'], unique=False)
    # Expression index: alembic cannot autogenerate it (same pattern as uq_place_fact_current_per_source in 0003).
    op.create_index(
        'uq_pending_fact_proposal', 'place_fact_proposals',
        ['place_id', 'fact_key', 'language', sa.text("coalesce(source_id, '')")], unique=True,
        sqlite_where=sa.text("status = 'pending'"), postgresql_where=sa.text("status = 'pending'"),
    )

    with op.batch_alter_table('sources', schema=None) as batch_op:
        batch_op.add_column(sa.Column('content_sha256', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('registered_by', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('registered_at', sa.DateTime(timezone=True), nullable=True))



def downgrade() -> None:
    # recreate='never': plain ALTER TABLE DROP COLUMN (SQLite >= 3.35). Recreating `sources` would fail while
    # place_facts/aliases reference it with foreign keys enforced.
    with op.batch_alter_table('sources', schema=None, recreate='never') as batch_op:
        batch_op.drop_column('registered_at')
        batch_op.drop_column('registered_by')
        batch_op.drop_column('content_sha256')

    op.drop_index('uq_pending_fact_proposal', table_name='place_fact_proposals')
    with op.batch_alter_table('place_fact_proposals', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_fact_proposals_status'))
        batch_op.drop_index(batch_op.f('ix_place_fact_proposals_place_id'))

    op.drop_table('place_fact_proposals')
    op.drop_table('source_snapshots')
    op.drop_table('user_roles')
    with op.batch_alter_table('curation_audit_events', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_curation_audit_events_entity_id'))
        batch_op.drop_index(batch_op.f('ix_curation_audit_events_at'))
        batch_op.drop_index(batch_op.f('ix_curation_audit_events_actor'))

    op.drop_table('curation_audit_events')
