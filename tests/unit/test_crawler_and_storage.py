"""Unit tests for crawler components and storage."""

import pytest

from omniscrape.models import Product
from omniscrape.storage.duckdb_backend import DuckDBStorage
from omniscrape.storage.jsonl_backend import JSONLStorage


@pytest.mark.asyncio
async def test_jsonl_storage(tmp_path):
    file_path = tmp_path / "items.jsonl"
    storage = JSONLStorage(file_path=str(file_path))
    prod = Product(url="https://example.com/prod1", title="Test Item", price=19.99)
    await storage.write(prod)
    await storage.close()

    content = file_path.read_text(encoding="utf-8")
    assert "Test Item" in content
    assert "19.99" in content


@pytest.mark.asyncio
async def test_duckdb_storage(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    db_path = str(tmp_path / "items.duckdb")
    storage = DuckDBStorage(db_path=db_path, table_name="test_products")
    prod = Product(url="https://example.com/prod2", title="DuckDB Item", price=45.0)
    await storage.write(prod)
    await storage.close()

    con = duckdb.connect(db_path)
    res = con.execute("SELECT title, price FROM test_products").fetchall()
    con.close()
    assert len(res) == 1
    assert res[0][0] == "DuckDB Item"
    assert float(res[0][1]) == 45.0
