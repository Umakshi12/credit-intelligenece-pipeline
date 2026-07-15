import os
import sys
import json
import argparse
import logging
import pandas as pd
from datetime import datetime, timedelta

# ---------------------------------------------------------------------------
# Component imports
# ---------------------------------------------------------------------------
from crisil_scraper import scrape_crisil_ratings
from analyst import analyze_funding_requirement, analyze_small_group_from_charges
from probe42_Scrapper import enrich_companies_generator
from finanvo_client import get_director_details
from linkedin_bot import (
    search_linkedin_profile_ddg,
    generate_outreach_messages,
    search_linkedin_robust
)
from config import DATA_DIR, FINAL_EXCEL_FILE, MASTER_EXCEL_FILE
from database import Database
from google_sheets import save_csv, push_to_google_sheets

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join(DATA_DIR, "orchestration_log.txt"), mode="a", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State persistence helpers  (JSON fallback — kept for emergency resume)
# ---------------------------------------------------------------------------
STATE_FILE = os.path.join(DATA_DIR, "workflow_state.json")


def load_json_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_json_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=4, default=str)


# ---------------------------------------------------------------------------
# Excel output helper
# ---------------------------------------------------------------------------
COLUMN_ORDER = [
    "company_name", "rating_date", "current_rating", "funds_required",
    "DIN", "Probe42_Director", "Designation",
    "Mobile_1", "Mobile", "Email",
]



def save_to_excel(data, filename, append=True, sheet_name=None):
    """
    Save a list-of-dicts to Excel. 
    If sheet_name is provided, it creates/updates that specific sheet in the file.
    If append is True and file exists, it preserves other sheets.
    """
    if not data:
        logger.warning("No data to save – skipping Excel write.")
        return

    filepath = os.path.join(DATA_DIR, filename)
    if not filepath.endswith(".xlsx"):
        filepath = filepath.replace(".csv", ".xlsx") if ".csv" in filepath else filepath + ".xlsx"

    # Create DataFrame
    df_new = pd.DataFrame(data)
    
    # Ensure all required columns exist
    for col in COLUMN_ORDER:
        if col not in df_new.columns:
            df_new[col] = "N/A"
    
    # Filter to requested column order
    df_new = df_new[[c for c in COLUMN_ORDER if c in df_new.columns]]
    
    # Clean 'url' for storage if present
    df_final = df_new.copy()
    if "url" in df_final.columns:
        df_final = df_final.drop(columns=["url"])

    # Default sheet name if not provided (e.g. "April 21, 2026")
    if not sheet_name:
        sheet_name = (datetime.now() - timedelta(days=1)).strftime("%B %d, %Y")

    try:
        if os.path.exists(filepath):
            # Append mode: open existing and add/replace sheet
            with pd.ExcelWriter(filepath, engine='openpyxl', mode='a', if_sheet_exists='replace') as writer:
                df_final.to_excel(writer, sheet_name=sheet_name, index=False)
        else:
            # Create new file
            with pd.ExcelWriter(filepath, engine='openpyxl') as writer:
                df_final.to_excel(writer, sheet_name=sheet_name, index=False)
        
        logger.info(f"Successfully saved {len(df_final)} record(s) to sheet '{sheet_name}' in {filepath}")
    except PermissionError:
        backup = filepath.replace(".xlsx", f"_LOCKED_BACKUP_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")
        logger.error(f"Permission Error: {filepath} is likely open. Saving to backup: {backup}")
        df_final.to_excel(backup, index=False)
    except Exception as e:
        logger.error(f"Error saving to Excel: {e}")


# ---------------------------------------------------------------------------
# Main pipeline helper
# ---------------------------------------------------------------------------

def validate_scraped_entry(entry: dict) -> tuple[bool, str]:
    """OPT-01: Validate scraped entry before costly LLM analysis."""
    if not entry:
        return False, "Null entry"
    if entry.get("error"):
        return False, f"Scrape error: {entry['error']}"
    if not entry.get("full_text") or len(entry["full_text"]) < 100:
        return False, f"Rationale text missing or too short ({len(entry.get('full_text',''))} chars)"
    return True, "OK"


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def run_orchestrator(target_date: datetime = None, limit: int = None):
    """
    Run the full credit intelligence pipeline for *target_date*.

    Parameters
    ----------
    target_date : datetime, optional
        Date to fetch CRISIL ratings for.  Defaults to today.
    limit : int, optional
        Cap the number of companies processed (useful for testing).

    Returns
    -------
    list[dict]
        Final enriched lead records (only companies where funds_required=True).
    """

    # ------------------------------------------------------------------
    # 0. Date setup
    # ------------------------------------------------------------------
    if target_date is None:
        target_date = datetime.now() - timedelta(days=1)

    # date_str = target_date.strftime("%Y-%m-%d")
    date_str = target_date.strftime("%b %d, %Y")
    logger.info("=" * 60)
    logger.info("  Credit Intelligence Orchestrator  –  STARTED")
    logger.info(f"  Target Date : {date_str}")
    logger.info(f"  Limit       : {limit or 'No limit (all companies)'}")
    logger.info("=" * 60)

    # ------------------------------------------------------------------
    # 1. Connect to PostgreSQL and ensure tables exist
    # ------------------------------------------------------------------
    db = Database()
    try:
        db.connect()
        db.create_tables()
    except Exception as e:
        logger.error(f"[DB] Could not connect to PostgreSQL: {e}")
        logger.warning("[DB] Falling back to JSON-only state management.")
        db = None  # graceful fallback

    # ------------------------------------------------------------------
    # 2. Get or create session
    # ------------------------------------------------------------------
    if db:
        session = db.get_or_create_session(target_date)
        session_id = session["id"]
        current_step = session["current_step"]
        logger.info(f"[DB] Session ID: {session_id}  |  Step: {current_step}")

        # Reload in-memory state from DB (enables crash resume)
        db_companies = db.get_session_companies(session_id)
        state = {
            "date":  date_str,
            "step":  current_step,
            "data":  db_companies,
        }
    else:
        # Pure JSON fallback
        state = load_json_state()
        session_id = None
        if state.get("date") != date_str:
            state = {"date": date_str, "step": "SCRAPE", "data": []}

    # Handle limit change on same day
    if state.get("step") != "COMPLETE":
        if limit and len(state.get("data", [])) < limit:
            if state.get("step") not in ("SCRAPE", None):
                logger.info(f"Limit increased ({limit} vs {len(state.get('data',[]))}). Re-triggering SCRAPE.")
                state["step"] = "SCRAPE"
    elif state.get("step") == "COMPLETE":
        logger.info(f"Session for {date_str} already completed. Use a higher --limit to process more.")

    def _persist(extra_step: str = None):
        """Save state to both PostgreSQL (primary) and JSON (fallback)."""
        step = extra_step or state["step"]
        # Update DB session step
        if db:
            db.update_session_step(session_id, step)
        # Upsert every company record
        for company in state["data"]:
            if db:
                db_id = db.upsert_company(session_id, company)
                company["_db_id"] = db_id
        # JSON backup
        save_json_state(state)

    # ══════════════════════════════════════════════════════════════════
    # STEP 1 – CRISIL Scraping
    # ══════════════════════════════════════════════════════════════════
    if state["step"] == "SCRAPE":
        logger.info("─" * 50)
        logger.info("STEP 1 / 5 → Lead Aggregation (CRISIL & Crunchbase)")
        logger.info("─" * 50)

        raw_ratings = scrape_crisil_ratings(target_date=target_date, limit=limit)
        
        # Fallback: try previous day (weekend / holiday guard)
        # if not raw_ratings:
        #     prev_date = (target_date - timedelta(days=1)).strftime("%b %d, %Y")
        #     logger.warning(f"No CRISIL entries today – trying previous day: {prev_date}")
        #     raw_ratings = scrape_crisil_ratings(target_date=prev_date, limit=limit)
        #     if raw_ratings:
        #         date_str = prev_date
        #         state["date"] = date_str
        #     else:
        #         logger.warning("No CRISIL data found for today or yesterday.")
        #         raw_ratings = []
                
        if raw_ratings:
            logger.info(f"CRISIL returned {len(raw_ratings)} entries for {date_str}.")

        if limit and raw_ratings:
            raw_ratings = raw_ratings[:limit]
            logger.info(f"Limiting to first {limit} CRISIL companies as requested.")

        # # 2. Fetch Crunchbase (from CSV, then Search Hack)
        # try:
        #     from crunchbase_parser import parse_crunchbase_csv
        #     crunchbase_ratings = parse_crunchbase_csv(limit=limit)
            
        #     if not crunchbase_ratings:
        #         logger.info("Crunchbase CSV not found or empty. Using Option C: Search Automation...")
        #         from crunchbase_searcher import search_crunchbase_companies_ddg
        #         crunchbase_ratings = search_crunchbase_companies_ddg(limit=limit or 5)
                
        #     logger.info(f"Crunchbase returned {len(crunchbase_ratings)} entries.")
        #     if crunchbase_ratings:
        #         raw_ratings.extend(crunchbase_ratings)
        # except Exception as e:
        #     logger.error(f"Failed to fetch Crunchbase leads: {e}")

        # if not raw_ratings:
        #     logger.error("No entries found from CRISIL or Crunchbase. Exiting.")
        #     if db:
        #         db.close()
        #     return []

        # if limit:
        #     raw_ratings = raw_ratings[:limit]
        #     logger.info(f"Limiting to first {limit} companies as requested.")

        logger.info("\nScrape Results (all companies found):")
        for idx, item in enumerate(raw_ratings, 1):
            source = item.get('source', 'CRISIL')
            logger.info(
                f"  [{idx}] [{source}] {item.get('company_name', 'UNKNOWN')} | "
                f"Date: {item.get('rating_date', 'N/A')} | "
                f"Title: {item.get('rationale_title', 'N/A')}"
            )

        # Merge – avoid duplicates by URL
        existing_urls = {item.get("url") for item in state.get("data", [])}
        new_entries = [item for item in raw_ratings if item.get("url") not in existing_urls]

        if new_entries:
            logger.info(f"Added {len(new_entries)} new companies to the session.")
            state["data"].extend(new_entries)
        else:
            logger.info("No new unique companies found.")

        state["step"] = "ANALYZE"
        _persist()
        if db:
            db.log_step(session_id, "SCRAPE", f"Scraped {len(raw_ratings)} entries; {len(new_entries)} new.")

    # ══════════════════════════════════════════════════════════════════
    # STEP 2 – AI Financial Analyst
    # ══════════════════════════════════════════════════════════════════
    if state["step"] == "ANALYZE":
        logger.info("─" * 50)
        logger.info("STEP 2 / 5 → AI Financial Analyst")
        logger.info("─" * 50)

        for i, company in enumerate(state["data"]):
            # OPT-01: Skip invalid entries
            is_valid, reason = validate_scraped_entry(company)
            if not is_valid:
                logger.warning(f"  [{i+1}] Skipping {company.get('company_name', 'Unknown')}: {reason}")
                continue

            if "funds_required" in company and company["funds_required"] is not None:
                logger.info(f"  [{i+1}] {company['company_name']} – already analysed, skipping.")
                continue

            logger.info(f"  [{i+1}/{len(state['data'])}] Analysing: {company['company_name']} ...")

            analysis = analyze_funding_requirement(
                company_name=company["company_name"],
                rationale_text=company.get("full_text", ""),
            )
            state["data"][i].update(analysis)

            funds_needed = analysis.get("funds_required", False)
            logger.info(
                f"         → funds_required: {funds_needed} | "
                f"rating: {analysis.get('current_rating','N/A')} | "
                f"outlook: {analysis.get('rating_outlook','N/A')}"
            )
            if funds_needed:
                logger.info(f"         ★ LEAD IDENTIFIED: {company['company_name']}")

            # Persist after each analysis (crash-safe)
            _persist("ANALYZE")
            if db:
                db.log_step(
                    session_id, "ANALYZE",
                    f"{company['company_name']} → funds_required={funds_needed}",
                    company_id=company.get("_db_id")
                )

        state["step"] = "ENRICH"
        _persist()

    # ══════════════════════════════════════════════════════════════════
    # STEP 3 & 4 – Probe42 (CIN/DIN) + Finanvo (contact)
    # ══════════════════════════════════════════════════════════════════
    if state["step"] == "ENRICH":
        logger.info("─" * 50)
        logger.info("STEP 3 / 5 → Probe42 Enrichment (CIN, DIN, Director)")
        logger.info("─" * 50)

        leads_indices = [
            i for i, c in enumerate(state["data"])
            if c.get("funds_required") is True
        ]

        if not leads_indices:
            logger.info("No companies with funds_required=True. Skipping enrichment.")
        else:
            logger.info(f"Found {len(leads_indices)} qualifying lead(s) for enrichment.")

            pending_indices = [
                i for i in leads_indices
                if not state["data"][i].get("DIN") or state["data"][i].get("DIN") == "N/A"
            ]

            if not pending_indices:
                logger.info("All qualifying leads already have Probe42 data. Skipping.")
            else:
                enrichment_tasks = [
                    (i, state["data"][i]["company_name"])
                    for i in pending_indices
                ]
                company_names_for_probe42 = [name for _, name in enrichment_tasks]

                logger.info(f"Sending {len(company_names_for_probe42)} company name(s) to Probe42:")
                for n in company_names_for_probe42:
                    logger.info(f"   • {n}")

                # ── CIN PRE-EXTRACTION ─────────────────────────────────────────
                # Extract CIN from rationale text if present to make Probe42 search 100% accurate.
                import re
                CIN_REGEX = r'([LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6})'
                for i in pending_indices:
                    full_text = state["data"][i].get("full_text", "")
                    if full_text:
                        match = re.search(CIN_REGEX, full_text)
                        if match:
                            cin_found = match.group(1)
                            # Store it temporarily in state so scraper can use it
                            state["data"][i]["pre_extracted_cin"] = cin_found
                            logger.info(f"   [CIN FOUND in Rationale] {state['data'][i]['company_name']} -> {cin_found}")

                # PROC-04 FIX: Use name-based matching instead of positional iterators
                # This prevents data corruption if a company is skipped by the generator.
                # modified to pass the full item dict wrapper so generator can see cin
                enrichment_items = []
                for i in pending_indices:
                    item = state["data"][i]
                    # Check if company is a proprietorship by name before searching
                    lower_name = item["company_name"].lower()
                    if "proprietor" in lower_name or "solo" in lower_name:
                         logger.info(f"   [FILTER] Skipping {item['company_name']} - Likely proprietorship.")
                         item["funds_required"] = False # Discard as lead
                         continue

                    # We pass a composite string "NAME|CIN" if CIN exists
                    search_key = item["company_name"]
                    if item.get("pre_extracted_cin"):
                        search_key = f"{item['company_name']}|{item['pre_extracted_cin']}"
                    enrichment_items.append(search_key)

                for probe42_result in enrich_companies_generator(enrichment_items):
                    actual_name = probe42_result.get("company_name")
                    details = probe42_result.get("details", {})
                    
                    # Search for the record in our state by company_name
                    # We only care about companies that were in our 'pending' list
                    target_entry = next((item for item in state["data"] if item["company_name"] == actual_name), None)
                    
                    if not target_entry:
                        logger.warning(f"[PROBE42] Received result for unknown company: {actual_name}")
                        continue

                    logger.info(f"\n  [PROBE42] → {actual_name}")

                    if details and "error" not in details:
                        cin   = details.get("cin")
                        din   = details.get("din")
                        dname = details.get("director_name")
                        desig = details.get("designation")

                        # ── FILTER: Keep only Public/Private Ltd and LLP ─────
                        name_to_check = (actual_name or "").lower()
                        desig_to_check = (desig or "").lower()
                        
                        is_prop = (
                            "proprietor" in desig_to_check or 
                            "proprietorship" in name_to_check or
                            "solo" in name_to_check or
                            "sole" in name_to_check
                        )
                        
                        # Positive list check
                        is_valid_type = (
                            "private limited" in name_to_check or 
                            "public limited" in name_to_check or 
                            "limited" in name_to_check or 
                            "pvt ltd" in name_to_check or
                            "llp" in name_to_check or 
                            "limited liability partnership" in name_to_check
                        )
                        
                        if is_prop and not is_valid_type:
                            logger.info(f"         [FILTER] Discarding {actual_name} as it is identified as a Proprietorship.")
                            target_entry["funds_required"] = False # Mark as not a lead
                            _persist("ENRICH")
                            continue

                        # Update data
                        target_entry.update({
                            "CIN":             cin   or "N/A",
                            "DIN":             din   or "N/A",
                            "Probe42_Director": dname or "N/A",
                            "Designation":     desig or "N/A",
                            "City":            details.get("city", "N/A"),
                        })

                        # ── STEP 3.5: AI Small Group Requirement Analysis ──
                        charges_text = details.get("charges_text")
                        if charges_text:
                            logger.info(f"  [ANALYST] Analyzing small group req from charges...")
                            sg_res = analyze_small_group_from_charges(actual_name, charges_text)
                            target_entry["is_small_group_requirement"] = sg_res.get("is_small_group_req", False)
                            if sg_res.get("is_small_group_req"):
                                logger.info(f"         Small Group Req: YES (Reason: {sg_res.get('reason')})")
                        
                        logger.info(f"         CIN  : {cin}")
                        logger.info(f"         DIN  : {din}")
                        logger.info(f"         Name : {dname}")
                        logger.info(f"         Role : {desig}")

                        # ── STEP 4: Finanvo contact lookup ──────────────
                        if din and din not in ("N/A", None, ""):
                            logger.info(f"  [FINANVO] Fetching contact for DIN: {din} …")
                            f_data = get_director_details(din)

                            if f_data:
                                target_entry.update({
                                    "Mobile_1": f_data.get("Mobile_1", "N/A"),
                                    "Mobile":   f_data.get("Mobile",   "N/A"),
                                    "Email":    f_data.get("Email",    "N/A"),
                                })
                                logger.info(f"         Mobile_1 : {f_data.get('Mobile_1')}")
                                logger.info(f"         Mobile   : {f_data.get('Mobile')}")
                                logger.info(f"         Email    : {f_data.get('Email')}")
                            else:
                                logger.warning(f"         Finanvo returned no data for DIN: {din}")
                        else:
                            logger.warning("         No valid DIN – skipping Finanvo lookup.")
                    else:
                        logger.warning(
                            f"         Probe42 failed: {details.get('error') if details else 'No details returned'}"
                        )

                    # Persist after each company
                    _persist("ENRICH")
                    all_processed = [c for c in state["data"] if "funds_required" in c]
                    save_to_excel(all_processed, "Leads_Partial.xlsx")
                    if db:
                        db.log_step(
                            session_id, "ENRICH",
                            f"Probe42+Finanvo done for {actual_name}",
                            company_id=target_entry.get("_db_id")
                        )

        state["step"] = "LINKEDIN"
        _persist()

    # ══════════════════════════════════════════════════════════════════
    # STEP 5 – LinkedIn & Outreach Generation
    # ══════════════════════════════════════════════════════════════════
    if state["step"] == "LINKEDIN":
        logger.info("─" * 50)
        logger.info("STEP 4 / 5 → LinkedIn Search & Outreach Generation")
        logger.info("─" * 50)

        leads_indices = [
            i for i, c in enumerate(state["data"])
            if c.get("funds_required") is True
        ]

        for i in leads_indices:
            company     = state["data"][i]
            director    = company.get("Probe42_Director")
            company_name = company.get("company_name")

            # Initialize values as N/A (LinkedIn search and message generation are disabled)
            state["data"][i]["Linkedin_URL"] = "N/A"
            state["data"][i]["Linkedin_Message"] = "N/A"
            state["data"][i]["Whatsapp_Message"] = "N/A"

            # if director and director != "N/A":
            #     l_url = company.get("Linkedin_URL")
            #     if not l_url or l_url == "N/A":
            #         city = company.get("City", "N/A")
            #         logger.info(f"  Searching LinkedIn (Robust) for: {director} @ {company_name} (City: {city})…")
            #         
            #         # Robust search tries multiple variations and fallbacks
            #         l_url = search_linkedin_robust(director, company_name, city=city)
            # 
            #         state["data"][i]["Linkedin_URL"] = l_url or "N/A"
            #         if l_url:
            #             logger.info(f"         ★ Found: {l_url}")
            #         else:
            #             logger.warning(f"         × Could not find LinkedIn URL for {director}")
            # 
            #     if not company.get("Linkedin_Message") or company.get("Linkedin_Message") == "N/A":
            #         logger.info(f"  Generating outreach messages for {director}…")
            #         msgs = generate_outreach_messages(
            #             director,
            #             company_name,
            #             company.get("summary", ""),
            #             mobile=company.get("Mobile_1"),
            #         )
            #         state["data"][i].update({
            #             "Linkedin_Message": msgs.get("linkedin_message", "N/A"),
            #             "Whatsapp_Message": msgs.get("whatsapp_message", "N/A"),
            #         })

            _persist("LINKEDIN")
            all_processed = [c for c in state["data"] if "funds_required" in c]
            save_to_excel(all_processed, "Leads_Partial.xlsx")
            if db:
                db.log_step(
                    session_id, "LINKEDIN",
                    f"LinkedIn+outreach done for {company_name}",
                    company_id=company.get("_db_id")
                )

        state["step"] = "COMPLETE"
        _persist()

    # ══════════════════════════════════════════════════════════════════
    # STEP 6 – Final Report
    # ══════════════════════════════════════════════════════════════════
    logger.info("─" * 50)
    logger.info("STEP 6 / 6 → Generating Final Reports")
    logger.info("─" * 50)

    all_analysed  = state["data"]
    final_leads   = [c for c in all_analysed if c.get("funds_required") is True]

    logger.info(f"\n{'='*60}")
    logger.info("  PIPELINE COMPLETE")
    logger.info(f"  Total companies analysed : {len(all_analysed)}")
    logger.info(f"  Qualifying leads         : {len(final_leads)}")
    logger.info(f"{'='*60}")

    if all_analysed:
        # Create sheet name based on the target date (e.g. "April 21")
        current_date_sheet = target_date.strftime("%B %d")
        
        # Save to the Master Consolidated file (Adds/Updates current day's sheet)
        save_to_excel(all_analysed, MASTER_EXCEL_FILE, append=True, sheet_name=current_date_sheet)
        
        # Also maintain the current run's final report
        save_to_excel(all_analysed, "Final_Consolidated_Report.xlsx", append=False)
        
        # Qualifying leads only
        all_processed = [c for c in all_analysed if c.get("funds_required") is True]
        save_to_excel(all_processed, "Leads_Partial.xlsx", append=False)

        # ── Save CSV in required format ──────────────────────────────
        csv_path = os.path.join(DATA_DIR, "daily_leads.csv")
        try:
            save_csv(all_processed, csv_path)
            logger.info(f"[CSV] Saved daily leads → {csv_path}")
        except Exception as e:
            logger.error(f"[CSV] Failed to save CSV: {e}")

        # ── Push to Google Sheets ────────────────────────────────────
        try:
            success = push_to_google_sheets(csv_path)
            if success:
                logger.info("[SHEETS] ✅ Google Sheets updated with today's leads.")
            else:
                logger.warning("[SHEETS] ⚠ Google Sheets update skipped or failed.")
        except Exception as e:
            logger.error(f"[SHEETS] Google Sheets push failed: {e}")
            logger.info("[SHEETS] Pipeline continues — Sheets push is non-blocking.")

        logger.info("\nSummary of Qualifying Leads:")
        for idx, lead in enumerate(final_leads, 1):
            logger.info(
                f"  [{idx}] {lead.get('company_name')} | "
                f"CIN: {lead.get('CIN','N/A')} | "
                f"DIN: {lead.get('DIN','N/A')} | "
                f"Director: {lead.get('Probe42_Director','N/A')} | "
                f"Phone: {lead.get('Mobile_1','N/A')} | "
                f"Email: {lead.get('Email','N/A')}"
            )
    else:
        logger.info("No qualifying leads found today.")

    # Mark session complete in DB
    if db:
        db.mark_session_complete(session_id, len(all_analysed), len(final_leads))
        db.log_step(session_id, "COMPLETE",
                    f"Pipeline complete. {len(all_analysed)} companies, {len(final_leads)} leads.")
        db.close()

    return final_leads


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Credit Intelligence Orchestrator – manual trigger",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main_orchestrator.py                          # Run for today
  python main_orchestrator.py --limit 5               # Process first 5 companies only
  python main_orchestrator.py --date "Feb 20, 2026"  # Run for specific date
  python main_orchestrator.py --date "Feb 20, 2026" --limit 3
""",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Target date in 'MMM DD, YYYY' format (e.g. 'Feb 20, 2026'). Defaults to today.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of companies to process (useful for testing).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=1,
        help="Number of days to look back (default: 1).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of parallel workers (currently placeholder).",
    )
    args = parser.parse_args()
    # Hardcode default to yesterday so it always runs for yesterday by default
    run_date = datetime.now() - timedelta(days=1)

    if args.date:
        try:
            run_date = datetime.strptime(args.date, "%b %d, %Y")
        except ValueError:
            print(
                f"[ERROR] Invalid date format: '{args.date}'. "
                "Use 'MMM DD, YYYY' e.g. 'Feb 23, 2026'",
                file=sys.stderr,
            )
            sys.exit(1)
    elif args.days != 1:
        # Override if user explicitly passed a different --days value
        run_date = datetime.now() - timedelta(days=args.days)

    results = run_orchestrator(target_date=run_date, limit=args.limit)
    print(f"\n[DONE] Pipeline finished. {len(results)} lead(s) saved.")
    print(f"       Files: Final_Consolidated_Report.xlsx, daily_leads.csv")
    print(f"       Google Sheets also updated (if configured).")

# Alias for scheduler compatibility
run_workflow = run_orchestrator
