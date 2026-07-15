import sys
import json
import argparse
import datetime
import time
import re
import random
import logging
import pandas as pd
import urllib.parse
from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

# ── CRISIL Configuration (CRIT-06: removed duplicate) ──────────────────────
CRISIL_HOME_URL = "https://www.crisilratings.com/en/home/our-business/ratings/rating-rationale.html"
CRISIL_API_BASE = "https://www.crisilratings.com/content/crisilratings/en/home/our-business/ratings/rating-rationale/_jcr_content/wrapper_100_par/ratingresultlisting.results.json?cmd=RR"

# ── PROC-01: User-Agent rotation pool ──────────────────────────────────────
_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0",
]


def normalize_text(text):
    if not text:
        return ""
    return re.sub(r'\s+', ' ', text).strip()


def get_target_date_str(date_obj):
    """CRIT-02 FIX: Properly convert datetime → CRISIL date string format."""
    # CRISIL JSON date format: "Feb 19, 2026"
    if isinstance(date_obj, str):
        return date_obj  # already a string
    return date_obj.strftime("%b %d, %Y")


def clean_rationale_text(text):
    """PROC-03: Strip CRISIL boilerplate to reduce token waste (~40-60% savings).
    
    Removes:
    - Media Relations / Contact sections
    - About CRISIL Limited / Ratings Limited
    - CRISIL Privacy Notice
    - DISCLAIMER block
    - Criteria Details Links
    """
    if not text:
        return ""
    
    cutoff_markers = [
        "Media Relations",
        "Analytical Contacts",
        "Customer Service Helpdesk",
        "About Crisil Limited",
        "About Crisil Ratings Limited",
        "CRISIL PRIVACY NOTICE",
        "DISCLAIMER",
        "Criteria Details",
        "Note for Media:",
    ]
    
    # Find the earliest cutoff point
    earliest_cutoff = len(text)
    for marker in cutoff_markers:
        idx = text.find(marker)
        if 0 < idx < earliest_cutoff:
            earliest_cutoff = idx
    
    cleaned = text[:earliest_cutoff].strip()
    
    # Also remove repeated whitespace patterns common in scraped PDFs
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    cleaned = re.sub(r' {3,}', ' ', cleaned)
    
    return cleaned


def _build_api_url(start=0, page_limit=100):
    """PROC-02: Build paginated CRISIL API URL."""
    return f"{CRISIL_API_BASE}&start={start}&limit={page_limit}&filters={{}}"


def scrape_crisil_ratings(target_date=None, limit=None, max_retries=3):
    """Scrape CRISIL ratings for a given date.
    
    Fixes applied:
    - CRIT-02: Proper date string formatting
    - PROC-01: Stealth browser context with randomized UA
    - PROC-02: Pagination to fetch all entries (not just first 100)
    - OPT-02: Retry logic with exponential backoff
    """
    if target_date is None:
        target_date = datetime.datetime.now()
    
    target_date_str = get_target_date_str(target_date)
    logger.info(f"[CRISIL] Target Date: {target_date_str}")
    
    results = []

    for attempt in range(max_retries):
        try:
            results = _scrape_crisil_attempt(target_date, target_date_str, limit)
            break  # success
        except Exception as e:
            wait_time = (2 ** attempt) + random.uniform(0, 1)
            if attempt < max_retries - 1:
                logger.warning(f"[CRISIL] Attempt {attempt+1}/{max_retries} failed: {e}. Retrying in {wait_time:.1f}s...")
                time.sleep(wait_time)
            else:
                logger.error(f"[CRISIL] All {max_retries} attempts failed: {e}")
    
    return results


def _scrape_crisil_attempt(target_date, target_date_str, limit):
    """Single scraping attempt (separated for retry logic)."""
    results = []
    selected_ua = random.choice(_USER_AGENTS)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # PROC-01: Stealth browser context
        context = browser.new_context(
            user_agent=selected_ua,
            viewport={"width": 1920, "height": 1080},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            extra_http_headers={
                "Accept-Language": "en-IN,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        # Mask webdriver detection
        context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        """)
        page = context.new_page()

        try:
            # 1. Navigate to home page to establish session/cookies
            logger.info(f"[CRISIL] Navigating to home page to prime session...")
            page.goto(CRISIL_HOME_URL, timeout=60000)
            page.wait_for_load_state("domcontentloaded")

            # 2. Fetch Data from Internal API (PROC-02: with pagination)
            all_entries = []
            page_start = 0
            page_size = 100
            max_pages = 5  # Fetch up to 500 most recent records to find the target date
            
            for p_idx in range(max_pages):
                api_url = _build_api_url(start=page_start, page_limit=page_size)
                logger.info(f"[CRISIL] Fetching API page {p_idx+1} (start={page_start})...")
                
                api_data = page.evaluate(f'''async () => {{
                    try {{
                        const response = await fetch("{api_url}");
                        return await response.json();
                    }} catch (e) {{
                        return {{ error: e.toString() }};
                    }}
                }}''')

                if not api_data or 'docs' not in api_data:
                    break

                page_docs = api_data.get('docs', [])
                if not page_docs:
                    break
                    
                all_entries.extend(page_docs)
                logger.info(f"[CRISIL] Total entries fetched so far: {len(all_entries)}")
                
                # Check if we've already passed the target date in the results
                # Ratings are sorted by date (newest first)
                last_date_str = page_docs[-1].get('ratingDate')
                try:
                    last_date = datetime.datetime.strptime(last_date_str, "%b %d, %Y").date()
                    target_date_obj = target_date.date() if isinstance(target_date, datetime.datetime) else target_date
                    if last_date < target_date_obj:
                        logger.info(f"[CRISIL] Reached date {last_date_str}, which is earlier than target. Stopping deep search.")
                        break
                except:
                    pass

                page_start += page_size
                time.sleep(0.5)

            if not all_entries:
                logger.warning("[CRISIL] No entries fetched from API.")
                return []

            # 3. Filter by Date (Robust matching)
            filtered_entries = []
            target_date_obj = target_date.date() if isinstance(target_date, datetime.datetime) else target_date
            
            for entry in all_entries:
                raw_date = entry.get('ratingDate')
                try:
                    # Parse API date to compare objects instead of strings
                    entry_date = datetime.datetime.strptime(raw_date, "%b %d, %Y").date()
                    if entry_date == target_date_obj:
                        filtered_entries.append(entry)
                except:
                    # Fallback to string match
                    if raw_date == target_date_str:
                        filtered_entries.append(entry)

            logger.info(f"[CRISIL] Found {len(filtered_entries)} entries matching {target_date_str}")

            for entry in filtered_entries:
                if limit and len(results) >= limit:
                    logger.info(f"[CRISIL] Reached limit of {limit} entries. Stopping.")
                    break
                    
                company_name = entry.get('companyName')
                rating_file_name = entry.get('ratingFileName')
                
                if not rating_file_name:
                    logger.warning(f"[CRISIL] Skipping {company_name}: No ratingFileName found.")
                    continue

                # Construct Rationale URL
                encoded_filename = urllib.parse.quote(rating_file_name)
                rationale_url = f"https://www.crisilratings.com/mnt/winshare/Ratings/RatingList/RatingDocs/{encoded_filename}"
                
                logger.info(f"[CRISIL] Processing: {company_name}...")

                item = {
                    "company_name": company_name,
                    "rating_date": entry.get('ratingDate'),
                    "rationale_title": entry.get('heading'),
                    "url": rationale_url,
                }

                # 4. Visit Rationale Page to get Full Text
                try:
                    logger.info(f"[CRISIL] Fetching rationale for: {company_name}...")
                    
                    # Primary robust method: Same-Origin AJAX fetch to bypass Cloudflare/bot-protections
                    try:
                        html_content = page.evaluate(f'''async () => {{
                            const response = await fetch("{rationale_url}");
                            if (!response.ok) throw new Error("HTTP status " + response.status);
                            return await response.text();
                        }}''')
                        
                        if html_content:
                            from bs4 import BeautifulSoup
                            soup = BeautifulSoup(html_content, "lxml")
                            body_text = soup.get_text()
                            logger.info(f"[CRISIL] Successfully fetched via same-origin AJAX.")
                        else:
                            raise ValueError("Empty HTML content")
                    except Exception as ajax_err:
                        logger.warning(f"[CRISIL] Same-origin AJAX fetch failed: {ajax_err}. Falling back to page navigation...")
                        # Fallback method: direct Playwright page navigation
                        page.goto(rationale_url, timeout=30000)
                        body_text = page.locator("body").inner_text()
                    
                    raw_text = normalize_text(body_text)
                    # PROC-03: Clean boilerplate before storage
                    item['full_text'] = clean_rationale_text(raw_text)
                    
                    results.append(item)
                    logger.info(f"[CRISIL] Rationale parsed: {len(item['full_text'])} characters.")
                    
                    # Respectful delay with jitter
                    time.sleep(0.5 + random.uniform(0, 0.3))

                except Exception as e:
                    logger.warning(f"[CRISIL] Error fetching rationale for {company_name}: {e}")
                    item['error'] = str(e)
                    item['full_text'] = ""
                    results.append(item)

        except Exception as e:
            logger.error(f"[CRISIL] Global Error: {e}")
            raise  # Let retry logic handle it
        finally:
            browser.close()
    
    return results

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape CRISIL Ratings via API")
    parser.add_argument("--date", type=str, help="Date in 'MMM DD, YYYY' format (e.g. 'Feb 20, 2026')")
    parser.add_argument("--output", type=str, default="json", help="Output format: json or excel")
    parser.add_argument("--limit", type=int, help="Limit number of rationales to fetch")
    
    args = parser.parse_args()
    
    if args.date:
        try:
            target_date = datetime.datetime.strptime(args.date, "%b %d, %Y")
        except ValueError:
            print("Invalid date format. Use 'MMM DD, YYYY'", file=sys.stderr)
            sys.exit(1)
    else:
        target_date = datetime.datetime.now()

    data = scrape_crisil_ratings(target_date, limit=args.limit)
    # print("RESULT",data)
    
    # Output to STDOUT for n8n
    # print(json.dumps(data, indent=2))
    
    # Save to file for record
    date_str_file = target_date.strftime("%Y-%m-%d")
    with open(f"crisil_data_{date_str_file}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        
    if args.output == "excel":
        df = pd.DataFrame(data)
        excel_filename = f"crisil_data_{date_str_file}.xlsx"
        df.to_excel(excel_filename, index=False)
        # print(f"Saved data to {excel_filename}", file=sys.stderr)
