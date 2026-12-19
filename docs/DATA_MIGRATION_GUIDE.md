# Offline refill staging export

`data_migration.py` only reads local JSON and creates a new local JSON file. It no longer connects to either database. The old `--test`, `--limit`, database URL options and `DataMigration` writer are removed; no production import or automatic publishing is provided.

```bash
python -m src.utils.data_migration --input crawler-rows.json --output staging.json
python -m unittest src.tests.test_refill_contract -v
```

Input is a JSON array of crawler records, including authorized local DB snapshots. Output is validated against `logs/refill-contract.json` (JSON Schema 2020-12, with synthetic examples). Existing output files are never overwritten. Invalid JSON, malformed provenance, invalid timestamps, source-ID mismatches and duplicate non-null source IDs fail before output creation. Install `requirements.txt` including `jsonschema` first.

## Eligibility semantics

- `confirmed`: explicit priced menu-row evidence. It is NOT a claim that the offer is available today. `currentness` is always `unverified`.
- `needs_review`: ambiguous keyword, bare self-service bar, review, historical/event claim, incomplete provenance or partial parse.
- `ended`: negative/ended non-review evidence overrides positive menu evidence. This conservatively includes explicit non-offering notices, not only historically ended offers.
- `unknown`: no usable evidence. `parseStatus` distinguishes parsed ordinary menus, missing sections, parse errors and legacy unverified records.
- Scope: `main_meal`, `buffet`, `side_refill`, `unknown`. Side refills never set the crawler's main-meal confirmation boolean. Mixed scopes remain unknown.

Only the recognized `메뉴정보` paragraph followed by a sibling menu list can positively confirm an offering. Other mentions are retained for review. Unsupported page layouts are not guessed. Conditions contain complete original qualifying clauses, preserving price/time/person restrictions rather than normalizing them away.

## Preservation and storage

`refill_evidence` is the canonical crawler JSONB envelope: source ID, URL, observation timestamp, status, scope, parse status, currentness, evidence, conditions and explicit offerings. `DatabaseManager` inserts and replaces it on UPSERT, including negative/unknown results so stale confirmation cannot survive a failed observation. The source ID remains `diningcode_place_id`; crawler row IDs are not source identities. Observation timestamps are captured after page parsing, never inferred from DB update times or export time.

`config/init.sql` declares `stores.refill_evidence JSONB` for new databases. Existing crawler databases require a separately authorized schema update before using the updated writer. No schema update has been executed and the writer does not auto-alter tables. Other legacy persistence/migration scripts are outside this supported path and must not be used for app ingestion.

Export preserves ordinary `menuItems`, general price/details and separate hours/break/last-order/holiday fields. Only `eligibility.offerings` contains explicit refill offerings. Legacy data is exported with unknown eligibility, no inferred offerings and null missing provenance; it must not be auto-published. No fabricated URLs, timestamps or category defaults are supplied.

## Parent application handoff

Consume schema version 1 as staging, retain the entire eligibility envelope, and reconcile by non-null source ID. Records with null identities require review, not name-based automatic merging. The parent must implement its own validated importer and currentness policy; only confirmed main-meal/buffet scope is even a candidate for publication. No sibling repository was inspected or changed. The previous guide's live migration commands and legacy local `CLAUDE.md` commands are superseded by this offline procedure.
