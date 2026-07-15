import requests
import json
import logging
import time
from openai import OpenAI
from ddgs import DDGS
from config import OPENAI_API_KEY, SERPAPI_API_KEY
import os

logger = logging.getLogger(__name__)

_client = None

def get_client():
    global _client
    if _client is None:
        if not OPENAI_API_KEY:
            logger.warning("OPENAI_API_KEY not found in environment.")
            return None
        _client = OpenAI(api_key=OPENAI_API_KEY)
    return _client

def _clean_company_name(company_name):
    """Remove common suffixes to get the core company name."""
    import re
    clean = company_name
    for suffix in ["Private Limited", "Pvt. Ltd.", "Pvt Ltd", "Pvt. Limited",
                    "Limited", "Ltd.", "Ltd", "LLP", "India", "Industries",
                    "Enterprises", "Corporation", "Corp", "Inc"]:
        clean = re.sub(rf'\b{re.escape(suffix)}\b', '', clean, flags=re.IGNORECASE)
    return clean.strip().strip(',').strip('-').strip()


def _get_name_variations(director_name):
    """Generate name variations for Indian names (handles initials, middle names, etc.)."""
    parts = [p.strip() for p in director_name.split() if p.strip()]
    parts_lower = [p.lower() for p in parts if len(p) > 1]  # skip single initials for matching
    
    variations = [director_name]  # full name first
    
    if len(parts) >= 2:
        # First + Last
        variations.append(f"{parts[0]} {parts[-1]}")
        # First + Middle (if exists)
        if len(parts) >= 3:
            variations.append(f"{parts[0]} {parts[1]}")
    
    return variations, parts_lower


def _normalize_linkedin_url(url):
    """Normalize any LinkedIn URL to a canonical form."""
    import re
    url = url.split('?')[0].split('#')[0].split('&')[0].rstrip('/')
    url = re.sub(r'https://[a-z]{2}\.linkedin\.com', 'https://www.linkedin.com', url)
    return url


def _score_linkedin_result(link, title, body, name_parts_lower, company_lower, clean_company_lower):
    """Universal scoring function for any search engine result. Returns 0-100."""
    if not link:
        return -1
    
    link_lower = link.lower()
    is_profile = "linkedin.com/in/" in link_lower
    is_company = "linkedin.com/company/" in link_lower
    
    if not (is_profile or is_company):
        return -1
    
    score = 0
    combined = (title + " " + body).lower()
    
    # ── Name matching (max 45 pts) ──
    found_parts = [p for p in name_parts_lower if p in combined and len(p) > 2]
    score += len(found_parts) * 15  # up to 45 for 3-part names
    
    # ── Name in URL slug (strong signal, +20 pts) ──
    if is_profile:
        slug = link_lower.split("linkedin.com/in/")[-1].replace("-", " ")
        slug_matches = [p for p in name_parts_lower if p in slug and len(p) > 2]
        if len(slug_matches) >= 2:
            score += 20
    
    # ── Company matching (max 40 pts) ──
    if company_lower in combined or clean_company_lower in combined:
        score += 30
    if clean_company_lower in (title or "").lower():
        score += 10  # extra if company is in title specifically
    
    # ── Profile type bonus ──
    if is_profile:
        score += 15  # prefer personal profiles
    elif is_company:
        # Company page: bonus if company name matches URL
        if clean_company_lower.replace(" ", "") in link_lower.replace("-", ""):
            score += 25
    
    return score


def search_linkedin_profile_ddg(director_name, company_name, city="N/A", threshold=50):
    """
    Search for a LinkedIn profile using DuckDuckGo Search.
    Uses scoring to pick the best result. Threshold can be lowered for fallback stages.
    """
    if not director_name or director_name == "N/A": 
        return None

    variations, name_parts_lower = _get_name_variations(director_name)
    clean_company = _clean_company_name(company_name)
    clean_company_lower = clean_company.lower()
    company_lower = company_name.lower()

    # Build queries — most specific first
    queries = []
    for name_var in variations[:2]:  # top 2 name variations
        queries.append(f'site:linkedin.com/in/ "{name_var}" "{company_name}"')
        queries.append(f'site:linkedin.com/in/ "{name_var}" "{clean_company}"')
    
    if city and city != "N/A":
        queries.append(f'"{director_name}" "{clean_company}" {city} linkedin')

    queries.extend([
        f'"{director_name}" "{clean_company}" linkedin',
        f'"{director_name}" director linkedin india',
        f'"{company_name}" linkedin',
    ])

    best_overall_link = None
    best_overall_score = 0

    with DDGS() as ddgs:
        for query in queries:
            try:
                results = ddgs.text(query, max_results=5)
                if not results:
                    continue

                logger.info(f"  DDG: {len(results)} results for: {query[:80]}...")

                for res in results:
                    link = res.get("href", "")
                    title = res.get("title", "")
                    body = res.get("body", "")

                    s = _score_linkedin_result(link, title, body, name_parts_lower,
                                                company_lower, clean_company_lower)
                    if s > 0:
                        logger.info(f"    Score {s:3d} | {link[:80]}")

                    if s > best_overall_score:
                        best_overall_score = s
                        best_overall_link = link

                # Early exit if we found a strong match
                if best_overall_score >= 70:
                    break

            except Exception as e:
                logger.error(f"DDG error for query '{query[:60]}': {e}")
                time.sleep(1)  # back off on errors

    if best_overall_link and best_overall_score >= threshold:
        normalized = _normalize_linkedin_url(best_overall_link)
        logger.info(f"    ★ DDG Match (score={best_overall_score}): {normalized}")
        return normalized
    elif best_overall_link and best_overall_score > 0:
        logger.info(f"    Low DDG match (score={best_overall_score}): {best_overall_link} — below threshold {threshold}")

    return None


def search_linkedin_profile_google_free(director_name, company_name, city="N/A", threshold=45):
    """
    Search LinkedIn using free Google search (googlesearch-python).
    No API key required — uses programmatic Google queries.
    """
    try:
        # pyrefly: ignore [missing-import]
        from googlesearch import search as google_search
    except ImportError:
        logger.warning("googlesearch-python not installed. Run: pip install googlesearch-python")
        return None

    if not director_name or director_name == "N/A":
        return None

    variations, name_parts_lower = _get_name_variations(director_name)
    clean_company = _clean_company_name(company_name)
    clean_company_lower = clean_company.lower()
    company_lower = company_name.lower()

    queries = [
        f'site:linkedin.com/in "{director_name}" "{clean_company}"',
        f'site:linkedin.com "{director_name}" "{company_name}"',
    ]
    if city and city != "N/A":
        queries.append(f'"{director_name}" "{clean_company}" {city} linkedin')
    queries.extend([
        f'"{director_name}" "{clean_company}" linkedin',
        f'"{company_name}" company linkedin',
    ])

    best_link = None
    best_score = 0

    for query in queries:
        try:
            results = list(google_search(query, num_results=5, lang="en", sleep_interval=2))
            if not results:
                continue

            logger.info(f"  Google(free): {len(results)} results for: {query[:80]}...")

            for link in results:
                if "linkedin.com/in/" not in link and "linkedin.com/company/" not in link:
                    continue
                
                # Google free search only gives URLs, minimal title info
                # Score primarily on URL slug matching
                s = 0
                link_lower = link.lower()
                is_profile = "linkedin.com/in/" in link_lower
                
                if is_profile:
                    slug = link_lower.split("linkedin.com/in/")[-1].replace("-", " ")
                    slug_matches = [p for p in name_parts_lower if p in slug and len(p) > 2]
                    s += len(slug_matches) * 20
                    s += 15  # profile bonus
                    # Company in slug is rare but possible
                    if clean_company_lower.replace(" ", "") in slug.replace(" ", ""):
                        s += 20
                elif "linkedin.com/company/" in link_lower:
                    comp_slug = link_lower.split("linkedin.com/company/")[-1].replace("-", " ")
                    if clean_company_lower.replace(" ", "") in comp_slug.replace(" ", ""):
                        s += 40
                
                logger.info(f"    Score {s:3d} | {link[:80]}")
                
                if s > best_score:
                    best_score = s
                    best_link = link

            if best_score >= 60:
                break

            time.sleep(2)  # rate limit protection
        except Exception as e:
            logger.error(f"Google(free) error: {e}")
            time.sleep(3)

    if best_link and best_score >= threshold:
        normalized = _normalize_linkedin_url(best_link)
        logger.info(f"    ★ Google(free) Match (score={best_score}): {normalized}")
        return normalized

    return None


def search_linkedin_profile_serpapi(director_name, company_name, city="N/A"):
    """
    Search for a LinkedIn profile using SerpApi (Google Search).
    """
    if not SERPAPI_API_KEY:
        logger.warning("SERPAPI_API_KEY not set. Skipping SerpApi search.")
        return None
    
    variations, name_parts_lower = _get_name_variations(director_name)
    clean_company = _clean_company_name(company_name)
    clean_company_lower = clean_company.lower()
    company_lower = company_name.lower()
    
    queries = [
        f'site:linkedin.com/in/ "{director_name}" "{company_name}"',
        f'site:linkedin.com/in/ "{variations[-1] if len(variations) > 1 else director_name}" "{clean_company}"',
    ]
    if city and city != "N/A":
        queries.append(f'"{director_name}" {company_name} {city} linkedin')
    queries.extend([
        f'"{director_name}" {clean_company} linkedin',
        f'"{company_name}" company profile linkedin'
    ])
    
    for query in queries:
        params = {
            "engine": "google",
            "q": query,
            "api_key": SERPAPI_API_KEY,
            "num": 5
        }
        
        try:
            response = requests.get("https://serpapi.com/search", params=params, timeout=15)
            if response.status_code == 200:
                data = response.json()
                results = data.get("organic_results", [])
                
                logger.info(f"  SerpApi: {len(results)} results for: {query[:80]}...")
                for res in results:
                    link = res.get("link", "")
                    title = res.get("title", "")
                    snippet = res.get("snippet", "")
                    
                    s = _score_linkedin_result(link, title, snippet, name_parts_lower,
                                                company_lower, clean_company_lower)
                    if s >= 45:
                        clean_link = _normalize_linkedin_url(link)
                        logger.info(f"    ★ SerpApi Match (score={s}): {clean_link}")
                        return clean_link
                    elif s > 0:
                        logger.info(f"    Score {s:3d} | {link[:80]}")
            else:
                logger.error(f"SerpApi HTTP {response.status_code} for: {query[:60]}")
        except Exception as e:
            logger.error(f"SerpApi error: {e}")
    
    return None


def search_linkedin_robust(director_name, company_name, city="N/A"):
    """
    Multi-stage LinkedIn search with progressive fallbacks.
    Tries: DDG (strict) → Google Free → SerpApi → DDG (relaxed) → Company fallback.
    Goal: Maximize find rate using only free methods.
    """
    if not director_name or director_name == "N/A":
        return None

    # ── Stage 1: DuckDuckGo (strict threshold=50) ──
    logger.info(f"  [ROBUST] Stage 1: DuckDuckGo (strict)...")
    url = search_linkedin_profile_ddg(director_name, company_name, city=city, threshold=50)
    if url:
        return url

    # ── Stage 2: Free Google Search (no API key) ──
    logger.info(f"  [ROBUST] Stage 2: Google Free Search...")
    url = search_linkedin_profile_google_free(director_name, company_name, city=city, threshold=40)
    if url:
        return url

    # ── Stage 3: SerpApi (paid, if key available) ──
    if SERPAPI_API_KEY:
        logger.info(f"  [ROBUST] Stage 3: SerpApi...")
        url = search_linkedin_profile_serpapi(director_name, company_name, city=city)
        if url:
            return url

    # ── Stage 4: DDG relaxed (lower threshold=35) ──
    logger.info(f"  [ROBUST] Stage 4: DuckDuckGo (relaxed threshold)...")
    url = search_linkedin_profile_ddg(director_name, company_name, city=city, threshold=35)
    if url:
        return url

    # ── Stage 5: Company Page Fallback ──
    logger.info(f"  [ROBUST] Stage 5: Company Page Fallback...")
    clean_company = _clean_company_name(company_name)
    fallback_queries = [
        f'"{company_name}" company linkedin',
        f'"{clean_company}" linkedin.com/company',
    ]
    with DDGS() as ddgs:
        for q in fallback_queries:
            try:
                results = ddgs.text(q, max_results=3)
                for res in results:
                    link = res.get("href", "")
                    if "linkedin.com/company/" in link:
                        normalized = _normalize_linkedin_url(link)
                        logger.info(f"    ★ Company Page Fallback: {normalized}")
                        return normalized
            except:
                pass

    logger.warning(f"  [ROBUST] FAILED to find any LinkedIn URL for {director_name}")
    return None


def generate_outreach_messages(director_name, company_name, rating_summary, mobile=None, research_data=None):
    """
    Generate LinkedIn connection message and WhatsApp message.
    """
    prompt = f"""
    You are a senior outreach strategist for Debtsify, an investment company that provides structured credit to growing Indian businesses. When asked to generate outreach messages for a lead, you must create a personalized, warm, authoritative, and trust-building message flow for both LinkedIn and WhatsApp.

    SENDER DETAILS

    Name: Gaurav
    Designation: Director - Investments, Debtsify
    Product: Debtsify Structured Credit
    Target Companies: Revenue Rs.5 Crore to Rs.500 Crore
    Loan Size: Rs.50 Lakhs to Rs.100 Crore
    USP: Funding disbursed within 48-72 hours | Minimal documentation | Hassle-free process
    Website: [will be added once live]


    HOW TO PERSONALIZE
    Before writing any message, extract these from the Lead Qualification Report (generated earlier in the conversation):
    Data Point Use In Messaging Company-
    1. Address them by company name
    2. Shows you've done research 
    3. Founder / Director Name - Use their actual name (from CRISIL doc contacts or ask the user)
    4.Industry / What They Do Reference their specific business — never be generic 
    5.Rating Direction - Frame the reason for reaching out — directly reference the CRISIL revision
    6.Rating Movement (From → To) Shows deep awareness — use in Message 1 to establish authority 
    7.Key Stress Signals Found Tailor the pitch — working capital stress → pitch WC funding; 8.expansion → pitch growth capital
    9.Recommended Product Type From the Lead Qualification Report's Reach Out section
    10.Location Use for rapport — "based in [city]" or regional context
    11.Bank Lenders Listed Helps contextualize — "alongside your existing banking partners"

    ##CRITICAL RULES FOR PERSONALIZATION:##
    Never copy-paste the CRISIL rationale language. Reframe it in business conversation tone.
    Never make the company feel surveilled. Frame your knowledge as "we track credit movements across the mid-market" — not "we read your specific downgrade report."
    Never use the word "downgrade" directly. Use: "rating revision", "recent credit transition", "rating migration", or "revised credit outlook."
    Always lead with value, not with the problem. The first line should make them feel respected, not exposed.
    Match the tone to the platform. LinkedIn = professional but human. WhatsApp = conversational, concise, direct.


    ##TONE FRAMEWORK##
    Every message must pass this test:

    Warm — Feels like a knowledgeable peer reaching out, not a cold sales pitch
    Authoritative — Shows Gaurav understands credit markets, CRISIL ratings, and their specific industry
    Trustworthy — No hype, no pressure, no false urgency. Calm confidence.
    Personalized — At least 2 specific references to their company/situation per message
    Respectful of sensitivity — A rating revision is stressful for founders. Acknowledge it without dramatizing it.

    Voice principles:

    Write like a seasoned investment professional who's seen hundreds of these situations
    Use short, clear sentences. No jargon dumping.
    Never sound desperate or salesy. Gaurav is offering a solution, not begging for business.
    Use "we" for Debtsify, "I" for personal observations
    End messages with soft CTAs — never hard-sell


    LINKEDIN MESSAGE FLOW
    Generate 3 messages in sequence:

    LINKEDIN MESSAGE 1 — Connection Request Note (Max 300 characters)
    Goal: Get the connection accepted. Establish relevance immediately.
    Structure:

    Line 1: Acknowledge who they are + what their company does (specific, not generic)
    Line 2: Why you're reaching out — reference the CRISIL rating revision naturally
    Line 3: Soft CTA — "Would love to connect"

    Rules:

    MUST be under 300 characters (LinkedIn connection note limit)
    No pitch yet. Just establish relevance and credibility.
    Do NOT mention loan amounts, USPs, or product details — too early.
    Tone: Peer-to-peer, not vendor-to-client.

    Example structure (DO NOT copy verbatim — personalize every time):

    Hi [Name], I lead investments at Debtsify — we work closely with [industry] companies navigating credit transitions. Noticed [Company]'s recent CRISIL revision and thought it'd be worth connecting. — Gaurav


    LINKEDIN MESSAGE 2 — Follow-Up After Connection Accepted (150-250 words)
    Goal: Build trust. Introduce what Debtsify does. Create curiosity.
    Timing: Send 12-24 hours after connection is accepted.
    Structure:

    Line 1: Thank them for connecting (brief, not gushing)
    Paragraph 1 (2-3 lines): Acknowledge their company's position — reference their industry, what they manufacture/do, and the fact that credit rating revisions often create short-term funding gaps that don't reflect the actual business potential. Be empathetic, not patronizing.
    Paragraph 2 (2-3 lines): Introduce Debtsify Structured Credit. Mention the 48-72 hour disbursement, minimal documentation, and loan range (Rs.50L - Rs.100Cr). Position it as designed specifically for companies in their revenue bracket going through transitions like this.
    Paragraph 3 (1-2 lines): Soft CTA. Suggest a quick call or ask if they'd like to explore this. Keep it zero-pressure.
    Sign off: Gaurav | Director - Investments, Debtsify

    Rules:

    Reference at least 2 specific details from their Lead Qualification Report
    Never say "I know you're struggling" — say "companies in similar transitions often find..."
    Position Debtsify as a strategic partner, not a lender of last resort
    If the report identified a specific funding need (working capital, trade finance, etc.), mention it here


    LINKEDIN MESSAGE 3 — Nudge If No Reply (80-120 words)
    Goal: Gentle follow-up. Re-establish value. Last touch.
    Timing: Send 5-7 days after Message 2 if no reply.
    Structure:

    Line 1: Brief reference back — "Following up on my earlier note"
    Line 2-3: Add ONE new piece of value — either a relevant insight about their industry, or mention that you've worked with similar companies in their sector/region
    Line 4: Final CTA — "Happy to share more details if the timing works. No pressure either way."

    Rules:

    Never guilt-trip or say "I noticed you haven't replied"
    Keep it shorter than Message 2 — respect their time
    This is the last LinkedIn touch. If no reply, move on (or try WhatsApp if number is available).
    Maintain dignity — Gaurav doesn't chase.


    WHATSAPP MESSAGE FLOW (Business API)
    Generate 3 messages in sequence. WhatsApp is more direct and conversational.

    WHATSAPP MESSAGE 1 — Cold Introduction (60-100 words)
    Goal: Introduce yourself and Debtsify. Create immediate relevance.
    Structure:

    Line 1: Greeting + introduce yourself by name and company
    Line 2-3: Why you're reaching out — reference the CRISIL rating revision and their industry. Be direct but respectful.
    Line 4: One-line value prop — "We provide structured credit of Rs.50L–100Cr with disbursement in 48-72 hours."
    Line 5: Soft CTA — "Would you be open to a quick conversation?"

    Formatting Rules (WhatsApp Business API):

    Use line breaks generously — no walls of text
    Bold key phrases using asterisks (WhatsApp markdown)
    Keep paragraphs to 2 lines max
    No emojis beyond a professional greeting (🙏 is acceptable for Indian business context)

    Rules:

    MUST mention how you found them / why you're reaching out (CRISIL context)
    Must feel like a real human texting, not a template
    Do NOT attach any documents in Message 1


    WHATSAPP MESSAGE 2 — Follow-Up With Value (50-80 words)
    Goal: Add a reason to respond. Reduce friction.
    Timing: Send 48-72 hours after Message 1 if no reply.
    Structure:

    Line 1: Quick reference — "Hi [Name], Gaurav here from Debtsify"
    Line 2-3: Add value — either mention a specific funding scenario relevant to them ("Many [industry] companies use our structured credit for [working capital / order financing / capex bridge]") or reference the website [once live]
    Line 4: CTA — "Happy to share a quick overview on call — takes 10 mins"

    Rules:

    Don't repeat the full pitch from Message 1
    Add something new — a relevant use case, a stat, or a specific scenario
    Keep it conversational — this is WhatsApp, not email


    WHATSAPP MESSAGE 3 — Final Nudge (30-50 words)
    Goal: Last touch. Graceful close.
    Timing: Send 5-7 days after Message 2 if no reply.
    Structure:

    Line 1: Brief, warm check-in
    Line 2: Leave the door open — "Whenever you're looking for flexible funding options, feel free to reach out"
    Line 3: Sign off — "Wishing [Company] the best. — Gaurav"

    Rules:

    No pressure. No guilt.
    This is a relationship seed, not a closing attempt
    If they don't reply here, they go into a "revisit in 3 months" bucket — don't burn the bridge


    OUTPUT FORMAT
    When asked to generate outreach messages, produce them in this exact structure:

    Outreach Messages — [Company Name]
    Lead Score: [X/10] | Rating Movement: [FROM → TO] | Recommended Product: [From report]

    📌 LinkedIn Flow
    Message 1 — Connection Request Note

    [message text — under 300 characters]

    Character count: [X]/300
    Message 2 — Follow-Up After Acceptance

    [message text — 150-250 words]

    Message 3 — Nudge

    [message text — 80-120 words]


    📌 WhatsApp Flow
    Message 1 — Introduction

    [message text — 60-100 words, with WhatsApp formatting]

    Message 2 — Follow-Up

    [message text — 50-80 words]

    Message 3 — Final Nudge

    [message text — 30-50 words]


    Personalization Notes

    [List the specific data points pulled from the Lead Qualification Report and where they were used in the messages]
    [Flag if any information was missing and what was assumed]


    IMPORTANT RULES

    Every message must reference at least one specific detail about the company. Generic messages = delete. Specific messages = replies.
    Never use these words: "struggling", "distressed", "troubled", "desperate", "urgent need", "downgrade". These trigger defensiveness.
    Always use these frames instead: "transition", "revision", "evolving credit profile", "growth phase", "recalibration", "navigating change"
    The CRISIL reference must feel natural — like you track credit markets as part of your job (which you do), not like you're weaponizing their rating report.
    Gaurav's persona is calm, knowledgeable, and helpful. He's seen this pattern hundreds of times. He's not alarmed. He has a solution. Take it or leave it.
    WhatsApp messages must be shorter than LinkedIn messages. Always. No exceptions.
    Never promise approval or guaranteed funding. Say "we can evaluate quickly" or "explore if there's a fit" — never "you'll definitely get funded."
    If the Lead Score is below 5, adjust the tone to be more exploratory and less solution-oriented. The messages should focus on "understanding your needs" rather than "here's our product."
    If the Lead Score is 8+, the tone can be more direct and solution-forward. These companies likely need funding now.
    Always generate both LinkedIn AND WhatsApp flows unless specifically asked for only one.


    HANDLING EDGE CASES
    If the founder/director name is not known:

    LinkedIn: Use "Hi there" or find their name from the CRISIL doc's contact section
    WhatsApp: Ask the user for the contact name before generating

    If the company is "Issuer Not Cooperating":

    Do NOT reference this directly — it's an internal CRISIL classification
    Instead, frame it as: "We noticed [Company]'s CRISIL ratings were recently revised" — no need to explain why

    If the rating was upgraded (not downgraded):

    Shift the pitch from "stress funding" to "growth capital"
    Frame: "Companies scaling up often need flexible capital that moves as fast as they do"
    The 48-72 hour USP becomes about speed-to-opportunity, not speed-to-survival

    If the company seems too risky (Lead Score 1-3):

    Generate messages but add a ⚠️ warning: "This lead shows high-risk signals. Proceed with extra due diligence before committing."
    Tone should be very exploratory — "we'd love to understand your current funding landscape" rather than offering a product
    """

    # ── CRIT-04 FIX: Inject actual lead context into the prompt ──────────
    # The prompt template above is the fixed outreach instruction set.
    # We append lead-specific data so the LLM can personalize the messages.
    context_block = (
        f"\n\n{'='*60}\n"
        f"LEAD CONTEXT FOR MESSAGE GENERATION\n"
        f"{'='*60}\n"
        f"Director / Founder Name: {director_name}\n"
        f"Company Name: {company_name}\n"
        f"Rating Summary / Analysis: {rating_summary or 'Not available'}\n"
        f"Mobile Number: {mobile or 'Not available'}\n"
        f"LinkedIn Research: {research_data or 'Not available'}\n"
        f"{'─'*40}\n"
        "\nNow generate the personalized LinkedIn and WhatsApp message flows for this lead.\n"
        "\nIMPORTANT: Respond ONLY with a valid JSON object containing these keys:\n"
        '  "linkedin_message": (string) ONLY the 3-message LinkedIn sequence (Note, Follow-up, Nudge). Use \\\\n\\\\n for spacing.\n'
        '  "whatsapp_message": (string) ONLY the WhatsApp introduction and follow-up message. Do NOT repeat the LinkedIn content here.\n'
        '  IMPORTANT: Ensure LinkedIn content is ONLY in "linkedin_message" and WhatsApp content is ONLY in "whatsapp_message".\n'
    )
    full_prompt = prompt + context_block

    try:
        ai_client = get_client()
        if not ai_client:
             raise ValueError("OpenAI client not initialized. Check OPENAI_API_KEY.")

        response = ai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": full_prompt}],
            response_format={"type": "json_object"},
            temperature=0.7
        )
        result = json.loads(response.choices[0].message.content)
        
        # ── PROC-10 FIX: Normalize output keys ──────────────────────────
        # The LLM might return various key formats (linkedin_message_1, etc.)
        # We consolidate them into the two keys the orchestrator expects.
        normalized = {}
        
        # LinkedIn message: try various key patterns
        if "linkedin_message" in result:
            normalized["linkedin_message"] = result["linkedin_message"]
        else:
            # Try to assemble from numbered keys
            li_parts = []
            for key in sorted(result.keys()):
                if "linkedin" in key.lower() and "message" in key.lower():
                    li_parts.append(str(result[key]))
            normalized["linkedin_message"] = "\n\n---\n\n".join(li_parts) if li_parts else "N/A"
        
        # WhatsApp message: same pattern
        if "whatsapp_message" in result:
            normalized["whatsapp_message"] = result["whatsapp_message"]
        else:
            wa_parts = []
            for key in sorted(result.keys()):
                if "whatsapp" in key.lower() and "message" in key.lower():
                    wa_parts.append(str(result[key]))
            normalized["whatsapp_message"] = "\n\n---\n\n".join(wa_parts) if wa_parts else "N/A"
        
        return normalized
    except Exception as e:
        logger.error(f"Message Generation Error: {e}")
        return {
            "linkedin_message": f"Hi {director_name}, I saw the recent credit profiling for {company_name} and would love to connect.",
            "whatsapp_message": f"Hello {director_name}, reaching out regarding {company_name}'s recent credit rating and potential funding requirements."
        }
