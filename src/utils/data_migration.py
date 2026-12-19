"""Offline staging JSON export. Never connects to or writes either database.

Usage: python -m src.utils.data_migration --input rows.json --output staging.json
Input is a JSON array of crawler records (including local DB snapshots).
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.core.refill import empty_evidence

CONTRACT = Path(__file__).resolve().parents[2] / "logs" / "refill-contract.json"


def process_store(store):
    evidence = store.get("refill_evidence")
    if isinstance(evidence, str):
        evidence = json.loads(evidence)
    if evidence is None:
        evidence = empty_evidence(
            store.get("diningcode_place_id"), store.get("source_url"),
            store.get("observed_at"), "legacy_unverified",
        )
    evidence = deepcopy(evidence)
    if store.get("diningcode_place_id") and evidence["sourceId"] != store["diningcode_place_id"]:
        raise ValueError("Source identity mismatch")
    menu = store.get("menu_items") or []
    if isinstance(menu, str):
        menu = json.loads(menu)
    result = {"name": store["name"], "menuItems": menu, "eligibility": evidence}
    for target, source in {
        "address": "address", "latitude": "position_lat", "longitude": "position_lng",
        "phoneNumber": "phone_number", "price": "price", "openHours": "open_hours",
        "openHoursRaw": "open_hours_raw", "breakTime": "break_time",
        "lastOrder": "last_order", "holiday": "holiday",
    }.items():
        result[target] = store.get(source)
    result["priceDetails"] = store.get("price_details") or []
    return result


def build_export(stores):
    if not isinstance(stores, list):
        raise ValueError("Input must be a JSON array of crawler records")
    result = {"schemaVersion": 1, "stores": [process_store(store) for store in stores]}
    schema = json.loads(CONTRACT.read_text(encoding="utf-8"))
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(result)
    seen = set()
    for store in result["stores"]:
        eligibility = store["eligibility"]
        identity = eligibility["sourceId"]
        if identity is not None:
            if identity in seen:
                raise ValueError(f"Duplicate source identity: {identity}")
            seen.add(identity)
        for offering in eligibility["offerings"]:
            if not any(e["text"] == offering["evidenceText"] and e["kind"] == "menu"
                       and e["status"] == "confirmed" and e["scope"] == offering["scope"]
                       for e in eligibility["evidence"]):
                raise ValueError("Offering lacks explicit supporting menu evidence")
    return result


def export_file(input_path, output_path):
    data = build_export(json.loads(Path(input_path).read_text(encoding="utf-8")))
    # Validate and serialize before opening; exclusive creation protects existing files.
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with Path(output_path).open("x", encoding="utf-8") as output:
        output.write(payload)
    return data


def main():
    parser = argparse.ArgumentParser(description="Offline refill staging export (no database writes)")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    export_file(args.input, args.output)


if __name__ == "__main__":
    main()
