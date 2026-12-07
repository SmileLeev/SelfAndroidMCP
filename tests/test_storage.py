from __future__ import annotations

from models.product import Product
from models.task import TaskContext, TaskStatus
from storage.cache import SqliteCache
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository


def test_product_upsert_updates_existing_record() -> None:
    database = Database(":memory:")
    repository = ProductRepository(database)

    first = Product(platform="taobao", product_id="123", title="A4打印纸", actual_price=79.9)
    repository.upsert(first)
    second = first.model_copy(update={"actual_price": 69.9, "price_verified": True})
    repository.upsert(second)

    assert repository.count() == 1
    stored = repository.list()
    assert len(stored) == 1
    assert stored[0].actual_price == 69.9
    assert stored[0].price_verified is True
    database.close()


def test_task_repository_roundtrip() -> None:
    database = Database(":memory:")
    repository = TaskRepository(database)
    context = TaskContext(platform="taobao", keyword="A4打印纸")
    context.update_status(TaskStatus.COLLECTING)

    repository.save(context)
    loaded = repository.load(context.task_id)

    assert loaded is not None
    assert loaded.status is TaskStatus.COLLECTING
    assert loaded.keyword == "A4打印纸"
    assert len(repository.list_unfinished()) == 1

    context.update_status(TaskStatus.COMPLETED)
    repository.save(context)
    assert repository.list_unfinished() == []
    database.close()


def test_cache_ttl() -> None:
    database = Database(":memory:")
    now = {"value": 1000.0}
    cache = SqliteCache(database, ttl_seconds=10, clock=lambda: now["value"])

    cache.set("k", {"price": 79.9})
    assert cache.get("k") == {"price": 79.9}

    now["value"] += 11
    assert cache.get("k") is None
    database.close()
