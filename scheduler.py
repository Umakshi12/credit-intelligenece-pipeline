"""
scheduler.py
============
Simple cron-style scheduler for the Credit Intelligence Pipeline.

Runs the full orchestrator every day at midnight (12:00 AM)
and pushes the results to Google Sheets.

Usage:
    python scheduler.py               # Run scheduler (waits for midnight)
    python scheduler.py --run-now     # Run the pipeline immediately (for testing)
    python scheduler.py --hour 9      # Change trigger time to 9:00 AM

To keep it running in background on Windows:
    Option A:  Use Windows Task Scheduler (recommended, see setup_task.bat)
    Option B:  Run in a background terminal:  start /B python scheduler.py
    Option C:  Use nssm to install as a Windows service
"""

import sys
import time
import argparse
import logging
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("scheduler")


def run_daily_pipeline():
    """
    Execute the full pipeline. 
    Note: The orchestrator handles its own CSV saving and Google Sheets 
    updates internally at the end of the run.
    """
    from main_orchestrator import run_orchestrator
    today = datetime.now()
    logger.info("=" * 60)
    logger.info(f"  DAILY PIPELINE TRIGGERED  —  {today.strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 60)

    # Step 1: Run the orchestrator
    try:
        results = run_orchestrator(target_date=today)
        logger.info(f"[PIPELINE] Orchestrator completed. {len(results)} lead(s) found.")
    except Exception as e:
        logger.error(f"[PIPELINE] Orchestrator failed: {e}")
        results = []

    logger.info("=" * 60)
    logger.info("  DAILY PIPELINE COMPLETE")
    logger.info("=" * 60)
    return results


def scheduler_loop(trigger_hour=0, trigger_minute=0):
    """
    Simple loop that checks the time every 30 seconds.
    Triggers the pipeline once per day at the specified hour:minute.

    Parameters
    ----------
    trigger_hour : int
        Hour to trigger (0 = midnight, 9 = 9 AM, etc.)
    trigger_minute : int
        Minute to trigger (default 0).
    """
    logger.info("-" * 60)
    logger.info(f"  Credit Intelligence Scheduler")
    logger.info(f"  Trigger Time : {trigger_hour:02d}:{trigger_minute:02d}")
    logger.info(f"  Started At   : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("-" * 60)

    last_run_date = None

    while True:
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")

        # Check if it's time to run AND we haven't run today yet
        if (now.hour == trigger_hour
                and now.minute == trigger_minute
                and last_run_date != today_str):

            logger.info(f"\n[TRIGGER] It's {trigger_hour:02d}:{trigger_minute:02d} — starting daily pipeline...")
            try:
                run_daily_pipeline()
                last_run_date = today_str
                logger.info(f"[TRIGGER] Pipeline completed. Next run tomorrow at {trigger_hour:02d}:{trigger_minute:02d}.")
            except Exception as e:
                logger.error(f"[TRIGGER] Pipeline failed with error: {e}")
                last_run_date = today_str  # Don't retry in the same minute

        # Print heartbeat every hour (on the hour, first check)
        if now.minute == 0 and now.second < 35:
            logger.info(f"[HEARTBEAT] Scheduler alive — {now.strftime('%Y-%m-%d %H:%M')}")

        time.sleep(30)  # Check every 30 seconds


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Credit Intelligence Scheduler — runs the pipeline daily.",
    )
    parser.add_argument(
        "--run-now",
        action="store_true",
        help="Run the pipeline immediately (useful for testing).",
    )
    parser.add_argument(
        "--hour",
        type=int,
        default=0,
        help="Hour to trigger the daily run (0-23). Default: 0 (midnight).",
    )
    parser.add_argument(
        "--minute",
        type=int,
        default=0,
        help="Minute to trigger the daily run (0-59). Default: 0.",
    )
    args = parser.parse_args()

    if args.run_now:
        logger.info("[MODE] Running pipeline immediately (--run-now)...")
        run_daily_pipeline()
    else:
        scheduler_loop(trigger_hour=args.hour, trigger_minute=args.minute)
