from conftest import FakeClient, variant

from shopify_inventory_sync.cli import main
from shopify_inventory_sync.shopify import SnapshotClient


def test_example_dry_run(examples, capsys):
    code = main([str(examples / "supplier_feed.csv"), "-m", str(examples / "mapping.toml"),
                 "--from-snapshot", str(examples / "shopify_snapshot.json")])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "Inventory changes: 4   Price/cost changes: 6   Missing from feed: 2   Not in Shopify: 1" in out
    assert "RL-STV-CAN" in out and "discontinued" in out
    assert "Dry run: nothing was changed" in out


def test_apply_pushes_through_client(examples, capsys):
    snapshot = SnapshotClient(examples / "shopify_snapshot.json")
    fake = FakeClient(snapshot.fetch_variants())
    code = main(
        [str(examples / "supplier_feed.csv"), "-m", str(examples / "mapping.toml"), "--apply"], client=fake
    )
    assert code == 0
    assert len(fake.inventory_calls[0]) == 4 and len(fake.price_calls[0]) == 6
    assert "Applied 4 inventory and 6 price update(s)." in capsys.readouterr().out


def test_dry_run_never_writes(tmp_path):
    (tmp_path / "f.csv").write_text("sku,qty\nA,9\n")
    (tmp_path / "m.toml").write_text('[columns]\nsku = "sku"\nquantity = "qty"\n')
    fake = FakeClient([variant("A", available=1)])
    assert main([str(tmp_path / "f.csv"), "-m", str(tmp_path / "m.toml")], client=fake) == 0
    assert fake.inventory_calls == [] and fake.price_calls == []


def test_apply_rejects_snapshot(examples, capsys):
    import pytest

    with pytest.raises(SystemExit):
        main([str(examples / "supplier_feed.csv"), "-m", str(examples / "mapping.toml"), "--apply",
              "--from-snapshot", str(examples / "shopify_snapshot.json")])  # fmt: skip
    assert "needs a live store" in capsys.readouterr().err


def test_missing_credentials_is_a_clean_error(examples, monkeypatch, capsys):
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    assert main([str(examples / "supplier_feed.csv"), "-m", str(examples / "mapping.toml")]) == 2
    assert "SHOPIFY_ACCESS_TOKEN" in capsys.readouterr().err
