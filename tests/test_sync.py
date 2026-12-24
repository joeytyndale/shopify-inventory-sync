from decimal import Decimal

from conftest import FakeClient, variant

from shopify_inventory_sync.feed import FeedItem
from shopify_inventory_sync.sync import apply_plan, build_plan

D = Decimal


def feed(*items):
    return {i.sku: i for i in items}


def test_diff_buckets():
    variants = [
        variant("A", available=5, n=1),
        variant("b", available=2, n=2),
        variant("C", n=3),
        variant("", n=4),
    ]
    items = feed(FeedItem("A", 5, D("10.00"), D("4.00")), FeedItem("B", 7, D("12.99"), D("4.00")),
                 FeedItem("NEW", 1, None, None))  # fmt: skip
    plan = build_plan(items, variants)
    assert plan.matched == 2
    assert [(s.variant.sku, s.old, s.new) for s in plan.stock] == [("b", 2, 7)]
    assert [(p.variant.sku, p.new_price, p.new_cost) for p in plan.prices] == [("b", D("12.99"), None)]
    assert [v.sku for v in plan.missing_from_feed] == ["C"]
    assert [i.sku for i in plan.not_in_shopify] == ["NEW"]


def test_zero_missing_and_unstocked_and_duplicate_skus():
    variants = [variant("A", available=None, n=1), variant("A", n=2), variant("GONE", available=4, n=3)]
    plan = build_plan(feed(FeedItem("A", 3, None, None)), variants, zero_missing=True)
    assert [(s.variant.sku, s.new, s.reason) for s in plan.stock] == [("GONE", 0, "missing from feed")]
    assert any("not stocked" in w for w in plan.warnings)
    assert any("more than one" in w for w in plan.warnings)


def test_apply_sends_compare_quantity_and_prices():
    client = FakeClient([variant("A", available=5, n=1)])
    plan = build_plan(feed(FeedItem("A", 9, D("11.99"), D("5.00"))), client.fetch_variants())
    apply_plan(plan, client)
    [[inv]] = client.inventory_calls
    assert (inv.inventory_item_id, inv.old, inv.new) == ("gid://shopify/InventoryItem/1", 5, 9)
    [[price]] = client.price_calls
    assert (price.variant_id, price.price, price.cost) == (
        "gid://shopify/ProductVariant/1",
        D("11.99"),
        D("5.00"),
    )
