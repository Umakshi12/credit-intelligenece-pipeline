"""
database.py
===========
Supabase integration for the Credit Intelligence Pipeline.

Uses the official supabase-py client which communicates over HTTPS (port 443).
This works through all ISP firewalls — no port 5432/6543 issues.

Tables (create these in the Supabase SQL Editor — run db_setup.py):
  - pipeline_sessions   : One row per run date (tracks current step, status)
  - companies           : Every CRISIL company scraped + all enrichment data
  - pipeline_steps_log  : Append-only audit trail of every pipeline step

Setup:
    1. Go to https://supabase.com → your project
    2. Get keys from:  Connect → API Keys tab
       - Project URL  →  SUPABASE_URL
       - Anon Key     →  SUPABASE_ANON_KEY
    3. Get service key from:  Project Settings → API → service_role
       - Service Role Key  →  SUPABASE_SERVICE_KEY
    4. Paste keys into .env
    5. Run db_setup.py to create the tables
"""

import os
import logging
from datetime import datetime
from typing import Optional, List, Dict, Any

from supabase import create_client, Client
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------

def get_supabase_client() -> Client:
    """
    Create and return a Supabase client using the service role key.

    Service role key bypasses Row Level Security — required for server-side scripts.
    Falls back to anon key if service key is not set.
    """
    url = os.environ.get("SUPABASE_URL", "").strip()
    service_key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    anon_key    = os.environ.get("SUPABASE_ANON_KEY", "").strip()

    if not url or url == "https://your-project.supabase.co":
        raise RuntimeError(
            "\n\n"
            "  ❌  SUPABASE_URL not set in .env!\n\n"
            "  1. Go to https://supabase.com → your project\n"
            "  2. Click 'Connect' button → 'API Keys' tab\n"
            "  3. Copy 'Project URL' → paste as SUPABASE_URL in .env\n"
        )

    key = service_key or anon_key
    if not key:
        raise RuntimeError(
            "\n\n"
            "  ❌  No Supabase API key set in .env!\n\n"
            "  For SUPABASE_SERVICE_KEY:\n"
            "    Project Settings → API → 'service_role' key  (recommended for scripts)\n\n"
            "  For SUPABASE_ANON_KEY:\n"
            "    Connect → API Keys → 'Anon Key'\n"
        )

    if service_key:
        logger.info(f"[DB] Using service role key → {url}")
    else:
        logger.warning("[DB] Using anon key — some operations may be restricted by RLS")

    return create_client(url, key)


# ---------------------------------------------------------------------------
# SQL for table creation  (run via Supabase SQL Editor or db_setup.py)
# ---------------------------------------------------------------------------

CREATE_TABLES_SQL = """
-- Pipeline Sessions: one row per run date
CREATE TABLE IF NOT EXISTS pipeline_sessions (
    id              SERIAL PRIMARY KEY,
    session_date    DATE        NOT NULL,
    current_step    VARCHAR(50) NOT NULL DEFAULT 'SCRAPE',
    status          VARCHAR(20) NOT NULL DEFAULT 'RUNNING',
    total_scraped   INTEGER     DEFAULT 0,
    total_leads     INTEGER     DEFAULT 0,
    created_at      TIMESTAMP   NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMP   NOT NULL DEFAULT NOW(),
    UNIQUE (session_date)
);

-- Companies: every CRISIL entry + all enrichment columns
CREATE TABLE IF NOT EXISTS companies (
    id                  SERIAL PRIMARY KEY,
    session_id          INTEGER     NOT NULL REFERENCES pipeline_sessions(id) ON DELETE CASCADE,
    company_name        TEXT        NOT NULL,
    rating_date         TEXT,
    rationale_title     TEXT,
    url                 TEXT,
    full_text           TEXT,
    funds_required      BOOLEAN,
    is_small_group_req  BOOLEAN,
    previous_rating     TEXT,
    current_rating      TEXT,
    rating_change       TEXT,
    rating_outlook      TEXT,
    reason              TEXT,
    summary             TEXT,
    keyword_citation    TEXT,
    cin                 VARCHAR(50),
    din                 VARCHAR(50),
    probe42_director    TEXT,
    designation         TEXT,
    mobile_1            VARCHAR(30),
    mobile              VARCHAR(30),
    email               TEXT,
    linkedin_url        TEXT,
    linkedin_research   TEXT,
    linkedin_message    TEXT,
    whatsapp_message    TEXT,
    created_at          TIMESTAMP   NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMP   NOT NULL DEFAULT NOW(),
    UNIQUE (session_id, url)
);

-- Audit log: every pipeline step event
CREATE TABLE IF NOT EXISTS pipeline_steps_log (
    id          SERIAL      PRIMARY KEY,
    session_id  INTEGER     NOT NULL REFERENCES pipeline_sessions(id) ON DELETE CASCADE,
    step        VARCHAR(50) NOT NULL,
    company_id  INTEGER     REFERENCES companies(id) ON DELETE SET NULL,
    message     TEXT,
    level       VARCHAR(10) NOT NULL DEFAULT 'INFO',
    logged_at   TIMESTAMP   NOT NULL DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_companies_session ON companies(session_id);
CREATE INDEX IF NOT EXISTS idx_companies_funds   ON companies(session_id, funds_required);
CREATE INDEX IF NOT EXISTS idx_log_session       ON pipeline_steps_log(session_id);
"""


# ---------------------------------------------------------------------------
# Database class
# ---------------------------------------------------------------------------

class Database:
    """
    Data layer for the Credit Intelligence pipeline.
    Supports two modes:
      1. Supabase HTTPS (via SUPABASE_URL + KEY) - works through all firewalls.
      2. Direct PostgreSQL (via SUPABASE_DB_URL/DATABASE_URL) - faster, uses psycopg2.
    """

    def __init__(self):
        self.client: Optional[Client] = None
        self.conn = None
        self.mode = "HTTPS"

    # ── Connection ───────────────────────────────────────────────────────
    def connect(self):
        """Initialize database connection."""
        db_url = os.environ.get("SUPABASE_DB_URL", os.environ.get("DATABASE_URL", "")).strip()
        
        if db_url and db_url.startswith("postgresql://"):
            try:
                import psycopg2
                from psycopg2.extras import RealDictCursor
                self.conn = psycopg2.connect(db_url, sslmode="require")
                self.mode = "DIRECT"
                logger.info(f"[DB] ✅ Connected to PostgreSQL (Direct)")
                return
            except Exception as e:
                logger.warning(f"[DB] Direct Postgres failed, falling back to HTTPS: {e}")

        # Fallback to Supabase HTTPS client
        self.client = get_supabase_client()
        self.mode = "HTTPS"
        logger.info(f"[DB] ✅ Supabase client ready (HTTPS)")

    def close(self):
        """Close connection."""
        if self.conn:
            self.conn.close()
            self.conn = None
        self.client = None
        logger.info(f"[DB] Connection closed ({self.mode}).")

    # ── Schema creation ──────────────────────────────────────────────────
    def create_tables(self):
        """
        Create all tables via Supabase RPC (runs raw SQL on the server).
        Requires service role key.
        """
        try:
            # Split and run each statement individually
            statements = [
                s.strip() for s in CREATE_TABLES_SQL.split(";")
                if s.strip() and not s.strip().startswith("--")
            ]
            for stmt in statements:
                if stmt:
                    self.client.rpc("exec_sql", {"query": stmt}).execute()
            logger.info("[DB] Tables and indexes ensured via RPC.")
        except Exception:
            # If exec_sql RPC doesn't exist, fall back to direct REST table checks
            logger.warning(
                "[DB] exec_sql RPC not available — tables must be created via the "
                "Supabase SQL Editor. Run db_setup.py for instructions."
            )
            self._verify_tables_exist()

    def _verify_tables_exist(self):
        """Check each required table exists by querying it."""
        tables = ["pipeline_sessions", "companies", "pipeline_steps_log"]
        missing = []
        for table in tables:
            try:
                self.client.table(table).select("id").limit(1).execute()
            except Exception:
                missing.append(table)

        if missing:
            raise RuntimeError(
                f"\n\n  ❌ Tables not found in Supabase: {missing}\n\n"
                "  Create them by running the SQL in the Supabase SQL Editor:\n"
                "  https://supabase.com/dashboard → SQL Editor → paste CREATE_TABLES_SQL\n"
                "  (printed by:  python db_setup.py --print-sql)\n"
            )
        logger.info(f"[DB] All tables verified: {tables}")

    # ── Session helpers ──────────────────────────────────────────────────
    def get_or_create_session(self, session_date: datetime) -> Dict[str, Any]:
        """Fetch existing session for the date, or create a new one."""
        date_str = session_date.strftime("%Y-%m-%d")

        # Try to fetch existing
        res = (
            self.client.table("pipeline_sessions")
            .select("*")
            .eq("session_date", date_str)
            .execute()
        )
        if res.data:
            row = res.data[0]
            logger.info(f"[DB] Resumed session {row['id']} for {date_str} (step={row['current_step']})")
            return row

        # Create new
        res = (
            self.client.table("pipeline_sessions")
            .insert({"session_date": date_str, "current_step": "SCRAPE", "status": "RUNNING"})
            .execute()
        )
        row = res.data[0]
        logger.info(f"[DB] Created new session {row['id']} for {date_str}")
        return row

    def update_session_step(self, session_id: int, step: str, **extra_fields):
        """Advance the pipeline step for a session."""
        payload = {"current_step": step, "updated_at": datetime.now().isoformat(), **extra_fields}
        self.client.table("pipeline_sessions").update(payload).eq("id", session_id).execute()

    def mark_session_complete(self, session_id: int, total_scraped: int, total_leads: int):
        """Mark the session as COMPLETE with final counts."""
        self.client.table("pipeline_sessions").update({
            "current_step":  "COMPLETE",
            "status":        "COMPLETE",
            "total_scraped": total_scraped,
            "total_leads":   total_leads,
            "updated_at":    datetime.now().isoformat(),
        }).eq("id", session_id).execute()

    # ── Company helpers ──────────────────────────────────────────────────
    def upsert_company(self, session_id: int, company: Dict[str, Any]) -> int:
        """Insert or update a company row. Returns the row id."""
        def _clean(v, *bad):
            return None if v in bad else v

        payload = {
            "session_id":        session_id,
            "company_name":      company.get("company_name"),
            "rating_date":       company.get("rating_date"),
            "rationale_title":   company.get("rationale_title"),
            "url":               company.get("url"),
            "full_text":         company.get("full_text"),
            "funds_required":    company.get("funds_required"),
            "is_small_group_req":company.get("is_small_group_requirement"),
            "previous_rating":   company.get("previous_rating"),
            "current_rating":    company.get("current_rating"),
            "rating_change":     company.get("rating_change"),
            "rating_outlook":    company.get("rating_outlook"),
            "reason":            company.get("reason"),
            "summary":           company.get("summary"),
            "keyword_citation":  company.get("keyword_citation"),
            "cin":               _clean(company.get("CIN"),               "N/A", None, ""),
            "din":               _clean(company.get("DIN"),               "N/A", None, ""),
            "probe42_director":  _clean(company.get("Probe42_Director"),  "N/A", None, ""),
            "designation":       _clean(company.get("Designation"),       "N/A", None, ""),
            "mobile_1":          _clean(company.get("Mobile_1"),          "N/A", None, ""),
            "mobile":            _clean(company.get("Mobile"),            "N/A", None, ""),
            "email":             _clean(company.get("Email"),             "N/A", None, ""),
            "linkedin_url":      _clean(company.get("Linkedin_URL"),      "N/A", None, ""),
            "linkedin_research": _clean(company.get("Linkedin_Research"), "N/A", None, ""),
            "linkedin_message":  _clean(company.get("Linkedin_Message"),  "N/A", None, ""),
            "whatsapp_message":  _clean(company.get("Whatsapp_Message"),  "N/A", None, ""),
            "updated_at":        datetime.now().isoformat(),
        }

        res = (
            self.client.table("companies")
            .upsert(payload, on_conflict="session_id,url")
            .execute()
        )
        return res.data[0]["id"]

    def get_session_companies(self, session_id: int) -> List[Dict[str, Any]]:
        """Fetch all companies for a session as pipeline-compatible dicts."""
        res = (
            self.client.table("companies")
            .select("*")
            .eq("session_id", session_id)
            .order("id")
            .execute()
        )
        return [_db_row_to_pipeline_dict(r) for r in res.data]

    def get_session_leads(self, session_id: int) -> List[Dict[str, Any]]:
        """Fetch only qualifying leads (funds_required=True) for a session."""
        res = (
            self.client.table("companies")
            .select("*")
            .eq("session_id", session_id)
            .eq("funds_required", True)
            .order("id")
            .execute()
        )
        return [_db_row_to_pipeline_dict(r) for r in res.data]

    # ── Audit log ────────────────────────────────────────────────────────
    def log_step(self, session_id: int, step: str, message: str,
                 company_id: int = None, level: str = "INFO"):
        """Append a row to the pipeline_steps_log audit table."""
        try:
            self.client.table("pipeline_steps_log").insert({
                "session_id": session_id,
                "step":       step,
                "company_id": company_id,
                "message":    message,
                "level":      level,
            }).execute()
        except Exception as e:
            logger.warning(f"[DB] Audit log failed: {e}")

    # ── Reporting ────────────────────────────────────────────────────────
    def get_all_sessions(self) -> List[Dict[str, Any]]:
        """Return all sessions ordered by date (newest first)."""
        res = (
            self.client.table("pipeline_sessions")
            .select("*")
            .order("session_date", desc=True)
            .execute()
        )
        return res.data

    def get_historical_leads(self, days: int = 30) -> List[Dict[str, Any]]:
        """Return all leads from the last N days."""
        from datetime import timedelta
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        res = (
            self.client.table("companies")
            .select("*, pipeline_sessions(session_date)")
            .eq("funds_required", True)
            .gte("created_at", cutoff)
            .order("created_at", desc=True)
            .execute()
        )
        return [_db_row_to_pipeline_dict(r) for r in res.data]


# ---------------------------------------------------------------------------
# Conversion helper
# ---------------------------------------------------------------------------

def _db_row_to_pipeline_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    """Convert a Supabase company row → flat dict used by the pipeline."""
    def _val(v):
        return v if v is not None else "N/A"

    return {
        "company_name":               _val(row.get("company_name")),
        "rating_date":                _val(row.get("rating_date")),
        "rationale_title":            _val(row.get("rationale_title")),
        "url":                        _val(row.get("url")),
        "full_text":                  row.get("full_text", ""),
        "funds_required":             row.get("funds_required"),
        "is_small_group_requirement": row.get("is_small_group_req"),
        "previous_rating":            _val(row.get("previous_rating")),
        "current_rating":             _val(row.get("current_rating")),
        "rating_change":              _val(row.get("rating_change")),
        "rating_outlook":             _val(row.get("rating_outlook")),
        "reason":                     _val(row.get("reason")),
        "summary":                    _val(row.get("summary")),
        "keyword_citation":           _val(row.get("keyword_citation")),
        "CIN":                        _val(row.get("cin")),
        "DIN":                        _val(row.get("din")),
        "Probe42_Director":           _val(row.get("probe42_director")),
        "Designation":                _val(row.get("designation")),
        "Mobile_1":                   _val(row.get("mobile_1")),
        "Mobile":                     _val(row.get("mobile")),
        "Email":                      _val(row.get("email")),
        "Linkedin_URL":               _val(row.get("linkedin_url")),
        "Linkedin_Research":          _val(row.get("linkedin_research")),
        "Linkedin_Message":           _val(row.get("linkedin_message")),
        "Whatsapp_Message":           _val(row.get("whatsapp_message")),
        "_db_id":                     row.get("id"),
    }
