import json
import logging
import sys
import os
import re
import time
from datetime import datetime
from playwright.sync_api import sync_playwright

# Try to import config, handle case where it might be in different location
try:
    import config
except ImportError:
    # If config not in path, try adding current directory
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import config

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

def normalize(s):
    """Normalize company names for comparison (removes punctuation, suffixes)"""
    if not s: return ""
    s = s.lower()
    s = s.replace(' and ', ' & ')
    s = re.sub(r'[^a-zA-Z0-9]', '', s)
    suffixes = [
        'privatelimited', 'pvtltd', 'pvtlimited', 'limited', 'ltd', 'pvt',
        'partnership', 'proprietorship', 'llp', 'opc'
    ]
    changed = True
    while changed:
        changed = False
        for suffix in suffixes:
            if s.endswith(suffix):
                s = s[:-len(suffix)]
                changed = True
                break
    return s.strip()


STOP_WORDS = {"the", "and", "of", "in", "a", "an", "for", "to", "is", "at",
              "on", "by", "with", "from", "as", "or", "be", "it", "its"}

def word_overlap_score(name_a: str, name_b: str) -> float:
    """
    Returns the fraction of significant words in name_a that also appear in name_b.
    Used for fuzzy name matching between CRISIL company names and Probe42 results.
    e.g. 'Balaji Overseas - Haryana' vs 'Balaji Overseas' → 2/2 key words match → 1.0
    """
    def significant_words(s):
        words = re.sub(r'[^a-zA-Z0-9 ]', ' ', s.lower()).split()
        return {w for w in words if len(w) > 2 and w not in STOP_WORDS}

    words_a = significant_words(name_a)
    words_b = significant_words(name_b)
    if not words_a:
        return 0.0
    match_count = len(words_a & words_b)
    return match_count / len(words_a)


def names_are_compatible(target: str, found: str, threshold: float = 0.5) -> bool:
    """
    Returns True if the names are considered a compatible match.
    Uses bidirectional word-overlap: checks both directions and takes the max.
    A threshold of 0.5 means at least half the significant words must overlap.
    Examples that now correctly PASS:
      - 'Balaji Overseas - Haryana' vs 'Balaji Overseas'   → overlap=1.0  ✓
      - 'Borra Kranthi Kumar'        vs 'Borra Kranthi Kumar' → 1.0         ✓
      - 'Naman SS Private Limited'   vs 'Naman SS'           → 0.67         ✓
    Examples that still correctly FAIL:
      - 'ABC Corp'                   vs 'XYZ Holdings'        → 0.0          ✗
    """
    if not target or not found or found in ("N/A", "na", ""):
        return False
    score_fwd = word_overlap_score(target, found)
    score_rev = word_overlap_score(found, target)
    best = max(score_fwd, score_rev)
    logger.info(f"Name overlap score: target='{target}' found='{found}' best={best:.2f}")
    return best >= threshold

def wait_for_loader(page, timeout=30000):
    """Waits for the Angular loader overlay to disappear"""
    try:
        # Give a small 300ms cushion for loader to mount in Angular
        page.wait_for_timeout(300)
        loader_selector = ".loader-screen"
        # Wait up to 3 seconds for the loader to appear/attach
        try:
            page.wait_for_selector(loader_selector, state="attached", timeout=3000)
            logger.info("Loader visible, waiting for it to disappear...")
            page.wait_for_selector(loader_selector, state="hidden", timeout=timeout)
            page.wait_for_timeout(500) # Give extra stability moment
        except:
            pass
    except Exception as e:
        logger.debug(f"Error in wait_for_loader: {e}")

def login(page):
    """Logs into Probe42 using credentials from config.py"""
    logger.info("Navigating to Probe42...")
    try:
        # Navigate to the base URL
        page.goto(config.PROBE42_BASE_URL, wait_until="networkidle", timeout=60000)
        
        # Check for loader
        wait_for_loader(page)

        # If redirected to dashboard, we are already logged in
        if "/dashboard" in page.url or "/postlogin" in page.url:
            logger.info("Already logged in.")
            return True
            
        # Ensure we are on the login view
        if "/login" not in page.url and not page.locator('input[type="email"]').is_visible():
             logger.info("Redirecting to login page...")
             page.goto(f"{config.PROBE42_BASE_URL}#/login", wait_until="networkidle")
             wait_for_loader(page)

        logger.info("Waiting for login fields...")
        email_selector = 'input[type="email"]'
        password_selector = 'input[type="password"]'
        
        page.wait_for_selector(email_selector, timeout=30000)
        logger.info("Entering credentials...")
        
        page.fill(email_selector, config.PROBE42_USERNAME)
        page.fill(password_selector, config.PROBE42_PASSWORD)
        
        login_button = page.locator('button:has-text("Sign in"), .probe-blue-btn').first
        page.wait_for_timeout(1000)
        
        logger.info("Clicking Sign in button...")
        login_button.click(force=True)
        
        # Wait for dashboard or post-login page
        page.wait_for_url("**/postlogin/**", timeout=45000)
        wait_for_loader(page)
        logger.info("Login successful.")
        return True
    except Exception as e:
        logger.error(f"Login failed: {e}")
        page.screenshot(path="login_error_trace.png")
        return False

def search_company(page, query):
    """Searches for a company and navigates to its details page.
    Supports Searching by Company Name or CIN/DIN.
    """
    logger.info(f"Searching for: {query}")
    
    # Check if query is a CIN or DIN (100% precision handle)
    is_cin = bool(re.search(r'([LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6})', query))
    is_llp = bool(re.search(r'([A-Z]{2}[A-Z]-[0-9]{4})', query))
    is_din = bool(re.match(r'^\d{8}$', query))
    
    using_id = is_cin or is_llp or is_din
    if using_id:
        logger.info(f"Search query identified as {'CIN/LLP' if not is_din else 'DIN'}: {query}")
    
    def perform_search(query):
        try:
            logger.info(f"Navigating to Search tab for query: {query}")
            page.goto(f"{config.PROBE42_BASE_URL}#/postlogin/home/search/discover", wait_until="networkidle")
            wait_for_loader(page)
                
            search_input_loc = page.locator('input[autocomplete="keyword"]').first
            search_input_loc.wait_for(state="visible", timeout=20000)
            search_input_loc.click(force=True)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            search_input_loc.fill(query)
            
            # Click the Search button
            wait_for_loader(page) # Final check before click
            logger.info("Clicking the Search button...")
            search_button = page.locator('button:has-text("Search"), .btn-success:has-text("Search"), .search_button').first
            
            # Ensure the button is enabled and not covered
            search_button.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(500)
            search_button.click(force=True)
            
            # Wait for search execution
            page.wait_for_timeout(1000)
            wait_for_loader(page)
            
            # Check if we were redirected directly
            if page.locator(".identifiredContainer").is_visible() or "/profile/" in page.url or "/company/" in page.url:
                logger.info("Directly redirected to profile page")
                return True

            # Give a moment for result elements to appear
            try:
                page.wait_for_selector(".autocomplete-list li, .search_hint li, .probe-table, .no-records, a.probe-color, .identifiredContainer", timeout=10000)
            except:
                pass
            
            # 1. Try to find the best match in the results table first (higher precision)
            try:
                if page.locator('.no-records').is_visible():
                    logger.warning("No records found in table.")
                else:
                    links = page.locator('a.probe-color').all()
                    if links:
                        # Find the best match among all links
                        best_match = None
                        best_score = -1
                        
                        for link in links:
                            link_text = link.inner_text().strip()
                            if not link_text: continue
                            
                            score = word_overlap_score(query, link_text)
                            score_rev = word_overlap_score(link_text, query)
                            current_score = max(score, score_rev)
                            
                            if current_score > best_score:
                                best_score = current_score
                                best_match = link
                        
                        if best_match and best_score >= 0.6: # High confidence threshold for automatic click
                            match_text = best_match.inner_text()
                            logger.info(f"Top match found in table: '{match_text}' (Score: {best_score:.2f})")
                            
                            wait_for_loader(page)
                            best_match.click(force=True)
                            
                            page.wait_for_timeout(1000)
                            wait_for_loader(page)
                            try:
                                page.wait_for_selector(".identifiredContainer", timeout=25000)
                                return True
                            except:
                                if "/profile/" in page.url or "/company/" in page.url: return True
            except Exception as e:
                logger.warning(f"Table search matching failed: {e}")

            # 2. Try autocomplete as fallback
            try:
                results = page.locator(".autocomplete-list li, .search_hint li").all()
                if results:
                    best_res = None
                    best_res_score = -1
                    
                    for res in results:
                        text = res.inner_text().strip()
                        if not text: continue
                        
                        current_score = max(word_overlap_score(query, text), word_overlap_score(text, query))
                        if current_score > best_res_score:
                            best_res_score = current_score
                            best_res = res
                            
                    if best_res and best_res_score >= 0.6:
                        logger.info(f"Top match in autocomplete: '{best_res.inner_text()}' (Score: {best_res_score:.2f})")
                        wait_for_loader(page)
                        best_res.click(force=True)
                        
                        page.wait_for_timeout(1000)
                        wait_for_loader(page)
                        try:
                            page.wait_for_selector(".identifiredContainer", timeout=25000)
                            return True
                        except:
                            if "/profile/" in page.url or "/company/" in page.url: return True
            except Exception:
                pass

            # Final check of URL/Elements
            if "/profile/" in page.url or "/company/" in page.url or page.locator(".identifiredContainer").is_visible():
                return True
                
            return False
        except Exception as e:
            logger.error(f"Search attempt failed: {e}")
            return False

    if perform_search(query):
        # Record if this was a high-confidence ID search
        if using_id:
            page.evaluate("window.__probe42_id_search = true")
        return True
        
    if using_id:
        logger.warning(f"ID-based search failed for {query}. Falling back to name if possible.")
        return False

    company_name = query
        
    # Retries for better coverage
    # 1. Broaden if has dash
    if " - " in company_name:
        broader_name = company_name.split(" - ")[0].strip()
        logger.info(f"Retrying with broader name: {broader_name}")
        if perform_search(broader_name): return True
    
    # 2. Simple names (remove special chars)
    simple_name = re.sub(r'[^a-zA-Z0-9 ]', ' ', company_name).strip()
    if simple_name != company_name:
        logger.info(f"Retrying with simplified name: {simple_name}")
        if perform_search(simple_name): return True
        
    # 3. First two or three words (significant part of name)
    words = company_name.split()
    if len(words) > 2:
        core_name = " ".join(words[:3]) if len(words) >= 3 else " ".join(words[:2])
        logger.info(f"Retrying with core name words: {core_name}")
        if perform_search(core_name): return True

    return False

def extract_basic_details(page):
    """Extracts ID (CIN/GSTIN) and Company Name from the profile page"""
    logger.info("Extracting IDs and Company Name...")
    try:
        # Wait for either identifier container or main header
        try:
            page.wait_for_selector(".identifiredContainer, h1, .text-bold, h4.probe-color", timeout=15000)
            wait_for_loader(page)
        except:
            logger.warning("Timed out waiting for profile element")

        # Give dynamic content a moment to settle
        page.wait_for_timeout(2000)
        body_text = page.inner_text("body")
        
        legal_name = "N/A"
        trade_name = "N/A"
        id_val = "N/A"
        
        # 1. Try to find name in standard headers
        name_selectors = [
            '.identifiredContainer .pull-left.text-bold',
            'h1.probe-color',
            '.identifiredContainer div.text-bold',
            'h4.probe-color',
            'h1'
        ]
        
        for sel in name_selectors:
            loc = page.locator(sel).first
            if loc.is_visible():
                text = loc.inner_text().strip()
                if text and len(text) > 3 and "search" not in text.lower():
                    legal_name = text
                    break
        
        # 2. Try to find labels in body text
        import re
        legal_match = re.search(r'Legal Name:\s*([^\n\t]+)', body_text)
        if legal_match:
            legal_name = legal_match.group(1).strip()
            
        trade_match = re.search(r'Trade name:\s*([^\n\t]+)', body_text)
        if trade_match:
            trade_name = trade_match.group(1).strip()
            
        gst_match = re.search(r'GSTIN:\s*([A-Z0-9]{15})', body_text)
        if gst_match:
            id_val = gst_match.group(1).strip()
            
        if id_val == "N/A":
            cin_match = re.search(r'([LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6})', body_text)
            if cin_match:
                id_val = cin_match.group(1)
            else:
                llp_match = re.search(r'([A-Z]{2}[A-Z]-[0-9]{4})', body_text)
                if llp_match:
                    id_val = llp_match.group(1)

        # 3. Extract Address/City for LinkedIn Anchoring
        city = "N/A"
        address_match = re.search(r'Registered Address:\s*([^\n\t]+)', body_text, re.IGNORECASE)
        if address_match:
            address = address_match.group(1).strip()
            # Try to extract city (usually matches PIN code or after a comma near the end)
            city_match = re.search(r'([A-Za-z\s]+)\s+\d{6}', address)
            if city_match:
                city = city_match.group(1).strip().split(',')[-1].strip()
        
        # Cleanup
        if legal_name != "N/A":
            legal_name = legal_name.split('?')[0].strip()
        
        logger.info(f"Extracted: Name={legal_name}, Trade={trade_name}, ID={id_val}, City={city}")
        return {
            "legal_name": legal_name,
            "trade_name": trade_name,
            "id_val": id_val,
            "city": city
        }
    except Exception as e:
        logger.error(f"Basic details extraction failed: {e}")
        return {"legal_name": "N/A", "trade_name": "N/A", "id_val": "N/A", "city": "N/A"}

def get_oldest_director(page):
    """Navigates to Director/Partner tab and finds the oldest active"""
    logger.info("Navigating to Management tab...")
    try:
        # Try various tab names
        tabs = ["Director", "Partner", "Management", "Proprietor", "Member", "Promoter"]
        tab_clicked = False
        
        # Wait for any of the common tab selector containers to appear
        try:
            page.wait_for_selector('.subtabWrapper td, table.subtabs td, ul.nav-tabs li a, .tab-content ~ ul li a', timeout=5000)
        except Exception:
            pass
        
        # Find all clickable tab elements
        tab_locators = page.locator('.subtabWrapper td, table.subtabs td, ul.nav-tabs li a, .tab-content ~ ul li a')
        tab_elements = tab_locators.all()
        
        for tab_name in tabs:
            for tab_loc in tab_elements:
                text = tab_loc.inner_text().strip()
                if tab_name.lower() in text.lower():
                    logger.info(f"Clicking {text} tab")
                    wait_for_loader(page)
                    tab_loc.click(force=True)
                    page.wait_for_timeout(1000)
                    wait_for_loader(page)
                    tab_clicked = True
                    break
            if tab_clicked: break
        
        if not tab_clicked:
            company_url = page.url
            if "/profile/" in company_url or "/company/" in company_url:
                director_url = re.sub(r'/[^/#?]+$', '/director', company_url)
                logger.info(f"Direct tab click failed. Constructing and navigating directly to director URL: {director_url}")
                page.goto(director_url, wait_until="domcontentloaded", timeout=25000)
                wait_for_loader(page)
                page.wait_for_timeout(1000)
                tab_clicked = True
            else:
                logger.warning("Could not find Director/Partner tab anchor and not on a profile page. Trying direct URL ending...")

        wait_for_loader(page)
        page.wait_for_timeout(2000)
        
        # Look for table - use more generic selector
        try:
            page.wait_for_selector('table tbody tr', timeout=10000)
        except Exception:
            logger.warning("No data rows appeared in management table.")
            return None

        # Extract headers and data specifically from the director table
        tables = page.locator('table').all()
        target_table = None
        header_texts = []
        
        for t in tables:
            # Check if this table has director-related headers
            ths = t.locator('th').all()
            headers = [th.inner_text().lower().strip() for th in ths]
            if any(h for h in headers if "din" in h or "director" in h or "designation" in h or "appointment" in h):
                target_table = t
                header_texts = headers
                logger.info(f"Identified Management Table with headers: {header_texts}")
                break
        
        if not target_table:
            # Fallback to the first table if no matching headers found
            if tables:
                target_table = tables[0]
                ths = target_table.locator('th').all()
                header_texts = [th.inner_text().lower().strip() for th in ths]
                logger.warning(f"Could not find exact management headers. Falling back to first table with headers: {header_texts}")
            else:
                logger.warning("No tables found on the page.")
                return None

        # Extract data rows specifically from our target_table
        rows = target_table.locator('tr').all()
        data_rows = []
        for row in rows:
            # Skip header row (has 'th' elements)
            if row.locator('th').count() > 0:
                continue
            tds = row.locator('td').all()
            if len(tds) >= 3:
                data_rows.append(tds)

        if not header_texts:
             # Try to find header by looking at first data row's sibling if possible, 
             # or just guess based on content
             header_texts = ["name", "din", "designation", "appointment"] # fallback
             
        logger.info(f"Table headers: {header_texts}")
        
        idx_name = -1; idx_id = -1; idx_desig = -1; idx_oad = -1; idx_cess = -1
        
        for i, h in enumerate(header_texts):
            if "name" in h: idx_name = i
            elif "din" in h or "pan" in h or "id" in h: idx_id = i
            elif "designation" in h or "desig" in h: idx_desig = i
            elif "appointment" in h or "from" in h or "since" in h or "doj" in h: idx_oad = i
            elif "cessation" in h or "to" in h: idx_cess = i
            
        # Refined guessing
        if idx_name == -1: idx_name = 0
        if idx_id == -1: idx_id = 1
        if idx_desig == -1: idx_desig = 2 if len(header_texts) > 2 else 1
        if idx_oad == -1: 
             for i, h in enumerate(header_texts):
                  if "date" in h: idx_oad = i; break
             if idx_oad == -1: idx_oad = 3 if len(header_texts) > 3 else 2

        active_members = []
        for cells in data_rows:
            if len(cells) <= max(idx_name, idx_id): continue
                
            name = cells[idx_name].inner_text().strip()
            id_val = cells[idx_id].inner_text().strip()
            # Remote split in case of multiple IDs
            id_val = id_val.split('\n')[0].strip()
            
            designation = cells[idx_desig].inner_text().strip() if idx_desig < len(cells) else "Director"
            oad_str = cells[idx_oad].inner_text().strip() if idx_oad < len(cells) else ""
            
            is_active = True
            if idx_cess != -1 and idx_cess < len(cells):
                cess_val = cells[idx_cess].inner_text().strip().lower()
                if cess_val and cess_val not in ["-", "null", "n/a", "active", "present", ""]:
                    is_active = False
            
            if is_active and name:
                try:
                    clean_oad = oad_str.split('\n')[0].strip()
                    oad_date = datetime(2000, 1, 1) # Fallback very old
                    if clean_oad and clean_oad.lower() not in ["present", "null", "n/a", "-"]:
                        for fmt in ["%d %b, %Y", "%b %d, %Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"]:
                            try:
                                oad_date = datetime.strptime(clean_oad, fmt)
                                break
                            except: continue
                    
                    active_members.append({
                        "name": name, "din": id_val, "designation": designation, "oad": oad_date
                    })
                except Exception: continue
        
        if not active_members: return None
        active_members.sort(key=lambda x: x["oad"])
        return active_members[0]
    except Exception as e:
        logger.error(f"Management extraction failed: {e}")
        return None

def extract_charges_summary(page):
    """Navigates to the Charges tab and extracts a summary text for the AI Analyst"""
    logger.info("Extracting Charges summary...")
    try:
        tab_clicked = False
        
        # Wait for any of the common tab selector containers to appear
        try:
            page.wait_for_selector('.subtabWrapper td, table.subtabs td, ul.nav-tabs li a, .tab-content ~ ul li a', timeout=5000)
        except Exception:
            pass
            
        tab_locators = page.locator('.subtabWrapper td, table.subtabs td, ul.nav-tabs li a, .tab-content ~ ul li a')
        for loc in tab_locators.all():
            text = loc.inner_text().strip()
            if text and ("Charge" in text or "Borrowing" in text or "Financial" in text):
                logger.info(f"Clicking {text} tab")
                wait_for_loader(page)
                loc.click(force=True)
                page.wait_for_timeout(1000)
                wait_for_loader(page)
                tab_clicked = True
                break
        
        if not tab_clicked:
            company_url = page.url
            if "/profile/" in company_url or "/company/" in company_url:
                charges_url = re.sub(r'/[^/#?]+$', '/charges', company_url)
                logger.info(f"Direct tab click failed. Constructing and navigating directly to charges URL: {charges_url}")
                page.goto(charges_url, wait_until="domcontentloaded", timeout=25000)
                wait_for_loader(page)
                page.wait_for_timeout(1000)
                tab_clicked = True
        
        page.wait_for_timeout(2000)
        
        try:
            page.wait_for_selector('table', timeout=10000)
            table_text = page.locator('table').first.inner_text()
            # Return up to 1500 characters of the table to not overwhelm the LLM context
            return table_text[:1500]
        except Exception:
            logger.warning("No charges data found.")
            return "No charges data found."
            
    except Exception as e:
        logger.error(f"Charges extraction failed: {e}")
        return "Failed to extract charges due to error."


def scrape_probe42_single(page, target_company):
    """
    Scrape Probe42 for a single company.
    Returns dict with: company_name, director_name, designation, cin, din.
    Uses word-overlap name matching so regional suffixes (e.g. '- Haryana')
    and legal-vs-trade name differences don't cause false rejections.
    """
    # ── Handle Composite Search Keys ──────────────────────────────────
    target_name = target_company
    extracted_cin = None
    if "|" in target_company:
        parts = target_company.split("|")
        target_name = parts[0]
        extracted_cin = parts[1]
    
    output = {
        "company_name": target_name,
        "director_name": None,
        "designation": None,
        "cin": None,
        "din": None,
        "charges_text": None
    }

    try:
        # Prioritize searching by CIN if available
        search_term = extracted_cin if extracted_cin else target_name
        if extracted_cin:
            logger.info(f"Composite search triggered: Searching by CIN {extracted_cin} for {target_name}")
        
        found = search_company(page, search_term)
        if not found:
            logger.warning(f"Company not found on Probe42: {search_term}")
            return output

        # Extract what Probe42 shows on the profile page
        details_map = extract_basic_details(page)
        legal_name = details_map.get("legal_name", "N/A")
        trade_name = details_map.get("trade_name", "N/A")
        id_val     = details_map.get("id_val", "N/A")
        city       = details_map.get("city", "N/A")
        
        logger.info(f"Probe42 returned – Legal: '{legal_name}' | Trade: '{trade_name}' | ID: '{id_val}' | City: '{city}'")

        # ── Name Resolution ────────────────────────────────────────────
        # Priority: legal_name > trade_name (legal_name is the registered name).
        if legal_name and legal_name != "N/A":
            found_name = legal_name
        elif trade_name and trade_name != "N/A":
            found_name = trade_name
        else:
            found_name = target_name  # nothing to compare; keep target

        # ── Word-Overlap Cross-Verification ────────────────────────────
        # We accept the page if ≥50% of the significant words overlap.
        # EXEMPTION: If we searched by CIN, we trust the result even if the name is different.
        is_id_search = page.evaluate("window.__probe42_id_search || false")
        
        if is_id_search:
            logger.info(f"Found via ID search. Bypassing strict name matching. (Sought: '{target_name}', Found: '{found_name}')")
            compatible = True
        else:
            compatible = names_are_compatible(target_name, found_name, threshold=0.5)

        if not compatible:
            # Last-chance rescue: try with just the first 2-3 significant words
            target_words = [w for w in target_name.split() if len(w) > 2]
            short_target = " ".join(target_words[:3])
            compatible = names_are_compatible(short_target, found_name, threshold=0.5)
            if compatible:
                logger.info(f"Accepted via short-name rescue: '{short_target}' ↔ '{found_name}'")
            else:
                logger.warning(
                    f"Name mismatch – sought: '{target_name}', found: '{found_name}'. "
                    f"Skipping to avoid wrong data."
                )
                return output

        # ── Data Extraction ────────────────────────────────────────────
        output["company_name"] = found_name
        output["cin"] = id_val
        output["city"] = city

        oldest = get_oldest_director(page)
        if oldest:
            output["director_name"] = oldest["name"]
            output["din"] = oldest["din"]
            output["designation"] = oldest["designation"]
        else:
            # Fallback for proprietorships: legal_name IS the owner
            if legal_name and legal_name != "N/A":
                output["director_name"] = legal_name
                output["designation"] = "Proprietor"

        # ── Extract charges for 'small group' AI analysis ─────────────
        output["charges_text"] = extract_charges_summary(page)

        return output

    except Exception as e:
        logger.error(f"Scraping error for {target_company}: {e}")
        return {"error": str(e)}


def enrich_companies_generator(company_names):
    """Generator for orchestrator to enrich multiple companies in one session.
    
    Includes session-alive check: if Probe42 redirects to login between
    companies (session timeout), we re-authenticate automatically.
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1280, 'height': 720})
        page = context.new_page()
        
        try:
            if login(page):
                for name in company_names:
                    # ── Session-alive guard ──────────────────────────
                    # PROC-07 FIX: Improved detection of expired sessions
                    try:
                        current_url = page.url.lower()
                        # Redirection to login or being on a non-postlogin/profile page usually means expired session
                        is_expired = (
                            "/login" in current_url or 
                            "/unauthorized" in current_url or
                            ("/postlogin" not in current_url and "/profile" not in current_url and "/company" not in current_url)
                        )
                        
                        if is_expired:
                            logger.warning(f"Probe42 session expired (URL: {current_url}). Re-authenticating...")
                            if not login(page):
                                logger.error("Re-login failed. Skipping remaining companies.")
                                break
                    except Exception as e:
                        logger.warning(f"Session check warning: {e}")
                    # ────────────────────────────────────────────────

                    # Clean actual name for the orchestrator mapping (remove CIN part)
                    clean_name = name.split("|")[0]
                    details = scrape_probe42_single(page, name)
                    yield {"company_name": clean_name, "details": details}
        except Exception as e:
            logger.error(f"Generator error: {e}")
        finally:
            browser.close()

def scrape_probe42_logic(target_company):
    """Main function for CLI/Single run"""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1280, 'height': 720})
        page = context.new_page()
        result = None
        try:
            if login(page):
                result = scrape_probe42_single(page, target_company)
        finally:
            browser.close()
        return result

if __name__ == "__main__":
    test_name = "Bhoomi Natural Products and Exports Private Limited"
    if len(sys.argv) > 1:
        test_name = " ".join(sys.argv[1:])
    result = scrape_probe42_logic(test_name)
    print(json.dumps(result, indent=4))
