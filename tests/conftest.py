from decimal import Decimal
from pathlib import Path

import pytest

from shopify_inventory_sync.shopify import Variant

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


class FakeClient:
    """In-memory stand-in for the Shopify client; records what would have been pushed."""

    location_id = "gid://shopify/Location/1"

    def __init__(self, variants):
        self.variants = variants
        self.inventory_calls, self.price_calls = [], []

    def fetch_variants(self):
        return list(self.variants)

    def set_inventory(self, changes):
        self.inventory_calls.append(changes)

    def update_prices(self, changes):
        self.price_calls.append(changes)


def variant(sku, price="10.00", available=5, cost="4.00", n=1, product=1):
    return Variant(
        id=f"gid://shopify/ProductVariant/{n}",
        product_id=f"gid://shopify/Product/{product}",
        title=f"Item {sku}",
        sku=sku,
        price=Decimal(price),
        cost=None if cost is None else Decimal(cost),
        inventory_item_id=f"gid://shopify/InventoryItem/{n}",
        available=available,
    )


@pytest.fixture
def examples():
    return EXAMPLES
