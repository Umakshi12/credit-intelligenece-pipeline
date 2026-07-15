# Credit Intelligence Pipeline

An automated data pipeline for credit profiling and intelligence gathering. This project orchestrates the collection, enrichment, and storage of credit-related data from various financial and professional platforms.

## Architecture

The system is built on a modular Python architecture designed for scheduled orchestration and data enrichment. It follows a multi-stage pipeline pattern:

1.  **Orchestrator (`main_orchestrator.py` & `scheduler.py`)**: The central control plane that manages the execution of various scraping and API clients on a predefined schedule. It handles state management (via `workflow_state.json`) and coordinates the data flow between modules.
2.  **Data Extraction Modules**:
    *   **Probe42 (`probe42_Scrapper.py`)**: Scrapes and extracts base company and financial data.
    *   **CRISIL (`crisil_scraper.py`)**: Gathers credit ratings and financial reports.
    *   **LinkedIn (`linkedin_bot.py`)**: Extracts professional profiles, director information, and related company networks.
    *   **Finanvo (`finanvo_client.py`)**: Integrates with the Finanvo API for supplementary financial data and compliance checks.
3.  **Data Enrichment (`enrichment.py` & `analyst.py`)**: Processes raw extracted data, performs cross-referencing, calculates credit intelligence metrics, and standardizes the output.
4.  **Storage & Export (`database.py`, `db_setup.py`, `google_sheets.py`)**: Structured data is persisted to a relational database. Additionally, it synchronizes critical metrics and summaries to Google Sheets for reporting and accessibility.

## Project Structure

```text
.
├── main_orchestrator.py   # Main entry point and workflow manager
├── scheduler.py           # Job scheduling and trigger definitions
├── probe42_Scrapper.py    # Probe42 web scraper
├── crisil_scraper.py      # CRISIL ratings scraper
├── linkedin_bot.py        # LinkedIn profile automation and extraction
├── finanvo_client.py      # Finanvo API client
├── enrichment.py          # Data transformation and enrichment logic
├── analyst.py             # Advanced analysis and metric calculation
├── database.py            # Database connection and ORM operations
├── db_setup.py            # Database schema initialization
├── google_sheets.py       # Google Sheets integration for reporting
├── config.py              # Centralized configuration and environment variables
└── requirements.txt       # Python package dependencies
```

## Setup & Installation

1.  **Clone the repository**:
    ```bash
    git clone https://github.com/Umakshi12/credit-intelligenece-pipeline.git
    cd credit-intelligenece-pipeline
    ```

2.  **Set up virtual environment (Recommended)**:
    ```bash
    python -m venv venv
    venv\Scripts\activate  # On Windows
    # source venv/bin/activate  # On Linux/macOS
    ```

3.  **Install dependencies**:
    ```bash
    pip install -r requirements.txt
    ```

4.  **Configuration**:
    *   Ensure all necessary environment variables (API keys, database credentials) are set in a `.env` file or directly in your environment as expected by `config.py`.
    *   Run `db_setup.py` if this is the first time running the project to initialize the database schema.

## Execution

To start the pipeline scheduler:

```bash
python scheduler.py
```

To run a manual execution of the orchestrator:

```bash
python main_orchestrator.py
```
