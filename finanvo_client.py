import requests
from config import FINANVO_API_KEY, FINANVO_SECRET_KEY, FINANVO_API_URL

import logging

logger = logging.getLogger(__name__)

def clean_din(din_str):
    if not din_str:
        return ""
    # Extract digits to remove any text/spaces
    digits = "".join(filter(str.isdigit, str(din_str)))
    if digits:
        # Pad with leading zeroes to make it exactly 8 digits (restores truncated leading zeroes from spreadsheet tools)
        return digits.zfill(8)
    return str(din_str).strip()

def get_director_details(din):
    """
    Fetch director details from Finanvo API using DIN.
    Returns: Mobile_1, Mobile, Name, Email
    """
    if not din:
        return None

    # Clean and pad DIN to 8 digits
    din = clean_din(din)
    
    params = {"DIN": din}
    headers = {
        "x-api-key": FINANVO_API_KEY,
        "x-api-secret-key": FINANVO_SECRET_KEY,
        "Content-Type": "application/json"
    }
    
    try:
        response = requests.get(FINANVO_API_URL, params=params, headers=headers, timeout=15)
        if response.status_code == 200:
            data = response.json()
            if data.get("data"):
                res = data["data"]
                # According to user requirement: capture Mobile_1, mobile, Director name, Email
                return {
                    "Mobile_1": res.get("MOBILE_1", "N/A"),
                    "Mobile": res.get("MOBILE", "N/A"),
                    "Email": res.get("EMAIL", "N/A")
                }
            else:
                logger.warning(f"[FINANVO] No data found for DIN: {din}")
                return None
        else:
            logger.error(f"[FINANVO] API Error: {response.status_code} - {response.text}")
            return None
    except Exception as e:
        logger.error(f"[FINANVO] Request Exception: {e}")
        return None

def enrich_csv_with_finanvo(csv_path):
    import os
    import csv
    
    if not os.path.exists(csv_path):
        logger.error(f"CSV file not found: {csv_path}")
        return

    logger.info(f"Loading leads from {csv_path}...")
    rows = []
    
    # Read existing rows
    with open(csv_path, mode="r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        for row in reader:
            rows.append(row)

    # Ensure our new fields are in fieldnames
    new_fields = ["Mobile_1", "Mobile", "Director_Email"]
    for field in new_fields:
        if field not in fieldnames:
            fieldnames.append(field)

    updated_count = 0
    skipped_count = 0
    total_calls = 0

    logger.info(f"Starting Finanvo enrichment for {len(rows)} rows...")

    for idx, row in enumerate(rows, 1):
        din_raw = row.get("DIN", "")
        company_name = row.get("COMPANY NAME", "Unknown Company")
        
        # Resume capability: check if already successfully enriched
        m1 = row.get("Mobile_1", "")
        m2 = row.get("Mobile", "")
        de = row.get("Director_Email", "")
        
        # If any contact detail is found and not placeholder, skip
        if m1 and m1 not in ("", "N/A", "ERROR", "NOT FOUND"):
            logger.info(f"[{idx}/{len(rows)}] ⏩ Skip (Already Enriched): {company_name}")
            skipped_count += 1
            continue

        din = clean_din(din_raw)
        if not din:
            logger.info(f"[{idx}/{len(rows)}] ⏩ Skip (Empty DIN): {company_name}")
            row["Mobile_1"] = row.get("Mobile_1") or "N/A"
            row["Mobile"] = row.get("Mobile") or "N/A"
            row["Director_Email"] = row.get("Director_Email") or "N/A"
            continue

        logger.info(f"[{idx}/{len(rows)}] 🔍 Fetching Finanvo details for {company_name} (DIN: {din})...")
        total_calls += 1
        details = get_director_details(din)
        
        if details:
            row["Mobile_1"] = details.get("Mobile_1", "N/A")
            row["Mobile"] = details.get("Mobile", "N/A")
            row["Director_Email"] = details.get("Email", "N/A")
            logger.info(f"  --> ✅ SUCCESS: Mobile_1: {row['Mobile_1']} | Mobile: {row['Mobile']} | Email: {row['Director_Email']}")
            updated_count += 1
        else:
            row["Mobile_1"] = "NOT FOUND"
            row["Mobile"] = "NOT FOUND"
            row["Director_Email"] = "NOT FOUND"
            logger.warning(f"  --> ❌ FAILED: No data or API error for DIN {din}")

        # Save progress incrementally to a temp file and replace to prevent file corruption
        temp_csv = csv_path + ".tmp"
        try:
            with open(temp_csv, mode="w", newline="", encoding="utf-8") as f_temp:
                writer = csv.DictWriter(f_temp, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            if os.path.exists(temp_csv):
                os.replace(temp_csv, csv_path)
        except Exception as e:
            logger.error(f"Error saving progress to CSV: {e}")

    logger.info(f"Enrichment completed! Total rows: {len(rows)}, Enriched: {updated_count}, Skipped (Already done): {skipped_count}, API Calls: {total_calls}")

if __name__ == "__main__":
    import sys
    
    # Configure root logging to show info messages in console
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)]
    )
    
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        test_din = "07918596" # Default test DIN
        if len(sys.argv) > 2:
            test_din = sys.argv[2]
        logger.info(f"Testing Finanvo details for DIN: {test_din}")
        res = get_director_details(test_din)
        logger.info(f"Result: {res}")
        sys.exit(0)
    
    if len(sys.argv) > 1:
        csv_file = sys.argv[1]
        
    logger.info("=" * 60)
    logger.info("          FINANVO DIRECTOR CONTACT ENRICHMENT          ")
    logger.info("=" * 60)
    logger.info(f"Target CSV: {csv_file}")
    
    enrich_csv_with_finanvo(csv_file)
    logger.info("=" * 60)

