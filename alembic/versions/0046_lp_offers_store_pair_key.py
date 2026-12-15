"""the LP offers key by their store pair — the game's own keying

(#358, the LP family's first-party migration)

ESI's loyalty-store offers carry the OFFER-TEMPLATE id — shared across
every store that stocks the offer (live-audited 2026-12-15: 3,333
distinct ids across 32,009 offers; one id in 173 stores; unique within
each store). The retired fuzzwork dataset hid this by renumbering rows
1..N; going first-party, the tables key the way the game does:
lp_offers by (offer_id, corporation_id), lp_offer_requirements by
(corporation_id, offer_id, type_id) — the requirements join carries
the store pair so a shared id never crosses stores.

Both tables are snapshot-replaced wholesale by the weekly sync, so the
migration recreates them and copies the existing rows across; the old
offer ids (the dataset's synthetic counter) are globally unique, so
the requirements' corporation_id back-fill joins unambiguously.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-15

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE lp_offers_mig ("
        " offer_id BIGINT NOT NULL,"
        " corporation_id BIGINT NOT NULL,"
        " type_id BIGINT NOT NULL,"
        " quantity INTEGER NOT NULL,"
        " lp_cost BIGINT NOT NULL,"
        " ak_cost BIGINT NOT NULL,"
        " isk_cost BIGINT NOT NULL,"
        " created_at DATETIME NOT NULL,"
        " updated_at DATETIME NOT NULL,"
        " PRIMARY KEY (offer_id, corporation_id)"
        ")"
    )
    op.execute(
        "CREATE TABLE lp_offer_requirements_mig ("
        " corporation_id BIGINT NOT NULL,"
        " offer_id BIGINT NOT NULL,"
        " type_id BIGINT NOT NULL,"
        " quantity INTEGER NOT NULL,"
        " created_at DATETIME NOT NULL,"
        " updated_at DATETIME NOT NULL,"
        " PRIMARY KEY (corporation_id, offer_id, type_id)"
        ")"
    )
    # Requirements first — the back-fill joins the OLD offers table,
    # and the old ids are globally unique so the join is unambiguous.
    op.execute(
        "INSERT INTO lp_offer_requirements_mig"
        " (corporation_id, offer_id, type_id, quantity,"
        "  created_at, updated_at)"
        " SELECT o.corporation_id, r.offer_id, r.type_id, r.quantity,"
        "  r.created_at, r.updated_at"
        " FROM lp_offer_requirements r"
        " JOIN lp_offers o ON o.offer_id = r.offer_id"
    )
    op.execute(
        "INSERT INTO lp_offers_mig"
        " (offer_id, corporation_id, type_id, quantity,"
        "  lp_cost, ak_cost, isk_cost, created_at, updated_at)"
        " SELECT offer_id, corporation_id, type_id, quantity,"
        "  lp_cost, ak_cost, isk_cost, created_at, updated_at"
        " FROM lp_offers"
    )
    op.execute("DROP TABLE lp_offer_requirements")
    op.execute("DROP TABLE lp_offers")
    op.execute("ALTER TABLE lp_offers_mig RENAME TO lp_offers")
    op.execute(
        "ALTER TABLE lp_offer_requirements_mig RENAME TO"
        " lp_offer_requirements"
    )
    op.create_index("ix_lp_offers_type", "lp_offers", ["type_id"])


def downgrade() -> None:
    """The old single-id shapes cannot represent the shared offer ids
    — the downgrade recreates them empty and the next weekly sync
    refills (the tables are the sync's snapshot cache)."""
    op.execute("DROP TABLE lp_offer_requirements")
    op.execute("DROP TABLE lp_offers")
    op.execute(
        "CREATE TABLE lp_offers ("
        " offer_id BIGINT NOT NULL,"
        " corporation_id BIGINT NOT NULL,"
        " type_id BIGINT NOT NULL,"
        " quantity INTEGER NOT NULL,"
        " lp_cost BIGINT NOT NULL,"
        " ak_cost BIGINT NOT NULL,"
        " isk_cost BIGINT NOT NULL,"
        " created_at DATETIME NOT NULL,"
        " updated_at DATETIME NOT NULL,"
        " PRIMARY KEY (offer_id)"
        ")"
    )
    op.execute(
        "CREATE TABLE lp_offer_requirements ("
        " offer_id BIGINT NOT NULL,"
        " type_id BIGINT NOT NULL,"
        " quantity INTEGER NOT NULL,"
        " created_at DATETIME NOT NULL,"
        " updated_at DATETIME NOT NULL,"
        " PRIMARY KEY (offer_id, type_id)"
        ")"
    )
    op.create_index("ix_lp_offers_type", "lp_offers", ["type_id"])
