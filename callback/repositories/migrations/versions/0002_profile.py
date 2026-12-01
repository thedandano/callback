"""Profile into the database: pages, documents, resumes, the data stamp, and `runs.pdf_key`.

Additive only: new tables and one nullable column; no renames, no drops, and no normalized
ledger columns, so an older callback keeps reading and writing the ledger tables (review B1).
SQLite DDL may half-apply, so every step first checks what already exists (review S2).
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Keep equal to the tables in callback/repositories/ledger_schema.py (a test compares them).
_TABLES = {
    "profile_page": (
        sa.Column("resume_label", sa.Text, primary_key=True),
        sa.Column("page_id", sa.Text, primary_key=True),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
    ),
    "profile_doc": (
        sa.Column("kind", sa.Text, primary_key=True),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
    ),
    "resume": (
        sa.Column("label", sa.Text, primary_key=True),
        sa.Column("blob_key", sa.Text, nullable=False),
        sa.Column("filename", sa.Text, nullable=False),
    ),
    "storage_meta": (
        sa.Column("key", sa.Text, primary_key=True),
        sa.Column("value", sa.Text, nullable=False),
    ),
}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, columns in _TABLES.items():
        if not inspector.has_table(name):
            op.create_table(name, *columns)
    if "pdf_key" not in {column["name"] for column in inspector.get_columns("runs")}:
        op.add_column("runs", sa.Column("pdf_key", sa.Text))


def downgrade() -> None:
    raise NotImplementedError("revisions are additive; restore the backup tarball to go back")
