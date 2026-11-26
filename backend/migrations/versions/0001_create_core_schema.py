"""create core schema

Revision ID: 0001
Revises:
Create Date: 2026-11-25 17:08:55.824108

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create users, expenses, and database-enforced expense rules."""
    category = postgresql.ENUM(
        "Food",
        "Groceries",
        "Entertainment",
        "Travel",
        "Rent",
        "Fees",
        "Others",
        name="expense_category",
        create_type=False,
    )
    category.create(op.get_bind(), checkfirst=False)

    op.create_table(
        "users",
        sa.Column(
            "id", sa.UUID(), nullable=False, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "expenses",
        sa.Column(
            "id", sa.UUID(), nullable=False, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("category", category, nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_expenses"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_expenses_user_id", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("amount > 0", name="ck_expenses_amount_positive"),
    )

    op.create_index(
        "uq_expenses_user_id_idempotency_key",
        "expenses",
        ["user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index("ix_expenses_user_id", "expenses", ["user_id"])

    op.execute(
        """
        CREATE FUNCTION set_expense_updated_at()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            NEW.updated_at := statement_timestamp();
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_expenses_updated_at
        BEFORE UPDATE ON expenses
        FOR EACH ROW
        EXECUTE FUNCTION set_expense_updated_at()
        """
    )


def downgrade() -> None:
    """Remove the core schema, including all user and expense data."""
    op.execute("DROP TRIGGER trg_expenses_updated_at ON expenses")
    op.execute("DROP FUNCTION set_expense_updated_at()")
    op.drop_index("ix_expenses_user_id", table_name="expenses")
    op.drop_index("uq_expenses_user_id_idempotency_key", table_name="expenses")
    op.drop_table("expenses")
    op.drop_table("users")
    postgresql.ENUM(name="expense_category").drop(op.get_bind(), checkfirst=False)
