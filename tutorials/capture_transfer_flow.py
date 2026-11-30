"""Captures the HTML of a bank's transfer screens so selectors can be written.

It logs in with the bank's scraper and hands the browser to you. Navigate the
transfer flow by hand; each time you press Enter in the terminal it saves a
screenshot and the HTML to debug_output/<bank_id>/.

STOP at the confirmation screen: do not press the final "Transferir" button.
The files contain personal data (names, RUTs, balances). Review and redact
them before sharing.

Usage:
    uv run python tutorials/capture_transfer_flow.py cl_bice
    # Use the installed Chrome or Edge instead of Playwright's Chromium:
    uv run python tutorials/capture_transfer_flow.py cl_bice --channel chrome

Then run tutorials/summarize_captures.py to get a text summary to share.
"""

import argparse
import os
import sys
from contextlib import contextmanager

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from fintself import get_scraper
from fintself.utils.logging import logger

load_dotenv()


def installed_browser(channel: str):
    """Session factory that opens an installed browser (chrome, msedge)."""

    @contextmanager
    def factory():
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=channel, headless=False)
            try:
                yield browser.new_page()
            finally:
                browser.close()

    return factory


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("bank_id", nargs="?", default="cl_bice")
    parser.add_argument(
        "--channel", help="Installed browser to use: chrome or msedge (optional)."
    )
    args = parser.parse_args()
    bank_id = args.bank_id
    prefix = bank_id.upper()
    user = os.getenv(f"{prefix}_USER")
    password = os.getenv(f"{prefix}_PASSWORD")
    if not user or not password:
        logger.error(f"Define {prefix}_USER and {prefix}_PASSWORD in your .env file.")
        sys.exit(1)

    kwargs = {}
    if args.channel:
        kwargs["session_factory"] = installed_browser(args.channel)
    scraper = get_scraper(bank_id, debug_mode=True, **kwargs)
    scraper.user = user
    scraper.password = password

    with scraper._browser_session():
        scraper._login()
        logger.info("Logged in. Use the browser window to walk the transfer flow.")
        step = 1
        while True:
            name = input(
                "\nEnter = capture, or type a name for this step (q to quit): "
            ).strip()
            if name.lower() == "q":
                break
            label = name.replace(" ", "_") or "step"
            scraper._save_debug_info(f"capture_{step:02d}_{label}")
            logger.info(f"Saved capture {step:02d}.")
            step += 1


if __name__ == "__main__":
    main()
