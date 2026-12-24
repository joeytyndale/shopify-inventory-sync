"""Plain-text dry-run report."""

from __future__ import annotations

from decimal import Decimal

from .sync import Plan


def _money(value: Decimal | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _table(headers: list[str], rows: list[list[str]], right: set[int]) -> list[str]:
    widths = [max(len(str(c)) for c in col) for col in zip(headers, *rows, strict=True)]
    out = []
    for row in [headers, *rows]:
        cells = [
            str(c).rjust(w) if i in right else str(c).ljust(w)
            for i, (c, w) in enumerate(zip(row, widths, strict=True))
        ]
        out.append("  " + "  ".join(cells).rstrip())
    return out


def to_text(plan: Plan, supplier: str, feed_count: int, applied: bool = False) -> str:
    lines = [
        f"Supplier: {supplier}   Feed items: {feed_count}   Shopify variants matched: {plan.matched}",
        f"Inventory changes: {len(plan.stock)}   Price/cost changes: {len(plan.prices)}   "
        f"Missing from feed: {len(plan.missing_from_feed)}   Not in Shopify: {len(plan.not_in_shopify)}",
    ]
    if plan.stock:
        rows = [
            [s.variant.sku, s.variant.title, s.old, s.new, f"{s.new - s.old:+d}", s.reason]
            for s in sorted(plan.stock, key=lambda s: s.variant.sku)
        ]
        lines += [
            "",
            "Inventory:",
            *_table(["SKU", "VARIANT", "NOW", "NEW", "CHANGE", "NOTE"], rows, {2, 3, 4}),
        ]
    if plan.prices:
        rows = [
            [p.variant.sku, p.variant.title, _money(p.old_price), _money(p.new_price or p.old_price),
             _money(p.old_cost), _money(p.new_cost or p.old_cost)]
            for p in sorted(plan.prices, key=lambda p: p.variant.sku)
        ]  # fmt: skip
        headers = ["SKU", "VARIANT", "PRICE", "NEW PRICE", "COST", "NEW COST"]
        lines += ["", "Prices:", *_table(headers, rows, {2, 3, 4, 5})]
    if plan.missing_from_feed:
        lines += ["", "In Shopify but not in the feed (left alone unless --zero-missing):"]
        lines += [f"  {v.sku:<14} {v.title}" for v in sorted(plan.missing_from_feed, key=lambda v: v.sku)]
    if plan.not_in_shopify:
        lines += ["", "In the feed but not in Shopify (create these products first):"]
        lines += [f"  {i.sku:<14} qty {i.quantity:>3}  price {_money(i.price)}" for i in plan.not_in_shopify]
    if plan.warnings:
        lines += ["", "Warnings:", *[f"  {w}" for w in plan.warnings]]
    lines.append("")
    if applied:
        lines.append(f"Applied {len(plan.stock)} inventory and {len(plan.prices)} price update(s).")
    elif plan.has_changes:
        lines.append("Dry run: nothing was changed. Re-run with --apply to push these updates.")
    else:
        lines.append("Shopify already matches the feed.")
    return "\n".join(lines)
