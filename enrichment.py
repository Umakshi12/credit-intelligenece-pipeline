import pandas as pd
import argparse
import logging
import os
import sys

# Import existing functions
from probe42_Scrapper import enrich_companies_generator
from finanvo_client import get_director_details

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

def enrich_data(input_csv, output_csv):
    if not os.path.exists(input_csv):
        logger.error(f"Input file {input_csv} does not exist.")
        return

    logger.info(f"Loading data from {input_csv}...")
    df = pd.read_csv(input_csv)
    
    # Ensure "Legal Name" column exists (fallback to "Company Name" if it doesn't)
    if "Legal Name" not in df.columns:
        if "Company Name" in df.columns:
            logger.info("Found 'Company Name' column, treating it as 'Legal Name'.")
            df.rename(columns={"Company Name": "Legal Name"}, inplace=True)
        else:
            logger.error(f"Could not find 'Legal Name' or 'Company Name' in {input_csv}.")
            return

    records = df.to_dict('records')
    
    # Process only records with a valid name
    valid_records = [r for r in records if pd.notna(r.get("Legal Name")) and str(r.get("Legal Name")).strip() != ""]
    company_names = [str(r["Legal Name"]).strip() for r in valid_records]
    
    logger.info(f"Starting Probe42 enrichment for {len(company_names)} companies...")
    
    # Map to quickly find the original row data for a given company name
    records_map = {str(r["Legal Name"]).strip(): r for r in valid_records}
    final_output = []
    
    # Ensure requested columns appear first
    preferred_order = ["Company_name", "CIN number", "DIN Number", "Director", "Mobile_1", "Mobile", "EMail"]
    
    # Create an empty CSV immediately so you can see the file appear right away
    pd.DataFrame(columns=preferred_order).to_csv(output_csv, index=False)
    logger.info(f"Created {output_csv} to track progress...")
    
    # enrich_companies_generator handles Playwright login and loops through the companies efficiently
    for probe42_result in enrich_companies_generator(company_names):
        actual_name = probe42_result.get("company_name")
        details = probe42_result.get("details", {})
        
        cin, din, dname = "N/A", "N/A", "N/A"
        mobile_1, mobile, email = "N/A", "N/A", "N/A"
        
        if details and "error" not in details:
            cin = details.get("cin", "N/A")
            din = details.get("din", "N/A")
            dname = details.get("director_name", "N/A")
            
            logger.info(f"[PROBE42] Processed: {actual_name} -> DIN: {din}, Director: {dname}")
            
            # If DIN is found, fetch contact details from Finanvo
            if din and din != "N/A":
                logger.info(f"  [FINANVO] Fetching contact for DIN: {din}")
                f_data = get_director_details(din)
                if f_data:
                    mobile_1 = f_data.get("Mobile_1", "N/A")
                    mobile = f_data.get("Mobile", "N/A")
                    email = f_data.get("Email", "N/A")
        else:
            logger.warning(f"[PROBE42] Failed or not found for: {actual_name}")

        # Combine new enriched data with the original row data
        original_row = records_map.get(actual_name, {})
        new_row = {
            "Company_name": actual_name,
            "CIN number": cin,
            "DIN Number": din,
            "Director": dname,
            "Mobile_1": mobile_1,
            "Mobile": mobile,
            "EMail": email
        }
        
        # Add all the other original columns so we don't lose data
        for k, v in original_row.items():
            if k not in new_row and k != "Legal Name":
                new_row[k] = v
                
        final_output.append(new_row)

        # --- INCREMENTAL SAVE ---
        # Save progress immediately so data is never lost if the script stops
        out_df = pd.DataFrame(final_output)
        other_cols = [c for c in out_df.columns if c not in preferred_order]
        out_df = out_df[preferred_order + other_cols]
        out_df.to_csv(output_csv, index=False)
        logger.info(f"Progress saved: {len(final_output)}/{len(company_names)} records written to {output_csv}")

    logger.info(f"Process complete! All {len(final_output)} records fully enriched and saved to {output_csv}.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enrich companies from CSV with Probe42 and Finanvo")
    parser.add_argument("--input", "-i", type=str, required=True, help="Input CSV file")
    parser.add_argument("--output", "-o", type=str, required=True, help="Output CSV file")
    
    args = parser.parse_args()
    enrich_data(args.input, args.output)
