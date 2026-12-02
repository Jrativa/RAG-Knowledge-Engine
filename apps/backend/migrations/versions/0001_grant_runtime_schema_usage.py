"""Grant the runtime role use of the application schema."""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT USAGE ON SCHEMA knowledge_engine TO ke_runtime")


def downgrade() -> None:
    op.execute("REVOKE USAGE ON SCHEMA knowledge_engine FROM ke_runtime")
