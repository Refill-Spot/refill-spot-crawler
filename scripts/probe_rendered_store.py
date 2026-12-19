"""Probe rendered HTML from UTF-8 stdin. No network, browser, database, or file writes."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bs4 import BeautifulSoup
from src.core.refill import extract_evidence, extract_menu_items
from src.core.rendered import extract_hours_info


def probe(html, source_id, source_url, observed_at):
    soup = BeautifulSoup(html, "html.parser")
    menus = extract_menu_items(soup)
    hours = extract_hours_info(soup)
    eligibility = extract_evidence(soup, source_id, source_url, observed_at)
    return {
        "counts": {"menuRows": len(menus), "refillOfferings": len(eligibility["offerings"])},
        "menuRows": menus,
        "hours": hours,
        "eligibility": eligibility,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--source-url", required=True)
    args = parser.parse_args()
    url = urlsplit(args.source_url)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
        parser.error("source URL must be an HTTP(S) URL without credentials")
    html = sys.stdin.buffer.read().decode("utf-8-sig")
    observed_at = datetime.now(timezone.utc).isoformat()
    result = probe(html, args.source_id, args.source_url, observed_at)
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
