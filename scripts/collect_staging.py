"""Manual local staging only; no scheduling, publication, or database access."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.collection import collect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--gap", type=float, default=2.0)
    parser.add_argument("--dry-run", action="store_true")
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--offline-html-dir", type=Path)
    policy.add_argument("--confirm-source-permission", action="store_true")
    args = parser.parse_args()
    if args.manifest.resolve() in {p.resolve() for p in (args.checkpoint, args.output, args.report)}:
        parser.error("Manifest must not be overwritten")
    try:
        entries = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        result = collect(entries, args.checkpoint, args.output, args.report, limit=args.limit,
                         gap=args.gap, offline_html_dir=args.offline_html_dir,
                         confirm_source_permission=args.confirm_source_permission,
                         dry_run=args.dry_run)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Collection refused: {type(error).__name__}; check inputs and access policy\n")
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
