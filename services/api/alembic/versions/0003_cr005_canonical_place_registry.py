"""cr005 canonical place registry

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-12 18:37:38.475577
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('data_providers',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('license_terms', sa.Text(), nullable=False),
    sa.Column('storage_allowed', sa.Boolean(), nullable=False),
    sa.Column('max_cache_seconds', sa.Integer(), nullable=True),
    sa.Column('redistribution_allowed', sa.Boolean(), nullable=False),
    sa.Column('attribution_required', sa.Boolean(), nullable=False),
    sa.Column('attribution_text', sa.String(length=300), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('places',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('slug', sa.String(length=120), nullable=True),
    sa.Column('place_type', sa.String(length=30), nullable=False),
    sa.Column('canonical_name', sa.String(length=300), nullable=False),
    sa.Column('normalized_name', sa.Text(), nullable=False),
    sa.Column('country_code', sa.String(length=2), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('verification_status', sa.String(length=20), nullable=False),
    sa.Column('merged_into_id', sa.String(length=36), nullable=True),
    sa.Column('lat', sa.Float(), nullable=True),
    sa.Column('lon', sa.Float(), nullable=True),
    sa.Column('coordinates_fact_id', sa.String(length=36), nullable=True),
    sa.Column('created_from', sa.String(length=30), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(status = 'merged') = (merged_into_id IS NOT NULL)", name='ck_place_merged_target'),
    sa.CheckConstraint("place_type IN ('country', 'region', 'tribal_nation', 'city', 'national_park', 'state_park', 'recreation_area', 'tribal_park', 'landmark', 'attraction', 'artwork', 'natural_feature', 'viewpoint', 'trail', 'trailhead', 'parking', 'airport', 'transport_hub', 'lodging', 'hotel', 'resort', 'motel', 'lodge', 'restaurant')", name='ck_place_type'),
    sa.CheckConstraint("status IN ('active', 'candidate', 'merged', 'retired')", name='ck_place_status'),
    sa.CheckConstraint('(lat IS NULL) = (lon IS NULL)', name='ck_place_latlon_pair'),
    sa.CheckConstraint('lat IS NULL OR (lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180)', name='ck_latlon_range'),
    sa.CheckConstraint('lat IS NULL OR coordinates_fact_id IS NOT NULL', name='ck_latlon_sourced'),
    sa.ForeignKeyConstraint(['merged_into_id'], ['places.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('slug')
    )
    with op.batch_alter_table('places', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_places_normalized_name'), ['normalized_name'], unique=False)
        batch_op.create_index(batch_op.f('ix_places_place_type'), ['place_type'], unique=False)

    op.create_table('narration_scripts',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('variant', sa.String(length=20), nullable=False),
    sa.Column('language', sa.String(length=20), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('cited_fact_ids', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('labels', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('origin', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('approved_by', sa.String(length=64), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('draft', 'approved', 'retired')", name='ck_narration_status'),
    sa.CheckConstraint("variant IN ('short', 'detailed', 'family', 'cultural', 'geology', 'audio_guide')", name='ck_narration_variant'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('narration_scripts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_narration_scripts_place_id'), ['place_id'], unique=False)

    op.create_table('sources',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('provider_id', sa.String(length=64), nullable=False),
    sa.Column('source_type', sa.String(length=40), nullable=False),
    sa.Column('url', sa.String(length=500), nullable=True),
    sa.Column('title', sa.String(length=300), nullable=True),
    sa.Column('publisher', sa.String(length=200), nullable=True),
    sa.Column('retrieved_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['provider_id'], ['data_providers.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('accommodations',
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('property_type', sa.String(length=20), nullable=False),
    sa.Column('brand', sa.String(length=120), nullable=True),
    sa.Column('street', sa.String(length=300), nullable=True),
    sa.Column('locality', sa.String(length=120), nullable=True),
    sa.Column('region_code', sa.String(length=10), nullable=True),
    sa.Column('postal_code', sa.String(length=20), nullable=True),
    sa.Column('country_code', sa.String(length=2), nullable=True),
    sa.Column('official_website', sa.String(length=500), nullable=True),
    sa.Column('verification_status', sa.String(length=20), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=True),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("property_type IN ('hotel', 'resort', 'motel', 'lodge', 'unknown')", name='ck_property_type'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.PrimaryKeyConstraint('place_id')
    )
    op.create_table('place_aliases',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('alias', sa.String(length=300), nullable=False),
    sa.Column('normalized_alias', sa.Text(), nullable=False),
    sa.Column('alias_type', sa.String(length=20), nullable=False),
    sa.Column('language', sa.String(length=20), nullable=True),
    sa.Column('source_id', sa.String(length=36), nullable=True),
    sa.CheckConstraint("alias_type IN ('official', 'alternate', 'abbreviation', 'historical', 'indigenous', 'misspelling', 'local', 'code')", name='ck_alias_type'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('place_id', 'normalized_alias', name='uq_place_alias')
    )
    with op.batch_alter_table('place_aliases', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_aliases_normalized_alias'), ['normalized_alias'], unique=False)
        batch_op.create_index(batch_op.f('ix_place_aliases_place_id'), ['place_id'], unique=False)

    op.create_table('place_candidates',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_id', sa.String(length=64), nullable=False),
    sa.Column('trip_id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=300), nullable=False),
    sa.Column('normalized_name', sa.Text(), nullable=False),
    sa.Column('place_type', sa.String(length=30), nullable=True),
    sa.Column('locality_hint', sa.String(length=200), nullable=True),
    sa.Column('origin', sa.String(length=30), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('promoted_place_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'linked', 'rejected', 'promoted')", name='ck_candidate_status'),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['promoted_place_id'], ['places.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('place_candidates', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_candidates_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_place_candidates_trip_id'), ['trip_id'], unique=False)

    op.create_table('place_external_ids',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('provider_id', sa.String(length=64), nullable=False),
    sa.Column('external_id', sa.String(length=200), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=True),
    sa.Column('evidence', sa.Text(), nullable=True),
    sa.Column('refresh_due_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['provider_id'], ['data_providers.id'], ),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider_id', 'external_id', name='uq_provider_external_id')
    )
    with op.batch_alter_table('place_external_ids', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_external_ids_place_id'), ['place_id'], unique=False)

    op.create_table('place_facts',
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
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('is_current', sa.Boolean(), nullable=False),
    sa.Column('supersedes_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("claim_status <> 'verified' OR evidence IS NOT NULL", name='ck_fact_verified_evidence'),
    sa.CheckConstraint("claim_status <> 'verified' OR expires_at IS NOT NULL", name='ck_fact_verified_expires'),
    sa.CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name='ck_fact_sourced'),
    sa.CheckConstraint("claim_status IN ('verified', 'disputed', 'folklore', 'unverified')", name='ck_fact_claim'),
    sa.CheckConstraint("value_status = 'known' OR value IS NULL", name='ck_fact_unknown_has_no_value'),
    sa.CheckConstraint("value_status IN ('known', 'unknown')", name='ck_fact_value_status'),
    sa.CheckConstraint('expires_at IS NULL OR expires_at > checked_at', name='ck_fact_expiry_order'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.ForeignKeyConstraint(['supersedes_id'], ['place_facts.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('place_id', 'fact_key', 'language', 'version', name='uq_place_fact_version')
    )
    with op.batch_alter_table('place_facts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_facts_place_id'), ['place_id'], unique=False)
    # Expression index (not reflected by autogenerate on SQLite): one current fact per (place, key, language,
    # source), with NULL sources coalesced so unsourced facts are covered too.
    op.create_index(
        'uq_place_fact_current_per_source', 'place_facts',
        ['place_id', 'fact_key', 'language', sa.text("coalesce(source_id, '')")], unique=True,
        sqlite_where=sa.text('is_current'), postgresql_where=sa.text('is_current'),
    )

    op.create_table('place_relationships',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('subject_id', sa.String(length=36), nullable=False),
    sa.Column('relation', sa.String(length=30), nullable=False),
    sa.Column('object_id', sa.String(length=36), nullable=False),
    sa.Column('claim_status', sa.String(length=20), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=True),
    sa.Column('evidence', sa.Text(), nullable=True),
    sa.Column('curator_note', sa.Text(), nullable=True),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("claim_status <> 'verified' OR (evidence IS NOT NULL AND expires_at IS NOT NULL)", name='ck_relationship_verified_evidence'),
    sa.CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name='ck_relationship_sourced'),
    sa.CheckConstraint("claim_status IN ('verified', 'disputed', 'folklore', 'unverified')", name='ck_relationship_claim'),
    sa.CheckConstraint("relation IN ('located_in', 'part_of', 'near', 'access_point_for', 'parking_for', 'serves')", name='ck_relation'),
    sa.CheckConstraint('subject_id <> object_id', name='ck_relationship_not_self'),
    sa.ForeignKeyConstraint(['object_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.ForeignKeyConstraint(['subject_id'], ['places.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('subject_id', 'relation', 'object_id', name='uq_place_relationship')
    )
    with op.batch_alter_table('place_relationships', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_relationships_object_id'), ['object_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_place_relationships_subject_id'), ['subject_id'], unique=False)

    op.create_table('place_status_events',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('event_type', sa.String(length=30), nullable=False),
    sa.Column('severity', sa.String(length=10), nullable=False),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('applies_to_descendants', sa.Boolean(), nullable=False),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('verification_status', sa.String(length=20), nullable=False),
    sa.Column('source_id', sa.String(length=36), nullable=False),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("event_type IN ('closure', 'partial_closure', 'hazard', 'advisory', 'reopening')", name='ck_event_type'),
    sa.CheckConstraint("severity IN ('info', 'warning', 'critical')", name='ck_event_severity'),
    sa.CheckConstraint('expires_at > checked_at', name='ck_event_expiry'),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('place_status_events', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_place_status_events_place_id'), ['place_id'], unique=False)

    op.create_table('reservation_imports',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('trip_id', sa.String(length=36), nullable=False),
    sa.Column('owner_id', sa.String(length=64), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('property_name', sa.String(length=300), nullable=False),
    sa.Column('street', sa.String(length=300), nullable=True),
    sa.Column('locality', sa.String(length=120), nullable=True),
    sa.Column('region_code', sa.String(length=10), nullable=True),
    sa.Column('provider_ref', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('check_in_date', sa.Date(), nullable=True),
    sa.Column('check_out_date', sa.Date(), nullable=True),
    sa.Column('confirmation_masked', sa.String(length=20), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('linked_place_id', sa.String(length=36), nullable=True),
    sa.Column('candidate_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['candidate_id'], ['place_candidates.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['linked_place_id'], ['places.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('reservation_imports', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_reservation_imports_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_reservation_imports_trip_id'), ['trip_id'], unique=False)

    op.create_table('reservation_matches',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('reservation_id', sa.String(length=36), nullable=False),
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('rank', sa.Integer(), nullable=False),
    sa.Column('score', sa.Float(), nullable=False),
    sa.Column('reasons', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['reservation_id'], ['reservation_imports.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('reservation_matches', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_reservation_matches_reservation_id'), ['reservation_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('reservation_matches', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_reservation_matches_reservation_id'))

    op.drop_table('reservation_matches')
    with op.batch_alter_table('reservation_imports', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_reservation_imports_trip_id'))
        batch_op.drop_index(batch_op.f('ix_reservation_imports_owner_id'))

    op.drop_table('reservation_imports')
    with op.batch_alter_table('place_status_events', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_status_events_place_id'))

    op.drop_table('place_status_events')
    with op.batch_alter_table('place_relationships', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_relationships_subject_id'))
        batch_op.drop_index(batch_op.f('ix_place_relationships_object_id'))

    op.drop_table('place_relationships')
    op.drop_index('uq_place_fact_current_per_source', table_name='place_facts')
    with op.batch_alter_table('place_facts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_facts_place_id'))

    op.drop_table('place_facts')
    with op.batch_alter_table('place_external_ids', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_external_ids_place_id'))

    op.drop_table('place_external_ids')
    with op.batch_alter_table('place_candidates', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_candidates_trip_id'))
        batch_op.drop_index(batch_op.f('ix_place_candidates_owner_id'))

    op.drop_table('place_candidates')
    with op.batch_alter_table('place_aliases', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_place_aliases_place_id'))
        batch_op.drop_index(batch_op.f('ix_place_aliases_normalized_alias'))

    op.drop_table('place_aliases')
    op.drop_table('accommodations')
    op.drop_table('sources')
    with op.batch_alter_table('narration_scripts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_narration_scripts_place_id'))

    op.drop_table('narration_scripts')
    with op.batch_alter_table('places', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_places_place_type'))
        batch_op.drop_index(batch_op.f('ix_places_normalized_name'))

    op.drop_table('places')
    op.drop_table('data_providers')
