"""
google_sheets.py
================
Simple Google Sheets integration.

Reads the final CSV and pushes it to a Google Sheet so anyone
can view / edit the data in real time.

Setup (one-time):
  1. Go to https://console.cloud.google.com
  2. Create a project (or use existing)
  3. Enable "Google Sheets API" and "Google Drive API"
  4. Create a Service Account → download the JSON key
  5. Save the JSON key as  service_account.json  next to this file
  6. Share your target Google Sheet with the service-account email
     (the email looks like: xxx@project.iam.gserviceaccount.com)
  7. Set GOOGLE_SHEET_ID in your .env  (the long ID from the sheet URL)

Dependencies:
  pip install gspread google-auth
"""

import os
import csv
import logging
from datetime import datetime

import gspread
from google.oauth2.service_account import Credentials
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
SERVICE_ACCOUNT_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "service_account.json"
)
GOOGLE_SHEET_ID = os.environ.get("GOOGLE_SHEET_ID", "")
WORKSHEET_NAME = os.environ.get("GOOGLE_SHEET_TAB", "Daily_Leads")

# Build the daily tab name (e.g. "Apr 21, 2026")
DAILY_TAB_NAME = datetime.now().strftime("%b %d, %Y")

# The exact columns we care about
CSV_COLUMNS = [
    "company_name", "rating_date", "current_rating", "funds_required",
    "DIN", "Probe42_Director", "Designation",
    "Mobile_1", "Mobile", "Email",
]


def get_column_letter(n):
    """PROC-11 FIX: Convert column index (1-based) to Excel-style letter (A, B, C... AA, AB)."""
    string = ""
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        string = chr(65 + remainder) + string
    return string


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_gspread_client():
    """Return an authorised gspread client using the service account JSON."""
    if not os.path.exists(SERVICE_ACCOUNT_FILE):
        raise FileNotFoundError(
            f"Service account JSON not found at: {SERVICE_ACCOUNT_FILE}\n"
            "Download it from Google Cloud Console → IAM → Service Accounts."
        )

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=scopes)
    return gspread.authorize(creds)


def _open_sheet(tab_name=None):
    """Open the target Google Sheet and return the worksheet."""
    if not GOOGLE_SHEET_ID:
        raise ValueError(
            "GOOGLE_SHEET_ID not set in .env!\n"
            "Open your Google Sheet → copy the ID from the URL:\n"
            "  https://docs.google.com/spreadsheets/d/<THIS_IS_THE_ID>/edit"
        )

    gc = _get_gspread_client()
    spreadsheet = gc.open_by_key(GOOGLE_SHEET_ID)
    tab_name = tab_name or DAILY_TAB_NAME

    # Get or create the worksheet tab
    try:
        worksheet = spreadsheet.worksheet(tab_name)
    except gspread.exceptions.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=tab_name, rows=1000, cols=25)
        logger.info(f"[SHEETS] Created new worksheet tab: '{tab_name}'")
        # Write column headers immediately so the tab is never empty
        worksheet.update(range_name="A1", values=[CSV_COLUMNS])
        try:
            worksheet.format("1", {"textFormat": {"bold": True}})
        except:
            pass

    return worksheet


def _open_sheet_by_name(tab_name=None):
    """Open a specific named tab (defaults to today's daily tab)."""
    return _open_sheet(tab_name=tab_name or DAILY_TAB_NAME)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def save_csv(data, csv_path):
    """
    Save a list of dicts to a CSV file with the standard column format.

    Parameters
    ----------
    data : list[dict]
        List of company records from the pipeline.
    csv_path : str
        Full path where the CSV will be saved.
    """
    if not data:
        logger.warning("[CSV] No data to save.")
        return

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in data:
            # Fill missing columns with N/A
            clean_row = {}
            for col in CSV_COLUMNS:
                val = row.get(col, "N/A")
                if val is None or val == "":
                    val = "N/A"
                clean_row[col] = val
            writer.writerow(clean_row)

    logger.info(f"[CSV] Saved {len(data)} rows → {csv_path}")


def push_to_google_sheets(csv_path):
    """
    Read the CSV file and append its contents to the Google Sheet master list.
    Deduplicates against existing data on the sheet (by company + date).
    """
    if not os.path.exists(csv_path):
        logger.error(f"[SHEETS] CSV file not found: {csv_path}")
        return False

    try:
        worksheet = _open_sheet()
    except Exception as e:
        logger.error(f"[SHEETS] Could not connect to Google Sheets: {e}")
        return False

    # Read the new data from CSV
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            new_rows = list(reader)
        
        if len(new_rows) < 2:
            logger.warning("[SHEETS] CSV has no lead data — nothing to append.")
            return False
        
        header = new_rows[0]
        rows_to_add = new_rows[1:]
    except Exception as e:
        logger.error(f"[SHEETS] Error reading CSV: {e}")
        return False

    try:
        # 1. Fetch existing data to deduplicate
        existing_data = worksheet.get_all_values()
        
        if not existing_data:
            # Sheet is empty — write everything including header
            worksheet.update(range_name="A1", values=[header] + rows_to_add)
            # Format header
            try:
                worksheet.format("1", {"textFormat": {"bold": True}})
            except: pass
            logger.info(f"[SHEETS] Initialized master sheet with {len(rows_to_add)} rows.")
            return True

        # 2. Extract keys for deduplication (Company + Date)
        # Find indices for company_name and rating_date
        try:
            name_idx = header.index("company_name")
            date_idx = header.index("rating_date")
        except ValueError:
            # Fallback if header doesn't match
            logger.warning("[SHEETS] Could not find name/date columns for deduplication. Overwriting to be safe.")
            worksheet.clear()
            worksheet.update(range_name="A1", values=[header] + rows_to_add)
            return True

        # Create a set of existing (name, date) tuples
        existing_keys = set()
        for row in existing_data[1:]:  # skip header
            if len(row) > max(name_idx, date_idx):
                existing_keys.add((row[name_idx].strip().lower(), row[date_idx].strip()))

        # 3. Filter new_rows to only include non-duplicates
        filtered_rows = []
        for row in rows_to_add:
            key = (row[name_idx].strip().lower(), row[date_idx].strip())
            if key not in existing_keys:
                filtered_rows.append(row)
            else:
                logger.info(f"[SHEETS] Skipping duplicate: {row[name_idx]}")

        if not filtered_rows:
            logger.info("[SHEETS] No new unique leads found to append.")
            return True

        # 4. Append filtered rows to the bottom
        worksheet.append_rows(filtered_rows, value_input_option="USER_ENTERED")
        
        logger.info(
            f"[SHEETS] ✅ Appended {len(filtered_rows)} new unique lead(s) to master list."
        )
        return True

    except Exception as e:
        logger.error(f"[SHEETS] Failed to update master sheet: {e}")
        return False


def push_data_to_google_sheets(data):
    """
    Convenience function: takes raw pipeline data (list of dicts),
    saves to a temp CSV, then pushes to Google Sheets.

    Parameters
    ----------
    data : list[dict]
        Pipeline records.

    Returns
    -------
    bool
        True if upload succeeded.
    """
    if not data:
        logger.warning("[SHEETS] No data to push.")
        return False

    data_dir = os.path.dirname(os.path.abspath(__file__))
    csv_path = os.path.join(data_dir, "daily_leads.csv")

    save_csv(data, csv_path)
    return push_to_google_sheets(csv_path)


# ---------------------------------------------------------------------------
# Standalone test
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    # Quick test with dummy data
    test_data = [
        {
            "company_name": "Test Corp",
            "rating_date": "Apr 19, 2026",
            "funds_required": True,
            "is_small_group_requirement": False,
            "DIN": "12345678",
            "Probe42_Director": "John Doe",
            "Designation": "Managing Director",
            "Mobile_1": "9876543210",
            "Mobile": "9876543211",
            "Email": "john@test.com",
            "current_rating": "Crisil BBB",
            "Linkedin_Message": "Hi John, ...",
            "Whatsapp_Message": "Hello John, ...",
        }
    ]

    print("Testing CSV save...")
    data_dir = os.path.dirname(os.path.abspath(__file__))
    save_csv(test_data, os.path.join(data_dir, "test_daily_leads.csv"))

    print("\nTesting Google Sheets push...")
    result = push_data_to_google_sheets(test_data)
    print(f"Push result: {'SUCCESS' if result else 'FAILED'}")
