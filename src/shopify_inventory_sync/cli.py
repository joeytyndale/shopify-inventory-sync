"""Command-line entry point: shopify-inventory-sync feed.csv --mapping supplier.toml [--apply]."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .feed import load_mapping, parse_feed, read_records
from .report import to_text
from .shopify import GraphQLClient, ShopifyClient, ShopifyError, SnapshotClient, snapshot_json
from .sync import apply_plan, build_plan


def main(argv: list[str] | None = None, client: ShopifyClient | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="shopify-inventory-sync",
        description="Compare a supplier feed with Shopify and (with --apply) push stock and price updates.",
    )
    parser.add_argument("feed", type=Path, help="supplier feed (.csv or .json)")
    parser.add_argument("-m", "--mapping", type=Path, required=True, help="mapping file (.toml or .json)")
    parser.add_argument("--apply", action="store_true", help="push the changes to Shopify (default: dry run)")
    parser.add_argument(
        "--from-snapshot", type=Path, metavar="PATH", help="read Shopify from a JSON snapshot"
    )
    parser.add_argument(
        "--save-snapshot", type=Path, metavar="PATH", help="write the live catalog to a snapshot"
    )
    parser.add_argument("--zero-missing", action="store_true", help="set stock to 0 for SKUs not in the feed")
    args = parser.parse_args(argv)

    for path in (args.feed, args.mapping, args.from_snapshot):
        if path and not path.is_file():
            parser.error(f"file not found: {path}")
    if args.apply and args.from_snapshot:
        parser.error("--apply needs a live store; drop --from-snapshot")

    try:
        mapping = load_mapping(args.mapping)
        items, warnings = parse_feed(read_records(args.feed, mapping.records_key), mapping)
        if client is None:
            client = SnapshotClient(args.from_snapshot) if args.from_snapshot else GraphQLClient.from_env()
        variants = client.fetch_variants()
        if args.save_snapshot:
            args.save_snapshot.write_text(snapshot_json(client.location_id, variants), encoding="utf-8")
        plan = build_plan(items, variants, args.zero_missing)
        plan.warnings[:0] = warnings
        if args.apply and plan.has_changes:
            apply_plan(plan, client)
    except (ShopifyError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(to_text(plan, mapping.supplier, len(items), applied=args.apply))
    return 0


if __name__ == "__main__":
    sys.exit(main())
