import os
from dotenv import load_dotenv

load_dotenv()

# CRISIL Configuration
CRISIL_HOME_URL = "https://www.crisilratings.com/en/home/our-business/ratings/rating-rationale.html"
CRISIL_API_URL = "https://www.crisilratings.com/content/crisilratings/en/home/our-business/ratings/rating-rationale/_jcr_content/wrapper_100_par/ratingresultlisting.results.json?cmd=RR&start=0&limit=100&filters={}"

# OpenAI Configuration
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")

# Probe42 Configuration
PROBE42_USERNAME = os.environ.get("PROBE42_USERNAME", "")
PROBE42_PASSWORD = os.environ.get("PROBE42_PASSWORD", "")
PROBE42_BASE_URL = "https://business.probe42.in/"

# Finanvo Configuration
FINANVO_API_KEY = os.environ.get("FINANVO_API_KEY", "")
FINANVO_SECRET_KEY = os.environ.get("FINANVO_SECRET_KEY", "")
FINANVO_API_URL = "https://api.finanvo.in/director/profile/advance"

# SerpApi Configuration
SERPAPI_API_KEY = os.environ.get("SERPAPI_API_KEY")

# ── Supabase / PostgreSQL Configuration ────────────────────────────────────
# Full connection URI — set SUPABASE_DB_URL in your .env file
SUPABASE_DB_URL = os.environ.get("SUPABASE_DB_URL", "")

# Project Settings
DATA_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(DATA_DIR, "orchestration_log.txt")
FINAL_EXCEL_FILE = os.path.join(DATA_DIR, "Final_Consolidated_Report.xlsx")
MASTER_EXCEL_FILE = os.path.join(DATA_DIR, "Master_Database.xlsx")
