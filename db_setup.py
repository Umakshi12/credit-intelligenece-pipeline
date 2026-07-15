"""
db_setup.py
===========
Sets up tables in your Supabase project for the Credit Intelligence pipeline.

Usage:
    python db_setup.py              # Create tables + test connection
    python db_setup.py --test       # Test connection only
    python db_setup.py --print-sql  # Print the CREATE TABLE SQL to copy into Supabase
"""

import sys
import argparse
import logging
import os
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


def check_env():
    """Verify required environment variables are set."""
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_KEY", "") or os.environ.get("SUPABASE_ANON_KEY", "")

    missing = []
    if not url or "your-project" in url:
        missing.append("SUPABASE_URL")
    if not key:
        missing.append("SUPABASE_SERVICE_KEY  (or SUPABASE_ANON_KEY)")

    if missing:
        print("\n" + "=" * 60)
        print("  ❌  Missing keys in .env:")
        for m in missing:
            print(f"      • {m}")
        print("=" * 60)
        print("\nWhere to get them:")
        print("  1. Go to https://supabase.com → your project")
        print("  2. Click the 'Connect' button (top of page)")
        print("  3. Click the 'API Keys' tab:")
        print("       SUPABASE_URL       →  Project URL")
        print("       SUPABASE_ANON_KEY  →  Anon Key")
        print("  4. For SUPABASE_SERVICE_KEY:")
        print("       Project Settings → API → service_role key")
        print()
        sys.exit(1)
    return True


def test_connection():
    """Test the Supabase HTTPS connection."""
    from database import Database
    logger.info("Testing Supabase connection (HTTPS) …")
    db = Database()
    db.connect()
    print("\n" + "=" * 60)
    print("  ✅  Supabase Client Connected Successfully!")
    print("=" * 60)
    print(f"  Project URL : {os.environ.get('SUPABASE_URL')}")
    key_type = "service_role" if os.environ.get("SUPABASE_SERVICE_KEY") else "anon"
    print(f"  Key type    : {key_type}")
    print(f"  Protocol    : HTTPS (port 443) — no ISP blocking 🎉")
    print("=" * 60 + "\n")
    db.close()


def setup():
    """Create all tables in Supabase."""
    from database import Database, CREATE_TABLES_SQL

    db = Database()
    db.connect()

    print("\n" + "─" * 60)
    print("  Creating tables in Supabase …")
    print("─" * 60)

    # Try via RPC first
    try:
        db.create_tables()
        print("\n" + "=" * 60)
        print("  ✅  Database setup complete!")
        print("=" * 60)
        print("  Tables created:")
        print("    • pipeline_sessions")
        print("    • companies")
        print("    • pipeline_steps_log")
        print(f"\n  View your data at:")
        print(f"  https://supabase.com/dashboard/project/{_get_ref()}/editor")
        print("=" * 60 + "\n")
    except RuntimeError as e:
        # Tables need to be created manually via SQL Editor
        print("\n" + "=" * 60)
        print("  ⚠  Tables need to be created manually.")
        print("=" * 60)
        print(str(e))
        print("\n  SQL to run in Supabase SQL Editor:")
        print("  ─" * 30)
        print(CREATE_TABLES_SQL)
        print("  ─" * 30)
        print(f"\n  Open SQL Editor: https://supabase.com/dashboard/project/{_get_ref()}/sql")
        print()

    db.close()


def _get_ref():
    """Extract project ref from SUPABASE_URL."""
    url = os.environ.get("SUPABASE_URL", "https://unknown.supabase.co")
    return url.replace("https://", "").replace(".supabase.co", "")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Credit Intelligence – Supabase DB setup")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--test",      action="store_true", help="Test connection only.")
    group.add_argument("--print-sql", action="store_true", help="Print CREATE TABLE SQL.")
    args = parser.parse_args()

    if args.print_sql:
        from database import CREATE_TABLES_SQL
        print(CREATE_TABLES_SQL)
        sys.exit(0)

    check_env()

    if args.test:
        test_connection()
    else:
        test_connection()
        setup()
