"""Shopify access behind a small interface: a live Admin GraphQL client and an offline snapshot."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

API_VERSION = "2026-10"
INVENTORY_BATCH = 250


@dataclass
class Variant:
    id: str
    product_id: str
    title: str
    sku: str
    price: Decimal
    cost: Decimal | None
    inventory_item_id: str
    available: int | None  # None when the item isn't stocked at the location


@dataclass
class InventoryChange:
    inventory_item_id: str
    old: int | None
    new: int


@dataclass
class PriceChange:
    product_id: str
    variant_id: str
    price: Decimal | None = None
    cost: Decimal | None = None


class ShopifyClient(Protocol):
    location_id: str

    def fetch_variants(self) -> list[Variant]: ...
    def set_inventory(self, changes: list[InventoryChange]) -> None: ...
    def update_prices(self, changes: list[PriceChange]) -> None: ...


class SnapshotClient:
    """Reads variants from a JSON snapshot so dry runs work offline. Cannot apply changes."""

    def __init__(self, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        self.location_id = data["location_id"]
        self._variants = [
            Variant(
                **{
                    **v,
                    "price": Decimal(str(v["price"])),
                    "cost": None if v.get("cost") is None else Decimal(str(v["cost"])),
                }
            )
            for v in data["variants"]
        ]

    def fetch_variants(self) -> list[Variant]:
        return list(self._variants)

    def set_inventory(self, changes: list[InventoryChange]) -> None:
        raise RuntimeError("a snapshot is read-only; drop --from-snapshot to apply")

    update_prices = set_inventory


class ShopifyError(RuntimeError):
    pass


Transport = Callable[[str, dict[str, str], bytes], tuple[int, dict]]


def urllib_transport(url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {}


VARIANTS_QUERY = """
query Variants($after: String, $location: ID!) {
  productVariants(first: 250, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id sku price displayName
      product { id }
      inventoryItem {
        id unitCost { amount }
        inventoryLevel(locationId: $location) { quantities(names: ["available"]) { quantity } }
      }
    }
  }
}"""

SET_INVENTORY = """
mutation Set($input: InventorySetQuantitiesInput!, $key: String!) {
  inventorySetQuantities(input: $input) @idempotent(key: $key) { userErrors { field message code } }
}"""

UPDATE_PRICES = """
mutation Prices($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) { userErrors { field message } }
}"""


class GraphQLClient:
    """Admin GraphQL client that paces itself on the cost bucket and retries throttled calls."""

    def __init__(
        self,
        shop: str,
        token: str,
        location_id: str | None = None,
        api_version: str = API_VERSION,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 5,
    ):
        self._url = f"https://{shop}/admin/api/{api_version}/graphql.json"
        self._token = token
        self._transport = transport
        self._sleep = sleep
        self._max_retries = max_retries
        self._available = self._restore = None
        self._last_cost = 0.0
        self.location_id = location_id or self._primary_location()

    @classmethod
    def from_env(cls, **kwargs) -> GraphQLClient:
        shop, token = os.environ.get("SHOPIFY_STORE_DOMAIN"), os.environ.get("SHOPIFY_ACCESS_TOKEN")
        if not shop or not token:
            raise ShopifyError("set SHOPIFY_STORE_DOMAIN and SHOPIFY_ACCESS_TOKEN")
        version = os.environ.get("SHOPIFY_API_VERSION", API_VERSION)
        return cls(shop, token, os.environ.get("SHOPIFY_LOCATION_ID"), version, **kwargs)

    def __repr__(self) -> str:  # never expose the token
        return f"GraphQLClient({self._url!r})"

    def execute(self, query: str, variables: dict | None = None) -> dict:
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        headers = {"Content-Type": "application/json", "X-Shopify-Access-Token": self._token}
        for attempt in range(self._max_retries + 1):
            self._wait_for_budget()
            status, payload = self._transport(self._url, headers, body)
            self._track_cost(payload)
            throttled = any(
                e.get("extensions", {}).get("code") == "THROTTLED" for e in payload.get("errors", [])
            )
            if status == 429 or status >= 500 or throttled:
                if attempt < self._max_retries:
                    self._sleep(min(2**attempt, 30))
                    continue
                raise ShopifyError(f"gave up after {attempt + 1} attempts (HTTP {status})")
            if status != 200:
                raise ShopifyError(f"HTTP {status} from Shopify")
            if payload.get("errors"):
                raise ShopifyError("; ".join(e.get("message", "?") for e in payload["errors"]))
            return payload["data"]
        raise AssertionError("unreachable")

    def _track_cost(self, payload: dict) -> None:
        cost = payload.get("extensions", {}).get("cost")
        if cost:
            status = cost["throttleStatus"]
            self._available, self._restore = status["currentlyAvailable"], status["restoreRate"]
            self._last_cost = cost.get("requestedQueryCost", self._last_cost)

    def _wait_for_budget(self) -> None:
        if self._available is not None and self._restore and self._available < self._last_cost:
            self._sleep((self._last_cost - self._available) / self._restore)

    def _primary_location(self) -> str:
        data = self.execute("{ locations(first: 1) { nodes { id } } }")
        nodes = data["locations"]["nodes"]
        if not nodes:
            raise ShopifyError("store has no locations")
        return nodes[0]["id"]

    def fetch_variants(self) -> list[Variant]:
        variants, after = [], None
        while True:
            page = self.execute(VARIANTS_QUERY, {"after": after, "location": self.location_id})
            conn = page["productVariants"]
            for node in conn["nodes"]:
                item = node["inventoryItem"]
                level = item.get("inventoryLevel")
                cost = (item.get("unitCost") or {}).get("amount")
                variants.append(
                    Variant(
                        id=node["id"],
                        product_id=node["product"]["id"],
                        title=node["displayName"],
                        sku=node.get("sku") or "",
                        price=Decimal(node["price"]),
                        cost=None if cost is None else Decimal(cost),
                        inventory_item_id=item["id"],
                        available=level["quantities"][0]["quantity"] if level else None,
                    )
                )
            if not conn["pageInfo"]["hasNextPage"]:
                return variants
            after = conn["pageInfo"]["endCursor"]

    def set_inventory(self, changes: list[InventoryChange]) -> None:
        for start in range(0, len(changes), INVENTORY_BATCH):
            batch = changes[start : start + INVENTORY_BATCH]
            quantities = [
                {
                    "inventoryItemId": c.inventory_item_id,
                    "locationId": self.location_id,
                    "quantity": c.new,
                    "changeFromQuantity": c.old,  # compare-and-swap: fails if stock moved since the read
                }
                for c in batch
            ]
            variables = {
                "input": {"name": "available", "reason": "correction", "quantities": quantities},
                "key": str(uuid.uuid4()),  # same key on retries, so a batch is applied at most once
            }
            data = self.execute(SET_INVENTORY, variables)
            _raise_user_errors(data["inventorySetQuantities"])

    def update_prices(self, changes: list[PriceChange]) -> None:
        by_product: dict[str, list[dict]] = {}
        for c in changes:
            variant: dict = {"id": c.variant_id}
            if c.price is not None:
                variant["price"] = str(c.price)
            if c.cost is not None:
                variant["inventoryItem"] = {"cost": str(c.cost)}
            by_product.setdefault(c.product_id, []).append(variant)
        for product_id, variants in by_product.items():
            data = self.execute(UPDATE_PRICES, {"productId": product_id, "variants": variants})
            _raise_user_errors(data["productVariantsBulkUpdate"])


def _raise_user_errors(result: dict) -> None:
    if result.get("userErrors"):
        raise ShopifyError("; ".join(e["message"] for e in result["userErrors"]))


def snapshot_json(location_id: str, variants: list[Variant]) -> str:
    """Serialize live variants in the --from-snapshot format (used by --save-snapshot)."""
    rows = [
        {**asdict(v), "price": str(v.price), "cost": None if v.cost is None else str(v.cost)}
        for v in variants
    ]
    return json.dumps({"location_id": location_id, "variants": rows}, indent=2) + "\n"
