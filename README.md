# shopify-inventory-sync

[![CI](https://github.com/joeytyndale/shopify-inventory-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/joeytyndale/shopify-inventory-sync/actions/workflows/ci.yml)

Most suppliers send stock and pricing as a CSV or JSON feed with their own column names, their own SKUs and
no idea what your markup is. Keeping Shopify in step by hand means overselling items the supplier ran out of,
selling below MAP, and never noticing a discontinued line. `shopify-inventory-sync` is a small,
dependency-free Python CLI that reads the feed through a per-supplier mapping file, works out the stock level
and retail price each variant *should* have, shows you a clear diff against your store, and only touches
Shopify when you pass `--apply`.

## Dry run

[`examples/supplier_feed.csv`](examples/supplier_feed.csv) is a distributor feed;
[`examples/mapping.toml`](examples/mapping.toml) maps its columns, adds a `RL-` SKU prefix, applies a 2x markup
(2.2x for tents, 2.5x on items costing $10 or less) rounded up to `.99`, never goes below MAP, holds back 2 units as a
safety buffer and zeroes discontinued items. [`examples/shopify_snapshot.json`](examples/shopify_snapshot.json)
stands in for the store, so this runs offline:

```console
$ cd examples
$ shopify-inventory-sync supplier_feed.csv -m mapping.toml --from-snapshot shopify_snapshot.json
Supplier: Ridgeline Outdoor Distribution   Feed items: 12   Shopify variants matched: 11
Inventory changes: 4   Price/cost changes: 6   Missing from feed: 2   Not in Shopify: 1

Inventory:
  SKU             VARIANT                              NOW  NEW  CHANGE  NOTE
  RL-BTL-750-SGE  Insulated Bottle 750ml - Sage         12    1     -11
  RL-HDL-310      Headlamp 350 - Default                 6    0      -6
  RL-STV-CAN      Canister Stove Ultralight - Default   14    0     -14  discontinued
  RL-TRK-2201     Trekking Pole Pair - Aluminum         40   46      +6

Prices:
  SKU             VARIANT                              PRICE  NEW PRICE   COST  NEW COST
  RL-BTL-750-BLK  Insulated Bottle 750ml - Black       19.99      20.99   7.60      8.10
  RL-BTL-750-SGE  Insulated Bottle 750ml - Sage        19.99      20.99   7.60      8.10
  RL-HDL-310      Headlamp 350 - Default               24.99      22.99  11.20     11.20
  RL-HDL-315      Headlamp 600 Rechargeable - Default  44.99      49.99  19.85     19.85
  RL-STV-CAN      Canister Stove Ultralight - Default  32.99      31.99  15.60     15.60
  RL-TRK-2201     Trekking Pole Pair - Aluminum        39.99      36.99  18.40     18.40

In Shopify but not in the feed (left alone unless --zero-missing):
  GFT-CARD       Gift Card - $50
  RL-CMP-MUG     Titanium Camp Mug - Default

In the feed but not in Shopify (create these products first):
  RL-TNT-2P      qty   5  price 279.00

Dry run: nothing was changed. Re-run with --apply to push these updates.
```

Nothing in the store is changed until you re-run with `--apply` against a live store. The bottle went from
12 to 1 because the supplier has 3 and the buffer holds 2 back. The stove is discontinued, so it goes to 0
whatever the feed says. The carbon poles and sleeping bags already match, so they don't show up at all.

## Install

Requires Python 3.11+. No runtime dependencies.

```bash
pip install git+https://github.com/joeytyndale/shopify-inventory-sync.git
```

Or from a clone: `pip install -e ".[dev]"` (adds pytest and ruff).

## Usage

```bash
export SHOPIFY_STORE_DOMAIN=your-store.myshopify.com
export SHOPIFY_ACCESS_TOKEN=shpat_...                  # custom app token, read from the environment only

shopify-inventory-sync feed.csv -m supplier.toml                         # dry run against the live store
shopify-inventory-sync feed.csv -m supplier.toml --apply                 # push the changes
shopify-inventory-sync feed.json -m supplier.json --save-snapshot s.json # dry run and save a snapshot
shopify-inventory-sync feed.csv -m supplier.toml --from-snapshot s.json  # offline dry run
shopify-inventory-sync feed.csv -m supplier.toml --zero-missing          # also zero SKUs the feed dropped
python -m shopify_inventory_sync feed.csv -m supplier.toml               # same thing, without the script
```

Optional: `SHOPIFY_LOCATION_ID` (defaults to the store's first location) and `SHOPIFY_API_VERSION` (defaults
to `2026-10`). The access token needs the `read_products`, `write_products`, `read_inventory`,
`write_inventory` and `read_locations` scopes. It goes only into the request header and is never printed or
logged. The exit code is `0` on success and `2` on a bad feed, mapping or API error.

## Mapping file

TOML or JSON, one per supplier. Only `columns.sku` and `columns.quantity` are required.

| Key | Meaning |
|---|---|
| `supplier` | Name shown in the report |
| `sku_prefix` | Prepended to the supplier SKU before matching (SKUs match case-insensitively, trimmed) |
| `records` | JSON feeds: key holding the item list (default: the first list in the file) |
| `columns.sku`, `quantity`, `cost`, `map`, `category`, `discontinued` | Supplier column names |
| `pricing.markup` | Default price = cost x markup |
| `pricing.rounding` | Price ending, e.g. `0.99` or `0.95`; prices round *up* to it |
| `[[pricing.rules]]` | `markup` plus `category` and/or `max_cost`; first match wins |
| `stock.buffer` | Units held back from the supplier's quantity (never below 0) |
| `stock.discontinued_values` | Values of the discontinued column that mean "set stock to 0" |

MAP is always a floor: if the marked-up price lands below it, MAP is used. A feed with MAP but no cost uses
MAP as the price. Cost is synced to the variant's "Cost per item" when the feed has it.

## How it talks to Shopify

- Reads variants, prices, costs and `available` stock at one location with the Admin GraphQL API, 250 per page.
- Stock goes through `inventorySetQuantities` in batches of 250, with `changeFromQuantity` set to the value it
  read (so a sale that lands mid-sync makes Shopify reject the stale update instead of overwriting it) and an
  `@idempotent` key so a retried batch is applied at most once.
- Prices and costs go through `productVariantsBulkUpdate`, one call per product.
- Every response's query cost and throttle status are tracked. It waits for the bucket to refill before the
  next call and retries `THROTTLED`, 429 and 5xx responses with backoff.
- Shopify variants not in the feed and feed items not in Shopify are reported, never created or deleted.

The client is behind a three-method interface (`fetch_variants`, `set_inventory`, `update_prices`), so the
tests run against a fake and a scripted transport. Nothing in the test suite or CI talks to a real store.

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check .
pytest
```

## Need this done for your store?

Supplier feeds, multi-location stock or a sync that needs to run every hour? [rivetko.com](https://rivetko.com)

## License

MIT, see [LICENSE](LICENSE).
