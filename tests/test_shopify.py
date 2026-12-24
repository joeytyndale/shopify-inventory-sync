import json
from decimal import Decimal

import pytest

from shopify_inventory_sync.shopify import GraphQLClient, InventoryChange, PriceChange, ShopifyError

TOKEN = "shpat_secret_token"


def cost(available=1000.0, requested=10):
    return {"cost": {"requestedQueryCost": requested, "throttleStatus": {"currentlyAvailable": available,
                                                                         "restoreRate": 100.0}}}  # fmt: skip


class Transport:
    """Scripted HTTP layer: returns queued responses and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, url, headers, body):
        self.requests.append((url, headers, json.loads(body)))
        return self.responses.pop(0)


def ok(data, **kw):
    return 200, {"data": data, "extensions": cost(**kw)}


def client(transport, sleeps=None):
    return GraphQLClient("demo.myshopify.com", TOKEN, "gid://shopify/Location/1", transport=transport,
                         sleep=(sleeps if sleeps is not None else []).append)  # fmt: skip


def test_retries_throttled_then_succeeds_and_hides_token():
    throttled = (200, {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]})
    t = Transport(throttled, (503, {}), ok({"x": 1}))
    sleeps = []
    c = client(t, sleeps)
    assert c.execute("{ x }") == {"x": 1}
    assert len(t.requests) == 3 and len(sleeps) == 2
    assert t.requests[0][0] == "https://demo.myshopify.com/admin/api/2026-10/graphql.json"
    assert TOKEN not in repr(c)


def test_waits_for_cost_budget():
    sleeps = []
    c = client(Transport(ok({}, available=50, requested=250), ok({})), sleeps)
    c.execute("{ a }")
    c.execute("{ b }")
    assert sleeps == [2.0]  # (250 - 50) / 100 per second


def test_gives_up_and_reports_graphql_errors():
    c = client(Transport(*[(429, {})] * 6))
    with pytest.raises(ShopifyError, match="gave up"):
        c.execute("{ x }")
    c = client(Transport((200, {"errors": [{"message": "Field 'nope' doesn't exist"}]})))
    with pytest.raises(ShopifyError, match="nope"):
        c.execute("{ nope }")


def test_fetch_variants_paginates():
    node = {"id": "v1", "sku": "A", "price": "9.99", "displayName": "A - Default", "product": {"id": "p1"},
            "inventoryItem": {"id": "i1", "unitCost": {"amount": "4.0"},
                              "inventoryLevel": {"quantities": [{"quantity": 3}]}}}  # fmt: skip
    bare = {**node, "inventoryItem": {"id": "i2", "unitCost": None, "inventoryLevel": None}}

    def page(nodes, more):
        return ok({"productVariants": {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "c1"}}})

    t = Transport(page([node], True), page([bare], False))
    variants = client(t).fetch_variants()
    assert [(v.sku, v.available, v.cost) for v in variants] == [("A", 3, Decimal("4.0")), ("A", None, None)]
    assert t.requests[1][2]["variables"]["after"] == "c1"


def test_set_inventory_batches_with_idempotency_key():
    changes = [InventoryChange(f"i{n}", n, n + 1) for n in range(300)]
    t = Transport(*[ok({"inventorySetQuantities": {"userErrors": []}})] * 2)
    client(t).set_inventory(changes)
    sizes = [len(r[2]["variables"]["input"]["quantities"]) for r in t.requests]
    assert sizes == [250, 50]
    first = t.requests[0][2]["variables"]
    assert first["input"]["quantities"][0] == {"inventoryItemId": "i0", "locationId": "gid://shopify/Location/1",
                                               "quantity": 1, "changeFromQuantity": 0}  # fmt: skip
    assert first["key"] != t.requests[1][2]["variables"]["key"]
    assert "@idempotent" in t.requests[0][2]["query"]


def test_update_prices_groups_by_product_and_surfaces_user_errors():
    bad = {"userErrors": [{"field": ["price"], "message": "bad"}]}
    t = Transport(
        ok({"productVariantsBulkUpdate": {"userErrors": []}}), ok({"productVariantsBulkUpdate": bad})
    )
    changes = [PriceChange("p1", "v1", Decimal("9.99")), PriceChange("p1", "v2", None, Decimal("3")),
               PriceChange("p2", "v3", Decimal("5"))]  # fmt: skip
    with pytest.raises(ShopifyError, match="bad"):
        client(t).update_prices(changes)
    assert t.requests[0][2]["variables"]["variants"] == [
        {"id": "v1", "price": "9.99"}, {"id": "v2", "inventoryItem": {"cost": "3"}}]  # fmt: skip


def test_from_env_requires_credentials(monkeypatch):
    monkeypatch.delenv("SHOPIFY_STORE_DOMAIN", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    with pytest.raises(ShopifyError, match="SHOPIFY_ACCESS_TOKEN"):
        GraphQLClient.from_env()
