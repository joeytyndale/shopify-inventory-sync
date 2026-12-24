import json
from decimal import Decimal

import pytest

from shopify_inventory_sync.feed import (
    Mapping,
    PriceRule,
    load_mapping,
    parse_feed,
    read_records,
    round_price,
)

D = Decimal


@pytest.mark.parametrize(
    ("price", "ending", "expected"),
    [("12.10", "0.99", "12.99"), ("12.00", "0.99", "12.99"), ("12.995", "0.99", "13.99"),
     ("12.991", "0.99", "12.99"), ("7.30", "0.49", "7.49"), ("7.333", None, "7.33")],
)  # fmt: skip
def test_round_price(price, ending, expected):
    assert round_price(D(price), None if ending is None else D(ending)) == D(expected)


def mapping(**kw):
    base = dict(
        supplier="s",
        columns={"sku": "sku", "quantity": "qty", "cost": "cost", "map": "map", "category": "cat",
                 "discontinued": "status"},
        default_markup=D("2"),
        rounding=D("0.99"),
    )  # fmt: skip
    base.update(kw)
    return Mapping(**base)


def test_markup_rules_first_match_wins_and_map_is_a_floor():
    m = mapping(rules=[PriceRule(D("3"), category="Tents"), PriceRule(D("2.5"), max_cost=D("10"))])
    rows = [
        {"sku": "a", "qty": "5", "cost": "20", "cat": "Tents"},  # 60 -> 60.99
        {"sku": "b", "qty": "5", "cost": "8", "cat": "Misc"},  # 20 -> 20.99
        {"sku": "c", "qty": "5", "cost": "20", "cat": "Misc"},  # 40 -> 40.99
        {"sku": "d", "qty": "5", "cost": "20", "map": "49.95"},  # below MAP -> MAP
        {"sku": "e", "qty": "5", "map": "15"},  # MAP only
        {"sku": "f", "qty": "5"},  # no price info
    ]
    items, warnings = parse_feed(rows, m)
    assert {k: v.price for k, v in items.items()} == {
        "A": D("60.99"), "B": D("20.99"), "C": D("40.99"), "D": D("49.95"), "E": D("15.00"), "F": None,
    }  # fmt: skip
    assert warnings == []


def test_buffer_discontinued_prefix_and_bad_rows():
    m = mapping(stock_buffer=2, sku_prefix="X-", discontinued_values={"disc"})
    rows = [
        {"sku": " ab1 ", "qty": "10"},
        {"sku": "ab2", "qty": "1"},
        {"sku": "ab3", "qty": "50", "status": "DISC"},
        {"sku": "", "qty": "3"},
        {"sku": "ab4", "qty": "lots"},
        {"sku": "ab1", "qty": "4"},
    ]
    items, warnings = parse_feed(rows, m)
    assert {k: (v.quantity, v.discontinued) for k, v in items.items()} == {
        "X-AB1": (2, False), "X-AB2": (0, False), "X-AB3": (0, True),
    }  # fmt: skip
    assert len(warnings) == 3
    assert "'lots' is not a number" in warnings[1]


def test_json_feed_and_json_mapping(tmp_path):
    (tmp_path / "feed.json").write_text(json.dumps({"meta": {}, "products": [{"code": "Z1", "stock": 3}]}))
    (tmp_path / "map.json").write_text(json.dumps({"columns": {"sku": "code", "quantity": "stock"}}))
    m = load_mapping(tmp_path / "map.json")
    items, _ = parse_feed(read_records(tmp_path / "feed.json"), m)
    assert items["Z1"].quantity == 3 and items["Z1"].price is None


def test_mapping_requires_sku_and_quantity(tmp_path):
    (tmp_path / "m.toml").write_text('[columns]\nsku = "Item"\n')
    with pytest.raises(ValueError, match="columns.quantity"):
        load_mapping(tmp_path / "m.toml")


def test_example_mapping_loads(examples):
    m = load_mapping(examples / "mapping.toml")
    assert m.sku_prefix == "RL-" and m.stock_buffer == 2 and len(m.rules) == 2
