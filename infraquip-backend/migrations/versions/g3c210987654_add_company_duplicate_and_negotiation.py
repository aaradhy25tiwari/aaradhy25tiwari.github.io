"""Add companies table, machine duplicate/ownership fields, and enquiry negotiation_offers

Revision ID: g3c210987654
Revises: f2b109876543
Create Date: 2026-12-08 16:30:00.000000

"""
import uuid
import re
import logging
from typing import Sequence, Union
from alembic import op
from sqlalchemy import text

logger = logging.getLogger("alembic.runtime.migration")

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

    # Backfill companies & primary/additional memberships chronologically so each company's
    # earliest user is processed first as primary before any additional users sharing GSTIN/PAN.
    conn = op.get_bind()
    rows = conn.execute(text("""
        SELECT
            u.id,
            u.created_at,
            u.full_name,
            COALESCE(NULLIF(TRIM(vp.gstin), ''), NULLIF(TRIM(bp.gstin), '')) AS raw_gstin,
            COALESCE(NULLIF(TRIM(vp.pan), ''), NULLIF(TRIM(bp.pan), '')) AS raw_pan,
            COALESCE(NULLIF(TRIM(vp.company_name), ''), NULLIF(TRIM(bp.company_name), ''), u.full_name) AS comp_name,
            COALESCE(vp.city, bp.city) AS comp_city,
            COALESCE(vp.state, bp.state) AS comp_state
        FROM users u
        LEFT JOIN vendor_profiles vp ON vp.user_id = u.id
        LEFT JOIN broker_profiles bp ON bp.user_id = u.id
        WHERE COALESCE(NULLIF(TRIM(vp.gstin), ''), NULLIF(TRIM(bp.gstin), ''), NULLIF(TRIM(vp.pan), ''), NULLIF(TRIM(bp.pan), '')) IS NOT NULL
        ORDER BY u.created_at ASC, u.id ASC
    """)).fetchall()

    for r in rows:
        gstin = re.sub(r"\s+", "", r.raw_gstin).upper() if r.raw_gstin else None
        pan = re.sub(r"\s+", "", r.raw_pan).upper() if r.raw_pan else None
        if gstin and len(gstin) > 20:
            logger.warning("Migration g3c210987654: discarding overlength GSTIN (len=%d) for user %s", len(gstin), r.id)
            gstin = None
        if pan and len(pan) > 15:
            logger.warning("Migration g3c210987654: discarding overlength PAN (len=%d) for user %s", len(pan), r.id)
            pan = None
        if gstin and len(gstin) == 15 and not pan:
            pan = gstin[2:12]
        if not gstin and not pan:
            continue

        comp = None
        if gstin:
            comp = conn.execute(
                text("SELECT id, gstin, pan FROM companies WHERE gstin = :g LIMIT 1"),
                {"g": gstin},
            ).fetchone()
        if not comp and pan:
            comp = conn.execute(
                text("SELECT id, gstin, pan FROM companies WHERE pan = :p LIMIT 1"),
                {"p": pan},
            ).fetchone()

        if not comp:
            comp_id = uuid.uuid4()
            conn.execute(
                text("""
                    INSERT INTO companies (id, name, gstin, pan, city, state, is_verified, created_at, updated_at)
                    VALUES (:id, :name, :gstin, :pan, :city, :state, FALSE, NOW(), NOW())
                """),
                {
                    "id": comp_id,
                    "name": (r.comp_name or r.full_name or "Company")[:300],
                    "gstin": gstin,
                    "pan": pan,
                    "city": r.comp_city[:100] if r.comp_city else None,
                    "state": r.comp_state[:100] if r.comp_state else None,
                },
            )
            has_primary = False
        else:
            comp_id = comp.id
            if gstin and not comp.gstin:
                gstin_conflict = conn.execute(
                    text("SELECT 1 FROM companies WHERE gstin = :g AND id != :cid LIMIT 1"),
                    {"g": gstin, "cid": comp_id},
                ).fetchone()
                if not gstin_conflict:
                    conn.execute(text("UPDATE companies SET gstin = :g WHERE id = :cid"), {"g": gstin, "cid": comp_id})
            if pan and not comp.pan:
                pan_conflict = conn.execute(
                    text("SELECT 1 FROM companies WHERE pan = :p AND id != :cid LIMIT 1"),
                    {"p": pan, "cid": comp_id},
                ).fetchone()
                if not pan_conflict:
                    conn.execute(text("UPDATE companies SET pan = :p WHERE id = :cid"), {"p": pan, "cid": comp_id})
            has_primary = conn.execute(
                text("SELECT 1 FROM users WHERE company_id = :cid AND is_company_primary = TRUE LIMIT 1"),
                {"cid": comp_id},
            ).fetchone() is not None

        if not has_primary:
            conn.execute(
                text("UPDATE users SET company_id = :cid, is_company_primary = TRUE, company_approved = TRUE WHERE id = :uid AND company_id IS NULL"),
                {"cid": comp_id, "uid": r.id},
            )
        else:
            conn.execute(
                text("UPDATE users SET company_id = :cid, is_company_primary = FALSE, company_approved = TRUE WHERE id = :uid AND company_id IS NULL"),
                {"cid": comp_id, "uid": r.id},
            )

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
