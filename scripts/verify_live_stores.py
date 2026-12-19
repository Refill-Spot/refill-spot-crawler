"""Manual rendered-source verification; local JSON only, never database updates."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys
import time
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bs4 import BeautifulSoup
from src.core.collection import (
    CollectionError, atomic_json, digest, fetch_rendered, parse_listing, validate_manifest,
)

VERSION = 1
ORIGIN = "current_rendered_source"


def parser_version():
    root = Path(__file__).resolve().parents[1]
    paths = [Path(__file__), *(root / p for p in (
        "src/core/collection.py", "src/core/refill.py", "src/core/rendered.py",
        "src/utils/data_migration.py"))]
    return digest({"version": VERSION, "code": [digest(p.read_text(encoding="utf-8")) for p in paths]})


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def text(node):
    return " ".join(node.get_text(" ", strip=True).split()) if node else None


def public_geo(soup, name, address):
    """Only corroborated, public LocalBusiness JSON-LD; never page scripts/maps."""
    if not name or not address:
        return None, None
    candidates = set()
    conflict = False

    def objects(value):
        if isinstance(value, list):
            for item in value:
                yield from objects(item)
        elif isinstance(value, dict):
            yield value
            for item in value.values():
                if isinstance(item, (list, dict)):
                    yield from objects(item)

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (TypeError, ValueError):
            continue
        for item in objects(data):
            kinds = item.get("@type", [])
            kinds = [kinds] if isinstance(kinds, str) else kinds
            if not isinstance(kinds, list) or not any(k in ("LocalBusiness", "Restaurant") for k in kinds):
                continue
            identity = item.get("name")
            if not isinstance(identity, str) or normalized(identity) != normalized(name):
                continue
            location = item.get("address")
            if isinstance(location, dict):
                parts = [location.get(k) for k in ("addressRegion", "addressLocality", "streetAddress")]
                location = " ".join(p for p in parts if isinstance(p, str) and p.strip())
            if not isinstance(location, str) or normalized(location) != normalized(address):
                continue
            geo = item.get("geo")
            if geo is None:
                continue
            try:
                if not isinstance(geo, dict):
                    raise ValueError
                raw = (geo["latitude"], geo["longitude"])
                if any(isinstance(v, bool) or not isinstance(v, (str, int, float)) for v in raw):
                    raise ValueError
                lat, lng = map(float, raw)
                # This manifest is Seoul-only. Regional bounds also reject swapped axes.
                if not (math.isfinite(lat) and math.isfinite(lng) and 37 <= lat <= 38 and 126 <= lng <= 128):
                    raise ValueError
                candidates.add((lat, lng))
            except (KeyError, TypeError, ValueError, OverflowError):
                conflict = True
    return next(iter(candidates)) if len(candidates) == 1 and not conflict else (None, None)


def empty_record(entry):
    return {"sourceId": entry["sourceId"], "status": "pending", "observedAt": None,
            "name": None, "address": None, "phone": None, "lat": None, "lng": None,
            "menuItems": [], "openHours": None, "breakTime": None, "eligibility": None,
            "origin": None, "reasonCode": None}


def observe(html, entry, observed_at):
    soup = BeautifulSoup(html, "html.parser")
    name = text(soup.select_one("h1"))
    location = soup.select_one("li.locat")
    if location is not None:
        location = BeautifulSoup(str(location), "html.parser")
        for node in location.select("button, #jibun_detail, script, style"):
            node.decompose()
    address = text(location)
    record = empty_record(entry)
    record.update(observedAt=observed_at, origin=ORIGIN, name=name, address=address,
                  phone=text(soup.select_one("li.tel")))
    record["lat"], record["lng"] = public_geo(soup, name, address)
    identity = {"sourceId": entry["sourceId"], "sourceUrl": entry["sourceUrl"],
                "name": name, "address": address}
    try:
        row = parse_listing(html, identity, observed_at)
        if not name or not address:
            raise CollectionError("parse_failure")
        record.update(status="success", menuItems=row["menu_items"],
                      openHours=row.get("open_hours"), breakTime=row.get("break_time"),
                      eligibility=row["refill_evidence"])
    except Exception as error:
        status = error.status if isinstance(error, CollectionError) else "parse_failure"
        record["status"] = status
        if status in ("blocked", "source_unavailable"):
            record = empty_record(entry)
            record.update(status=status, observedAt=observed_at, origin=ORIGIN)
        record["reasonCode"] = (error.reasonCode if isinstance(error, CollectionError)
                                else "rendered_parse_failure")
    return record


def reusable(record, now):
    if record.get("status") not in ("success", "source_unavailable"):
        return False
    try:
        observed = datetime.fromisoformat(record["observedAt"].replace("Z", "+00:00"))
        return observed.tzinfo is not None and 0 <= (now - observed).total_seconds() < 86400
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def verify(entries, output, *, limit=30, gap=3, confirm_source_permission=False):
    validate_manifest(entries)
    if not confirm_source_permission:
        raise ValueError("Source permission confirmation required")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    if not math.isfinite(gap) or gap < 3:
        raise ValueError("gap must be at least 3 seconds")
    output = Path(output)
    checkpoint = output.with_name(output.name + ".checkpoint.json")
    fingerprint, version = digest(entries), parser_version()
    state = {"manifestFingerprint": fingerprint, "parserVersion": version, "records": {},
             "previousRecords": {}}
    can_resume = False
    if checkpoint.exists():
        state = json.loads(checkpoint.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("records"), dict):
            raise ValueError("Invalid checkpoint")
        can_resume = state.get("manifestFingerprint") == fingerprint and state.get("parserVersion") == version
    elif output.exists():
        raise ValueError("Existing output requires its checkpoint")
    prior = deepcopy(state["records"])
    # Per-record fingerprints prevent a limited rerun blessing untouched stale records.
    stamps = state.get("fingerprints", {})
    state.update(manifestFingerprint=fingerprint, parserVersion=version,
                 records={e["sourceId"]: prior.get(e["sourceId"], empty_record(e)) for e in entries},
                 fingerprints=stamps, previousRecords=state.get("previousRecords", {}))
    stamp = digest([fingerprint, version])
    counts = {"attempted": 0, "resumed": 0, "errors": 0}

    def save():
        atomic_json(checkpoint, state)
        atomic_json(output, {"records": list(state["records"].values())})

    save()
    last_request = None
    failures = 0
    for entry in entries:
        key = entry["sourceId"]
        if can_resume and stamps.get(key) == stamp and reusable(prior.get(key, {}), datetime.now(timezone.utc)):
            counts["resumed"] += 1
            continue
        if counts["attempted"] >= limit:
            break
        if last_request is not None:
            time.sleep(max(0, gap - (time.monotonic() - last_request)))
        last_request = time.monotonic()
        counts["attempted"] += 1
        browser_failure = False
        try:
            html = fetch_rendered(entry)
        except Exception as error:
            status = error.status if isinstance(error, CollectionError) else "browser_failure"
            record = empty_record(entry)
            record.update(status=status, observedAt=datetime.now(timezone.utc).isoformat(),
                          reasonCode=error.reasonCode if isinstance(error, CollectionError) else "browser_failure")
            browser_failure = status not in ("source_unavailable", "blocked")
        else:
            observed_at = datetime.now(timezone.utc).isoformat()
            try:
                record = observe(html, entry, observed_at)
            except Exception:
                record = empty_record(entry)
                record.update(status="parse_failure", observedAt=observed_at, origin=ORIGIN,
                              reasonCode="rendered_parse_failure")
        if prior.get(key, {}).get("status") == "success":
            state["previousRecords"][key] = prior[key]
        state["records"][key] = record
        stamps[key] = stamp
        failures = failures + 1 if browser_failure else 0
        counts["errors"] += record["status"] != "success"
        save()
        if record["status"] == "blocked" or failures >= 3:
            break
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--gap", type=float, default=3)
    parser.add_argument("--confirm-source-permission", action="store_true", required=True)
    args = parser.parse_args()
    if args.manifest.resolve() in {args.output.resolve(), args.output.with_name(args.output.name + ".checkpoint.json").resolve()}:
        parser.error("Manifest must not be overwritten")
    try:
        entries = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        counts = verify(entries, args.output, limit=args.limit, gap=args.gap,
                        confirm_source_permission=args.confirm_source_permission)
    except (OSError, ValueError):
        parser.exit(2, "Verification refused; check inputs and access policy\n")
    print(json.dumps(counts))
    return 1 if counts["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
