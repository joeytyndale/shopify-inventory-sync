"""Read a supplier feed through a mapping file and turn each row into a target price and stock level."""

from __future__ import annotations

import csv
import json
import tomllib
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

CENT = Decimal("0.01")


@dataclass
class PriceRule:
    """Markup applied to cost. A rule matches when every condition it sets matches."""

    markup: Decimal
    category: str | None = None
    max_cost: Decimal | None = None

    def matches(self, cost: Decimal, category: str) -> bool:
        if self.category is not None and self.category.lower() != category.lower():
            return False
        return self.max_cost is None or cost <= self.max_cost


@dataclass
class Mapping:
    supplier: str
    columns: dict[str, str]
    rules: list[PriceRule] = field(default_factory=list)
    default_markup: Decimal | None = None
    rounding: Decimal | None = None  # price ending, e.g. 0.99
    stock_buffer: int = 0
    sku_prefix: str = ""
    discontinued_values: set[str] = field(default_factory=set)
    records_key: str | None = None  # JSON feeds: key holding the list of items

    def markup_for(self, cost: Decimal, category: str) -> Decimal | None:
        for rule in self.rules:
            if rule.matches(cost, category):
                return rule.markup
        return self.default_markup


@dataclass
class FeedItem:
    sku: str
    quantity: int
    price: Decimal | None
    cost: Decimal | None
    discontinued: bool = False


def _dec(value: object) -> Decimal | None:
    text = str(value if value is not None else "").strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{value!r} is not a number") from None


def load_mapping(path: Path) -> Mapping:
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw)
    columns = data.get("columns", {})
    for required in ("sku", "quantity"):
        if required not in columns:
            raise ValueError(f"mapping {path.name}: columns.{required} is required")
    pricing = data.get("pricing", {})
    stock = data.get("stock", {})
    rules = [
        PriceRule(
            markup=Decimal(str(r["markup"])),
            category=r.get("category"),
            max_cost=_dec(r.get("max_cost")),
        )
        for r in pricing.get("rules", [])
    ]
    return Mapping(
        supplier=data.get("supplier", path.stem),
        columns=columns,
        rules=rules,
        default_markup=_dec(pricing.get("markup")),
        rounding=_dec(pricing.get("rounding")),
        stock_buffer=int(stock.get("buffer", 0)),
        sku_prefix=data.get("sku_prefix", ""),
        discontinued_values={str(v).strip().lower() for v in stock.get("discontinued_values", [])},
        records_key=data.get("records"),
    )


def read_records(path: Path, records_key: str | None = None) -> list[dict]:
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            key = records_key or next((k for k, v in data.items() if isinstance(v, list)), None)
            data = data.get(key, []) if key else []
        return list(data)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def round_price(price: Decimal, ending: Decimal | None) -> Decimal:
    """Round to the cent, then up to the next price with the given ending (12.10 -> 12.99)."""
    price = price.quantize(CENT, ROUND_HALF_UP)
    if ending is None:
        return price
    rounded = Decimal(int(price)) + ending
    return rounded if rounded >= price else rounded + 1


def target_price(
    cost: Decimal | None, map_price: Decimal | None, category: str, m: Mapping
) -> Decimal | None:
    """cost x markup, rounded to the ending, never below MAP. MAP alone is used as the price."""
    price = None
    if cost is not None:
        markup = m.markup_for(cost, category)
        if markup is not None:
            price = round_price(cost * markup, m.rounding)
    if map_price is not None and (price is None or price < map_price):
        price = map_price.quantize(CENT)
    return price


def parse_feed(records: list[dict], m: Mapping) -> tuple[dict[str, FeedItem], list[str]]:
    """Return feed items keyed by normalized SKU, plus human-readable warnings for rows skipped."""
    col = m.columns
    items: dict[str, FeedItem] = {}
    warnings: list[str] = []
    for n, rec in enumerate(records, start=1):
        raw_sku = str(rec.get(col["sku"]) or "").strip()
        if not raw_sku:
            warnings.append(f"record {n}: no SKU, skipped")
            continue
        sku = normalize_sku(m.sku_prefix + raw_sku)
        try:
            qty = _dec(rec.get(col["quantity"]))
            cost = _dec(rec.get(col["cost"])) if "cost" in col else None
            map_price = _dec(rec.get(col["map"])) if "map" in col else None
        except ValueError as exc:
            warnings.append(f"record {n} ({raw_sku}): {exc}, skipped")
            continue
        flag = str(rec.get(col.get("discontinued", ""), "")).strip().lower()
        discontinued = bool(flag) and flag in m.discontinued_values
        stock = 0 if discontinued or qty is None else max(0, int(qty) - m.stock_buffer)
        category = str(rec.get(col.get("category", ""), "") or "")
        if sku in items:
            warnings.append(f"record {n}: duplicate SKU {raw_sku}, later row wins")
        items[sku] = FeedItem(sku, stock, target_price(cost, map_price, category, m), cost, discontinued)
    return items, warnings


def normalize_sku(sku: str) -> str:
    return sku.strip().upper()
