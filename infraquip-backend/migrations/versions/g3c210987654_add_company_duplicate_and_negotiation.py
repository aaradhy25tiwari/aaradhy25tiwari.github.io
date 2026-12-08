"""Add companies table, machine duplicate/ownership fields, and enquiry negotiation_offers

Revision ID: g3c210987654
Revises: f2b109876543
Create Date: 2026-12-08 16:30:00.000000

"""
from typing import Sequence, Union
from alembic import op

revision: str = 'g3c210987654'
down_revision: Union[str, None] = 'f2b109876543'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            id UUID PRIMARY KEY,
            name VARCHAR(300) NOT NULL,
            gstin VARCHAR(20) UNIQUE,
            pan VARCHAR(15) UNIQUE,
            city VARCHAR(100),
            state VARCHAR(100),
            is_verified BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_companies_gstin ON companies (gstin);")
    op.execute("CREATE INDEX IF NOT EXISTS idx_companies_pan ON companies (pan);")

    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_id UUID REFERENCES companies(id) ON DELETE SET NULL;")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_company_primary BOOLEAN NOT NULL DEFAULT TRUE;")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved BOOLEAN NOT NULL DEFAULT TRUE;")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved_at TIMESTAMPTZ;")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS company_approved_by UUID;")
    op.execute("CREATE INDEX IF NOT EXISTS idx_users_company_id ON users (company_id);")

    op.execute("ALTER TABLE machines ADD COLUMN IF NOT EXISTS is_duplicate_flag BOOLEAN NOT NULL DEFAULT FALSE;")
    op.execute("ALTER TABLE machines ADD COLUMN IF NOT EXISTS duplicate_of_machine_id UUID REFERENCES machines(id) ON DELETE SET NULL;")
    op.execute("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_requested BOOLEAN NOT NULL DEFAULT FALSE;")
    op.execute("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_requested_at TIMESTAMPTZ;")
    op.execute("ALTER TABLE machines ADD COLUMN IF NOT EXISTS ownership_docs_note TEXT;")
    op.execute("CREATE INDEX IF NOT EXISTS idx_machines_duplicate_flag ON machines (is_duplicate_flag);")

    op.execute("ALTER TABLE enquiries ADD COLUMN IF NOT EXISTS negotiation_offers JSONB;")


def downgrade() -> None:
    op.execute("ALTER TABLE enquiries DROP COLUMN IF EXISTS negotiation_offers;")
    op.execute("DROP INDEX IF EXISTS idx_machines_duplicate_flag;")
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS ownership_docs_note;")
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS ownership_docs_requested_at;")
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS ownership_docs_requested;")
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS duplicate_of_machine_id;")
    op.execute("ALTER TABLE machines DROP COLUMN IF EXISTS is_duplicate_flag;")
    op.execute("DROP INDEX IF EXISTS idx_users_company_id;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS company_approved_by;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS company_approved_at;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS company_approved;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS is_company_primary;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS company_id;")
    op.execute("DROP INDEX IF EXISTS idx_companies_pan;")
    op.execute("DROP INDEX IF EXISTS idx_companies_gstin;")
    op.execute("DROP TABLE IF EXISTS companies;")
