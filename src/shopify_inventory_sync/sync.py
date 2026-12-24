"""Match feed items to Shopify variants and compute what would change."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .feed import FeedItem, normalize_sku
from .shopify import InventoryChange, PriceChange, ShopifyClient, Variant


@dataclass
class StockLine:
    variant: Variant
    old: int
    new: int
    reason: str = ""


@dataclass
class PriceLine:
    variant: Variant
    old_price: Decimal
    new_price: Decimal | None
    old_cost: Decimal | None
    new_cost: Decimal | None


@dataclass
class Plan:
    matched: int = 0
    stock: list[StockLine] = field(default_factory=list)
    prices: list[PriceLine] = field(default_factory=list)
    missing_from_feed: list[Variant] = field(default_factory=list)
    not_in_shopify: list[FeedItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.stock or self.prices)


def build_plan(feed: dict[str, FeedItem], variants: list[Variant], zero_missing: bool = False) -> Plan:
    plan = Plan()
    seen: set[str] = set()
    for v in variants:
        sku = normalize_sku(v.sku)
        if not sku:
            continue
        if sku in seen:
            plan.warnings.append(f"SKU {v.sku} is on more than one Shopify variant; only the first is synced")
            continue
        seen.add(sku)
        item = feed.get(sku)
        if item is None:
            plan.missing_from_feed.append(v)
            if zero_missing and v.available:
                plan.stock.append(StockLine(v, v.available, 0, "missing from feed"))
            continue
        plan.matched += 1
        if v.available is None:
            plan.warnings.append(f"{v.sku}: not stocked at this location, inventory skipped")
        elif v.available != item.quantity:
            plan.stock.append(
                StockLine(v, v.available, item.quantity, "discontinued" if item.discontinued else "")
            )
        new_price = item.price if item.price is not None and item.price != v.price else None
        new_cost = item.cost if item.cost is not None and item.cost != v.cost else None
        if new_price is not None or new_cost is not None:
            plan.prices.append(PriceLine(v, v.price, new_price, v.cost, new_cost))
    plan.not_in_shopify = [item for sku, item in feed.items() if sku not in seen]
    return plan


def apply_plan(plan: Plan, client: ShopifyClient) -> None:
    if plan.stock:
        client.set_inventory([InventoryChange(s.variant.inventory_item_id, s.old, s.new) for s in plan.stock])
    if plan.prices:
        client.update_prices(
            [PriceChange(p.variant.product_id, p.variant.id, p.new_price, p.new_cost) for p in plan.prices]
        )
