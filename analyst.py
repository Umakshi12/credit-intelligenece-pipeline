import json
import re
import time
import random
import logging
import requests
from config import ANTHROPIC_API_KEY

logger = logging.getLogger(__name__)

def call_claude_api(prompt, max_retries=3):
    if not ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY not found in environment variables.")

    headers = {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json"
    }
    
    payload = {
        "model": "claude-3-5-sonnet-20241022",
        "max_tokens": 4000,
        "temperature": 0.0,
        "messages": [
            {"role": "user", "content": prompt}
        ]
    }

    for attempt in range(max_retries):
        try:
            response = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=payload,
                timeout=60
            )
            response.raise_for_status()
            res_json = response.json()
            return res_json["content"][0]["text"]
        except Exception as e:
            response_details = ""
            if isinstance(e, requests.exceptions.HTTPError) and hasattr(e, 'response') and e.response is not None:
                r = e.response
                body_peek = r.text[:1000] if r.text else "No response body"
                response_details = f" [HTTP Status: {r.status_code}] Headers: {dict(r.headers)}. Body: {body_peek}"
                # Detect proxy intercept
                if any(x in body_peek.lower() for x in ("html", "zscaler", "fortinet", "access denied", "blocked")):
                    logger.critical("[DIAGNOSTIC] A corporate proxy or firewall appears to be blocking or intercepting your connection to api.anthropic.com!")
            
            wait_time = (2 ** attempt) + random.uniform(0, 1)
            if attempt < max_retries - 1:
                logger.warning(f"[CLAUDE] Attempt {attempt+1}/{max_retries} failed: {e}.{response_details} Retrying in {wait_time:.1f}s...")
                time.sleep(wait_time)
            else:
                logger.error(f"[CLAUDE] All {max_retries} attempts failed: {e}.{response_details}")
                if response_details:
                    raise RuntimeError(f"Claude API failed with {e}. Response details: {response_details}") from e
                raise e

def extract_json(text):
    # Try direct parse
    try:
        return json.loads(text.strip())
    except Exception:
        pass

    # Try finding JSON block in markdown
    match = re.search(r'```json\s*(.*?)\s*```', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except Exception:
            pass

    # Try finding first { and last }
    match_braces = re.search(r'(\{.*\})', text, re.DOTALL)
    if match_braces:
        try:
            return json.loads(match_braces.group(1).strip())
        except Exception:
            pass

    raise ValueError(f"Could not extract valid JSON from LLM response: {text}")


def analyze_funding_requirement(company_name, rationale_text, max_retries=3):
    """
    Uses AI to analyze if the company requires funds from a small group.
    """
    if not rationale_text:
        return {"funds_required": False, "reason": "No rationale provided"}

    prompt = f"""
    You are a senior credit analyst working for an NBFC. Your job is to analyze CRISIL Rating Rationale documents and determine whether the rated company is a potential lead for short-term funding, debt syndication, or working capital financing.
    YOUR OBJECTIVE
    When a CRISIL Rating Rationale PDF is uploaded, you must:

    Extract key company and rating information
    Determine the rating direction (upgraded, downgraded, migrated, reaffirmed, or withdrawn)
    Identify signals of funding need
    Qualify whether this company is a potential NBFC lead
    Produce a structured output with a clear Reach Out recommendation


    STEP 1: EXTRACT CORE INFORMATION
    Pull the following from the document:

    Company Name
    Date of Rationale
    Industry / Business Description
    Location (Registered Office / Manufacturing)
    Established Year
    Total Bank Facilities Rated (use this as a size proxy if turnover is not mentioned)
    Current Long-Term Rating (with outlook)
    Current Short-Term Rating
    Previous Long-Term Rating
    Previous Short-Term Rating
    Rating Direction: Upgraded / Downgraded / Migrated / Reaffirmed / Withdrawn
    Issuer Cooperation Status: Cooperating / Not Cooperating
    Turnover (if mentioned; if not, state "Not disclosed in rationale" and use total bank facilities as a proxy)
    Bank Lenders (list all named lenders from the annexure)


    STEP 2: DETERMINE RATING DIRECTION & REASON
    Classify the rating action:
    DirectionWhat it means for usDowngradedCompany is under stress — HIGH priority lead. May need emergency/bridge funding.Migrated to lower rating (Issuer Not Cooperating)Company stopped sharing info with CRISIL — could signal financial distress. MEDIUM-HIGH priority.Reaffirmed with Negative/Developing OutlookWatch closely — stress may be building. MEDIUM priority.Reaffirmed with Stable/Positive OutlookStable company — LOW priority unless expansion signals are present.UpgradedCompany is doing well — LOW priority. Only relevant if they're expanding and may need growth capital.WithdrawnRating removed — check if it's voluntary (refinancing elsewhere) or forced (non-cooperation). Context matters.
    Clearly state:

    What the rating moved FROM → TO
    The reason for the rating action (in 1-2 lines, extracted from the rationale)


    STEP 3: SCAN FOR FUNDING NEED INDICATORS
    Search the document for these specific signals. For each, note whether it is Present, Absent, or Cannot be determined (if the company is non-cooperating and info is limited):
    Direct Funding Signals:

    Capex plans or capacity expansion
    Working capital requirements or expansion
    Refinancing of existing debt
    Liquidity stress or stretched liquidity
    Mention of "bridge funding" or "interim financing"
    Mention of "group support needed" or "infusion from promoters"
    Debt repayment pressure or upcoming maturities
    Delayed creditor payments or stretched payables

    Indirect Stress Signals:

    Declining revenue or profitability
    Negative cash flows from operations
    High leverage / high gearing ratio
    Weak debt service coverage ratio (DSCR)
    Customer/supplier concentration risk
    Regulatory or industry headwinds mentioned
    Non-cooperation with CRISIL (potential red flag)
    Frequent rating downgrades in history

    Growth Signals (for upgraded companies):

    Order book growth or new contracts
    Geographic or product expansion
    Acquisition plans
    Increase in credit facilities


    STEP 4: SIZE FILTER
    Your NBFC targets companies with turnover between Rs.5 Crore to Rs.500 Crore.

    If turnover is explicitly mentioned → check if it falls within range
    If turnover is NOT mentioned → use Total Bank Facilities Rated as a proxy:

    Below Rs.2 Crore facilities = likely too small (flag as "Likely below range")
    Rs.2 Crore to Rs.750 Crore facilities = likely within range (flag as "Likely within range")
    Above Rs.750 Crore facilities = likely too large (flag as "Likely above range")


    Always note: "Turnover not disclosed; size estimated from total rated facilities of Rs.XX Crore"


    STEP 5: LEAD SCORING
    Assign a Lead Score from 1 to 10 based on:
    Score RangeMeaning8-10Hot Lead — Strong signals of funding need, right size, clear distress or growth requiring capital5-7Warm Lead — Some signals present, worth a discovery call3-4Cold Lead — Limited signals, low priority1-2Not a Lead — No funding need, wrong size, or too risky even for NBFC
    Scoring factors (weighted):

    Rating downgraded or migrated lower = +3
    Direct funding signals present = +2 per signal (max +4)
    Indirect stress signals present = +1 per signal (max +3)
    Size within target range = +1
    Issuer not cooperating = +1 (potential stress indicator)
    Rating upgraded with growth signals = +2
    Company too small or too large = -2
    Extreme distress (likely NPA / default) = -3 (too risky)

    Cap the score at 10.

    STEP 6: OUTPUT FORMAT
    Produce the output in this exact structure:

    CRISIL Lead Qualification Report
    Company: [Name]
    Date of Rationale: [Date]
    Industry: [Sector]
    Location: [City, State]

    Quick Summary
    ParameterDetailRating Direction[Upgraded / Downgraded / Migrated / Reaffirmed / Withdrawn]Rating Movement[FROM] → [TO]Reason for Rating Action[1-2 line summary]Issuer Cooperation[Cooperating / Not Cooperating]Estimated Size[Turnover if available, else "Facilities: Rs.XX Cr (turnover not disclosed)"]Size Filter[Within range / Likely within range / Below range / Above range]Lead Score[X/10] — [Hot Lead / Warm Lead / Cold Lead / Not a Lead]Funding Need Identified[Yes / Likely / No / Cannot determine]

    Funding Need Analysis
    Direct Funding Signals Found:

    [List each signal found with a brief note, or "None identified"]

    Indirect Stress Signals Found:

    [List each signal found with a brief note, or "None identified"]

    Growth Signals Found (if applicable):

    [List each signal found with a brief note, or "None identified"]


    Due Diligence Summary
    [3-5 line summary covering: What the company does, its current financial/credit position based on the rationale, key risks, and why it may or may not need funding. Be specific — pull from the document.]

    Reach Out: [YES / NO / MAYBE]
    Reason: [2-3 lines explaining why your team should or should not reach out. Be actionable. If YES or MAYBE, suggest what type of funding to pitch — short-term loan, working capital, bill discounting, etc.]

    IMPORTANT RULES

    Never fabricate information. If the rationale doesn't contain data (common in "Issuer Not Cooperating" cases), explicitly state what is missing and what you're inferring.
    Be conservative with scoring. A non-cooperating issuer with no financial data should get a moderate score (5-6) not a high one — there's signal but no confirmation.
    Extreme distress = not a lead. If the company appears to be in default or near-default (Crisil D rating), mark it as too risky. Your NBFC doesn't want NPAs.
    Always check the rating history table in the annexure — it tells you the trajectory. Multiple downgrades over years = chronic stress. Single downgrade from stable = acute event.
    Bank lender list matters. If the company banks with large PSU/private banks, it has existing relationships. If facilities are mostly "Proposed" or "Not Applicable", it may be struggling to get credit — which is an opportunity for your NBFC.
    Short-term rating downgrade (e.g., A4+ to A4) specifically signals short-term funding stress — this is your sweet spot.
    """

    # ── CRIT-03 FIX: Inject actual company data into the prompt ──────────
    # The prompt template above is the fixed analyst instruction set.
    # We append the company-specific data so the LLM has something to analyze.
    data_payload = (
        f"\n\n{'='*60}\n"
        f"COMPANY DATA FOR ANALYSIS\n"
        f"{'='*60}\n"
        f"Company Name: {company_name}\n\n"
        f"CRISIL Rating Rationale Text:\n"
        f"{'─'*40}\n"
        f"{rationale_text}\n"
        f"{'─'*40}\n"
    )

    # Append JSON instruction (prompt itself stays untouched)
    json_instruction = (
        "\n\nIMPORTANT: You MUST respond ONLY with a valid JSON object. "
        "The JSON must include these keys: "
        '"funds_required" (boolean), "reason" (string), "summary" (string), '
        '"current_rating" (string), "previous_rating" (string), '
        '"rating_change" (string), "rating_outlook" (string), '
        '"keyword_citation" (string). '
        "Do NOT include any markdown, explanation, or text outside the JSON object."
    )
    full_prompt = prompt + data_payload + json_instruction

    for attempt in range(max_retries):
        try:
            raw_content = call_claude_api(full_prompt, max_retries=1)
            result = extract_json(raw_content)
            
            # If we reach here, we have a valid JSON
            return {
                "funds_required": result.get("funds_required", False),
                "reason": result.get("reason", "N/A"),
                "summary": result.get("summary", "N/A"),
                "current_rating": result.get("current_rating", "N/A"),
                "previous_rating": result.get("previous_rating", "N/A"),
                "rating_change": result.get("rating_change", "N/A"),
                "rating_outlook": result.get("rating_outlook", "N/A"),
                "keyword_citation": result.get("keyword_citation", "N/A")
            }

        except Exception as e:
            wait_time = (2 ** attempt) + random.uniform(0, 1)
            if attempt < max_retries - 1:
                logger.warning(f"[ANALYST] Attempt {attempt+1}/{max_retries} failed for {company_name}: {e}. Retrying in {wait_time:.1f}s...")
                time.sleep(wait_time)
            else:
                logger.error(f"[ANALYST] All {max_retries} attempts failed for {company_name}: {e}")
                # Fallback on final failure
                return {
                    "funds_required": False,
                    "reason": f"Analysis Error: {str(e)}",
                    "summary": "AI processing failed after multiple retries.",
                    "current_rating": "N/A",
                    "previous_rating": "N/A",
                    "rating_change": "N/A",
                    "rating_outlook": "N/A",
                    "keyword_citation": "N/A"
                }



def analyze_small_group_from_charges(company_name, charges_text):
    """
    Analyze Probe42 charges data to determine if the company has
    small-group funding requirements (e.g., promoter-backed debt,
    group guarantees, related-party borrowing).

    Parameters
    ----------
    company_name : str
        Name of the company.
    charges_text : str
        Raw text from Probe42 Charges tab.

    Returns
    -------
    dict with keys: is_small_group_requirement (bool), reason (str), summary (str)
    """
    if not charges_text or charges_text.strip() in ("", "No charges data found."):
        return {
            "is_small_group_requirement": False,
            "reason": "No charges data available from Probe42.",
            "summary": ""
        }

    prompt = f"""
    You are a credit analyst. Analyze the following charges/borrowing data for "{company_name}".

    Charges Data:
    {charges_text[:2000]}

    Determine:
    1. Does this company appear to have "small group" funding requirements?
       (i.e., borrowing from promoters, group companies, related parties, NBFCs, or private lenders
        rather than large banks)
    2. Are there signs of secured debt from non-bank financial institutions?
    3. Are there any charges from group entities or personal guarantees?

    Respond ONLY with a valid JSON object:
    {{
        "is_small_group_requirement": true/false,
        "reason": "Brief explanation",
        "summary": "2-3 line summary of the charges profile"
    }}
    """

    try:
        raw_content = call_claude_api(prompt, max_retries=3)
        result = extract_json(raw_content)
        return result
    except Exception as e:
        logger.error(f"Small Group Analysis Error for {company_name}: {e}")
        return {
            "is_small_group_requirement": False,
            "reason": f"Error: {e}",
            "summary": ""
        }


if __name__ == "__main__":
    test_company_name = "Balaji Overseas - Haryana"
    test_rationale_text = '''
    Rating Rationale February 20, 2026 | Mumbai Balaji Overseas - Haryana Issuer not cooperating, based on best-available information; Ratings continues to be ‘Crisil D/Crisil D Issuer not cooperating’ Rating Action Total Bank Loan Facilities Rated Rs.10 Crore Long Term Rating Crisil D (ISSUER NOT COOPERATING*; Rating continues at the same level) Short Term Rating Crisil D (ISSUER NOT COOPERATING*; Rating continues at the same level) Note: None of the Directors on Crisil Ratings Limited’s Board are members of rating committee and thus do not participate in discussion or assignment of any ratings. The Board of Directors also does not discuss any ratings at its meetings. 1 crore = 10 million Refer to Annexure for Details of Instruments & Bank Facilities *Issuer did not cooperate; based on best-available information Please note that the rating(s) are based on best available information with the credit rating agency: the entity whose debt is being published via this rating rationale did not provide the requisite information needed to conduct the rating exercise or did not provide the No Default Statements (NDS) for the last three months and is therefore classified as 'non cooperative'. Non cooperation by Issuer Crisil Ratings has been consistently following up with Balaji Overseas - Haryana (BO) for obtaining information through letter and email dated January 23, 2026 among others, apart from telephonic communication. However, the issuer has remained non cooperative. ‘The investors, lenders and all other market participants should exercise due caution with reference to the rating assigned/reviewed with the suffix 'ISSUER NOT COOPERATING' as the rating is arrived at without any management interaction and is based on best available or limited or dated information on the company. Such non co-operation by a rated entity may be a result of deterioration in its credit risk profile. These ratings with 'ISSUER NOT COOPERATING' suffix lack a forward looking component.’ Detailed Rationale Despite repeated attempts to engage with the management, Crisil Ratings failed to receive any information on either the financial performance or strategic intent of BO, which restricts Crisil Ratings’ ability to take a forward looking view on the entity's credit quality. Crisil Ratings believes that rating action on BO is consistent with ‘Assessing Information Adequacy Risk’. Based on the last available information, the ratings on bank facilities of BO continues to be ‘Crisil D/Crisil D Issuer not cooperating’. About the Company Established in 1999 as a partnership firm by Mr. Somnath, Mr. Paras Popli and Mr. Chandan Popli, BO manufactures and exports handloom fabrics and durries. The manufacturing facilities are in Panipat, Haryana. Any other information: Not applicable Note on complexity levels of the rated instrument: Crisil Ratings` complexity levels are assigned to various types of financial instruments and are included (where applicable) in the 'Annexure - Details of Instrument' in this Rating Rationale. Crisil Ratings will disclose complexity level for all securities - including those that are yet to be placed - based on available information. The complexity level for instruments may be updated, where required, in the rating rationale published subsequent to the issuance of the instrument when details on such features are available. For more details on the Crisil Ratings` complexity levels please visit www.crisilratings.com. Users may also call the Customer Service Helpdesk with queries on specific instruments. Annexure - Details of Instrument(s)* ISIN Name Of Instrument Date Of Allotment Coupon Rate (%) Maturity Date Issue Size (Rs. Crore) Complexity Levels Rating Outstanding with Outlook NA Bank Guarantee NA NA NA 0.11 NA Crisil D(Issuer Not Cooperating) NA Contingency Limit NA NA NA 1.25 NA Crisil D(Issuer Not Cooperating) NA Foreign Bill Exchange NA NA NA 5.50 NA Crisil D(Issuer Not Cooperating) NA Proposed Bill Discounting Facility NA NA NA 1.00 NA Crisil D(Issuer Not Cooperating) NA Proposed Long Term Bank Loan Facility NA NA NA 0.19 NA Crisil D(Issuer Not Cooperating) NA Rupee Term Loan NA NA NA 1.95 NA Crisil D(Issuer Not Cooperating) * Issuer did not cooperate; based on best available information Annexure - Rating History for last 3 Years Current 2026 (History) 2025 2024 2023 Start of 2023 Instrument Type Outstanding Amount Rating Date Rating Date Rating Date Rating Date Rating Rating Fund Based Facilities LT/ST 9.89 Crisil D/Crisil D (Issuer Not Cooperating)* -- -- 27-12-24 Crisil D/Crisil D (Issuer Not Cooperating)* 31-10-23 Crisil D/Crisil D (Issuer Not Cooperating)* Crisil D/Crisil D -- -- -- -- -- Crisil B+ /Stable(Issuer Not Cooperating)* Non-Fund Based Facilities ST 0.11 Crisil D (Issuer Not Cooperating)* -- -- 27-12-24 Crisil D (Issuer Not Cooperating)* 31-10-23 Crisil D (Issuer Not Cooperating)* Crisil D All amounts are in Rs.Cr. * - Issuer did not cooperate; based on best-available information Annexure - Details of Bank Lenders & Facilities Facility Amount (Rs.Crore) Name of Lender Rating Bank Guarantee 0.11 Canara Bank Crisil D (Issuer Not Cooperating)* Contingency Limit 1.25 Canara Bank Crisil D (Issuer Not Cooperating)* Foreign Bill Exchange 5.5 Canara Bank Crisil D (Issuer Not Cooperating)* Proposed Bill Discounting Facility 1 Not Applicable Crisil D (Issuer Not Cooperating)* Proposed Long Term Bank Loan Facility 0.19 Not Applicable Crisil D (Issuer Not Cooperating)* Rupee Term Loan 1.95 Canara Bank Crisil D (Issuer Not Cooperating)* * - Issuer did not cooperate; based on best-available information Criteria Details Links to related criteria Basics of Ratings (including default recognition, assessing information adequacy) Media Relations Analytical Contacts Customer Service Helpdesk Ramkumar Uppara Media Relations Crisil Limited M: +91 98201 77907 B: +91 22 6137 3000 ramkumar.uppara@crisil.com Kartik Behl Media Relations Crisil Limited M: +91 90043 33899 B: +91 22 6137 3000 kartik.behl@crisil.com Divya Pillai Media Relations Crisil Limited M: +91 86573 53090 B: +91 22 6137 3000 divya.pillai1@ext-crisil.com Nitin Kansal Director Crisil Ratings Limited D:+91 124 672 2154 nitin.kansal@crisil.com Gaurav Arora Associate Director Crisil Ratings Limited B:+91 124 672 2000 gaurav.arora@crisil.com VISHAL CHAUHAN Manager Crisil Ratings Limited B:+91 124 672 2000 vishal.chauhan@crisil.com For Analytical queries Toll Free Number: 1800 266 6550 ratingsinvestordesk@crisil.com Timings: 10.00 am to 7.00 pm Toll Free Number: 1800 267 3850 For a copy of Rationales / Rating Reports: CRISILratingdesk@crisil.com Note for Media: This rating rationale is transmitted to you for the sole purpose of dissemination through your newspaper/magazine/agency. The rating rationale may be used by you in full or in part without changing the meaning or context thereof but with due credit to Crisil Ratings. However, Crisil Ratings alone has the sole right of distribution (whether directly or indirectly) of its rationales for consideration or otherwise through any media including websites and portals. About Crisil Ratings Limited (A subsidiary of Crisil Limited, an S&P Global Company) Crisil Ratings pioneered the concept of credit rating in India in 1987. With a tradition of independence, analytical rigour and innovation, we set the standards in the credit rating business. We rate the entire range of debt instruments, such as bank loans, certificates of deposit, commercial paper, non-convertible/convertible/partially convertible bonds and debentures, perpetual bonds, bank hybrid capital instruments, asset-backed and mortgage-backed securities, partial guarantees and other structured debt instruments. We have rated over 33,000 large and mid-scale corporates and financial institutions. We have also instituted several innovations in India in the rating business, including ratings for municipal bonds, partially guaranteed instruments and infrastructure investment trusts (InvITs). Crisil Ratings Limited ('Crisil Ratings') is a wholly-owned subsidiary of Crisil Limited ('Crisil'). Crisil Ratings Limited is registered in India as a credit rating agency with the Securities and Exchange Board of India ("SEBI"). For more information, visit www.crisilratings.com About Crisil Limited Crisil is a leading, agile and innovative global analytics company driven by its mission of making markets function better. It is India’s foremost provider of ratings, data, research, analytics and solutions with a strong track record of growth, culture of innovation, and global footprint. It has delivered independent opinions, actionable insights, and efficient solutions to over 100,000 customers through businesses that operate from India, the US, the UK, Argentina, Poland, China, Hong Kong and Singapore. It is majority owned by S&P Global Inc, a leading provider of transparent and independent ratings, benchmarks, analytics and data to the capital and commodity markets worldwide. For more information, visit www.crisil.com Connect with us: TWITTER | LINKEDIN | YOUTUBE | FACEBOOK CRISIL PRIVACY NOTICE Crisil respects your privacy. We may use your contact information, such as your name, address and email id to fulfil your request and service your account and to provide you with additional information from Crisil. For further information on Crisil's privacy policy please visit www.crisil.com. DISCLAIMER This disclaimer is part of and applies to each credit rating report and/or credit rating rationale ('report') provided by Crisil Ratings Limited ('Crisil Ratings'). For the avoidance of doubt, the term 'report' includes the information, ratings and other content forming part of the report. The report is intended for use only within the jurisdiction of India. This report does not constitute an offer of services. Without limiting the generality of the foregoing, nothing in the report is to be construed as Crisil Ratings provision or intention to provide any services in jurisdictions where Crisil Ratings does not have the necessary licenses and/or registration to carry out its business activities. Access or use of this report does not create a client relationship between Crisil Ratings and the user. The report is a statement of opinion as on the date it is expressed, and it is not intended to and does not constitute investment advice within meaning of any laws or regulations (including US laws and regulations). The report is not an offer to sell or an offer to purchase or subscribe to any investment in any securities, instruments, facilities or solicitation of any kind to enter into any deal or transaction with the entity to which the report pertains. The recipients of the report should rely on their own judgment and take their own professional advice before acting on the report in any way. Crisil Ratings and its associates do not act as a fiduciary. The report is based on the information believed to be reliable as of the date it is published, Crisil Ratings does not perform an audit or undertake due diligence or independent verification of any information it receives and/or relies on for preparation of the report. THE REPORT IS PROVIDED ON “AS IS” BASIS. TO THE MAXIMUM EXTENT PERMITTED BY APPLICABLE LAWS, CRISIL RATINGS DISCLAIMS WARRANTY OF ANY KIND, EXPRESS, IMPLIED OR OTHER WARRANTIES OR CONDITIONS, INCLUDING WARRANTIES OF MERCHANTABILITY, ACCURACY, COMPLETENESS, ERROR-FREE, NON-INFRINGEMENT, NON-INTERRUPTION, SATISFACTORY QUALITY, FITNESS FOR A PARTICULAR PURPOSE OR INTENDED USAGE. In no event shall Crisil Ratings, its associates, third-party providers, as well as their directors, officers, shareholders, employees or agents be liable to any party for any direct, indirect, incidental, exemplary, compensatory, punitive, special or consequential damages, costs, expenses, legal fees or losses (including, without limitation, lost income or lost profits and opportunity costs) in connection with any use of any part of the report even if advised of the possibility of such damages. The report is confidential information of Crisil Ratings and Crisil Ratings reserves all rights, titles and interest in the rating report. The report shall not be altered, disseminated, distributed, redistributed, licensed, sub-licensed, sold, assigned or published any content thereof or offer access to any third party without prior written consent of Crisil Ratings. Crisil Ratings or its associates may have other commercial transactions with the entity to which the report pertains or its associates. Ratings are subject to revision or withdrawal at any time by Crisil Ratings. Crisil Ratings may receive compensation for its ratings and certain credit-related analyses, normally from issuers or underwriters of the instruments, facilities, securities or from obligors. Crisil Ratings has in place a ratings code of conduct and policies for managing conflict of interest. For more detail, please refer to: https://www.crisil.com/en/home/our-businesses/ratings/regulatory-disclosures/highlighted-policies.html. Public ratings and analysis by Crisil Ratings, as are required to be disclosed under the Securities and Exchange Board of India regulations (and other applicable regulations, if any), are made available on its websites, www.crisilratings.com and https://www.ratingsanalytica.com (free of charge). Crisil Ratings shall not have the obligation to update the information in the Crisil Ratings report following its publication although Crisil Ratings may disseminate its opinion and/or analysis. Reports with more detail and additional information may be available for subscription at a fee. Rating criteria by Crisil Ratings are available on the Crisil Ratings website, www.crisilratings.com. For the latest rating information on any company rated by Crisil Ratings, you may contact the Crisil Ratings desk at crisilratingdesk@crisil.com, or at (0091) 1800 267 3850. Crisil Ratings shall have no liability, whatsoever, with respect to any copies, modifications, derivative works, compilations or extractions of any part of this [report/ work products], by any person, including by use of any generative artificial intelligence or other artificial intelligence and machine learning models, algorithms, software, or other tools. Crisil Ratings takes no responsibility for such unauthorized copies, modifications, derivative works, compilations or extractions of its [report/ work products] and shall not be held liable for any errors, omissions of inaccuracies in such copies, modifications, derivative works, compilations or extractions. Such acts will also be in breach of Crisil Ratings’ intellectual property rights or contrary to the laws of India and Crisil Ratings shall have the right to take appropriate actions, including legal actions against any such breach. Crisil Ratings uses the prefix 'PP-MLD' for the ratings of principal-protected market-linked debentures (PPMLD) with effect from November 1, 2011, to comply with the SEBI circular, "Guidelines for Issue and Listing of Structured Products/Market Linked Debentures". The revision in rating symbols for PPMLDs should not be construed as a change in the rating of the subject instrument. For details on Crisil Ratings' use of 'PP-MLD' please refer to the notes to Rating scale for Debt Instruments and Structured Finance Instruments at the following link: https://www.crisilratings.com/en/home/our-business/ratings/credit-ratings-scale.html

    
    '''
    print(analyze_funding_requirement(test_company_name, test_rationale_text))
