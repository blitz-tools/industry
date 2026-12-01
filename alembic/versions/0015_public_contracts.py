"""public contracts: the M15 contracts family tables

M15 completion-plan item 3, first family: the per-region public-contract
listing sync (/contracts/public/{region_id}/ → contracts) with its
items-once contents table (/contracts/public/items/{id}/ →
contract_items, the per-line BPC facts the BPC selection bias and the
M6-deferred contract-match fallbacks consume). No status column — the
live listing carries none (verified 2026-12-01); presence is the
outstanding signal, absence prunes. No FK between the tables: both are
sync mirrors pruned in one pass (the band's no-FK pattern).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "contracts",
        sa.Column("contract_id", sa.BigInteger(), primary_key=True),
        sa.Column("region_id", sa.BigInteger(), nullable=False),
        # ESI's own contract-type enum ("item_exchange", "courier", ...).
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("issuer_id", sa.BigInteger(), nullable=False),
        sa.Column("date_issued", sa.DateTime(), nullable=False),
        sa.Column("date_expired", sa.DateTime(), nullable=False),
        # The items-once marker (contents are immutable once issued).
        sa.Column("items_fetched", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_contracts_region", "contracts", ["region_id"])
    op.create_index("ix_contracts_expired", "contracts", ["date_expired"])
    op.create_table(
        "contract_items",
        # ESI's per-line key: same-type multiples stay separate lines.
        sa.Column("record_id", sa.BigInteger(), primary_key=True),
        sa.Column("contract_id", sa.BigInteger(), nullable=False),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("is_blueprint_copy", sa.Boolean(), nullable=False),
        sa.Column("is_included", sa.Boolean(), nullable=False),
        sa.Column("runs", sa.Integer(), nullable=True),
        sa.Column("material_efficiency", sa.Integer(), nullable=True),
        sa.Column("time_efficiency", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_contract_items_contract", "contract_items", ["contract_id"])
    op.create_index("ix_contract_items_type", "contract_items", ["type_id"])


def downgrade() -> None:
    op.drop_index("ix_contract_items_type", table_name="contract_items")
    op.drop_index("ix_contract_items_contract", table_name="contract_items")
    op.drop_table("contract_items")
    op.drop_index("ix_contracts_expired", table_name="contracts")
    op.drop_index("ix_contracts_region", table_name="contracts")
    op.drop_table("contracts")
