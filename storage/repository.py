from __future__ import annotations

import hashlib
import json

from models.product import Product, now_cn
from models.task import TaskContext
from services.deduplicator import normalize_title
from storage.database import Database


def product_storage_id(product: Product) -> str:
    specifications = json.dumps(
        product.specifications, ensure_ascii=False, sort_keys=True, default=str
    )
    basis = product.product_id or f"{normalize_title(product.title)}|{specifications}"
    return hashlib.sha1(f"{product.platform}|{basis}".encode()).hexdigest()


def purchase_offer_storage_id(task_id: str, product: Product) -> str:
    """采购报价按任务隔离，避免核价结果覆盖通用缓存。"""
    if product.product_id:
        offer = ("product", product.product_id)
    else:
        offer = (
            "listing",
            product_storage_id(product),
            product.shop_name,
            product.display_price,
            None if product.shop_name else product.collected_at.isoformat(),
        )
    encoded = json.dumps(offer, ensure_ascii=False).encode()
    return f"purchase:{task_id}:{hashlib.sha256(encoded).hexdigest()}"


class ProductRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def upsert(self, product: Product, *, record_id: str | None = None) -> str:
        record_id = record_id or product_storage_id(product)
        timestamp = now_cn().isoformat()
        self.database.execute(
            """
            INSERT INTO products(
                id, platform, product_id, title, display_price, actual_price,
                unit_price, sales, price_verified, product_json, collected_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                display_price = excluded.display_price,
                actual_price = excluded.actual_price,
                unit_price = excluded.unit_price,
                sales = excluded.sales,
                price_verified = excluded.price_verified,
                product_json = excluded.product_json,
                updated_at = excluded.updated_at
            """,
            (
                record_id,
                product.platform,
                product.product_id,
                product.title,
                product.display_price,
                product.actual_price,
                product.unit_price,
                product.sales,
                int(product.price_verified),
                product.model_dump_json(),
                product.collected_at.isoformat(),
                timestamp,
            ),
        )
        return record_id

    def upsert_many(self, products: list[Product]) -> int:
        for product in products:
            self.upsert(product)
        return len(products)

    def list(self, platform: str | None = None, limit: int = 100) -> list[Product]:
        if platform:
            rows = self.database.query(
                "SELECT product_json FROM products WHERE platform = ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (platform, limit),
            )
        else:
            rows = self.database.query(
                "SELECT product_json FROM products ORDER BY updated_at DESC LIMIT ?", (limit,)
            )
        return [Product.model_validate_json(row["product_json"]) for row in rows]

    def get_many(self, ids: list[str]) -> list[Product]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = self.database.query(
            f"SELECT id, product_json FROM products WHERE id IN ({placeholders})", tuple(ids)
        )
        products = {row["id"]: Product.model_validate_json(row["product_json"]) for row in rows}
        return [products[key] for key in dict.fromkeys(ids) if key in products]

    def delete_many(self, ids: list[str]) -> int:
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        cursor = self.database.execute(
            f"DELETE FROM products WHERE id IN ({placeholders})", tuple(ids)
        )
        return cursor.rowcount

    def count(self, platform: str | None = None) -> int:
        if platform:
            rows = self.database.query(
                "SELECT COUNT(*) AS total FROM products WHERE platform = ?", (platform,)
            )
        else:
            rows = self.database.query("SELECT COUNT(*) AS total FROM products")
        return int(rows[0]["total"])


class TaskRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, context: TaskContext) -> None:
        self.database.execute(
            """
            INSERT INTO tasks(task_id, platform, keyword, status, payload_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                status = excluded.status,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (
                context.task_id,
                context.platform,
                context.keyword,
                context.status.value,
                context.model_dump_json(),
                now_cn().isoformat(),
            ),
        )

    def load(self, task_id: str) -> TaskContext | None:
        rows = self.database.query(
            "SELECT payload_json FROM tasks WHERE task_id = ?", (task_id,)
        )
        if not rows:
            return None
        return TaskContext.model_validate_json(rows[0]["payload_json"])

    def list_unfinished(self, limit: int = 50) -> list[TaskContext]:
        rows = self.database.query(
            "SELECT payload_json FROM tasks WHERE status NOT IN ('completed', 'failed') "
            "ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [TaskContext.model_validate_json(row["payload_json"]) for row in rows]

    def list_all(self, limit: int = 50) -> list[TaskContext]:
        rows = self.database.query(
            "SELECT payload_json FROM tasks ORDER BY updated_at DESC LIMIT ?", (limit,)
        )
        return [TaskContext.model_validate_json(row["payload_json"]) for row in rows]
