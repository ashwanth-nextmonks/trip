"""place search prefilter (T-CR005-S1 minimal)

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-21

Adds `place_name_grams` (pg_trgm-style trigrams in a plain btree table; no extension required) and backfills it
from existing canonical names and aliases. The backfill uses Core SQL and a frozen copy of the trigram function so
later model changes cannot break a from-scratch upgrade.
"""
import sqlalchemy as sa

from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def _grams(norm: str) -> set[str]:
    out: set[str] = set()
    for word in norm.split():
        padded = f"  {word} "
        out |= {padded[i:i + 3] for i in range(len(padded) - 2)}
    return out


def upgrade() -> None:
    op.create_table('place_name_grams',
    sa.Column('place_id', sa.String(length=36), nullable=False),
    sa.Column('gram', sa.String(length=3), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('place_id', 'gram')
    )
    op.create_index('ix_place_name_grams_gram', 'place_name_grams', ['gram', 'place_id'], unique=False)

    conn = op.get_bind()
    names: dict[str, set[str]] = {}
    for pid, norm in conn.execute(sa.text("SELECT id, normalized_name FROM places")):
        names.setdefault(pid, set()).add(norm)
    for pid, norm in conn.execute(sa.text("SELECT place_id, normalized_alias FROM place_aliases")):
        names.setdefault(pid, set()).add(norm)
    rows = [{"place_id": pid, "gram": g} for pid, ns in names.items() for g in sorted(set().union(*map(_grams, ns)))]
    if rows:
        conn.execute(sa.text("INSERT INTO place_name_grams (place_id, gram) VALUES (:place_id, :gram)"), rows)


def downgrade() -> None:
    op.drop_index('ix_place_name_grams_gram', table_name='place_name_grams')
    op.drop_table('place_name_grams')
