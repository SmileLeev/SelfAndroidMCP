from __future__ import annotations

import io
import json

from mcp_server.server import McpServer
from mcp_server.shopping_tools import tool_specs
from models.product import Product, ProductDetail, now_cn
from models.recommendation import PurchaseEvidence
from models.sku import SKU
from tests.helpers import load_fixture
from tests.test_search_service import FakeAdapter, _service


class PurchaseAdapter(FakeAdapter):
    def get_product_list(self) -> list[Product]:
        return [
            Product(
                title=f"报价{product_id}",
                platform="taobao",
                product_id=product_id,
                source_ref=product_id,
            )
            for product_id in ("verified", "pending")
        ]

    def open_product(self, product_ref: str | None) -> bool:
        self.current_id = product_ref
        return super().open_product(product_ref)

    def get_product_detail(self) -> ProductDetail:
        evidence = {"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())}
        if self.current_id == "verified":
            evidence["link"] = PurchaseEvidence(status="confirmed", checked_at=now_cn())
        return ProductDetail(
            title=f"报价{self.current_id}",
            platform="taobao",
            product_id=self.current_id,
            product_url="https://example.com/item/" + str(self.current_id),
            shipping=2,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence=evidence,
        )

    def get_skus(self) -> list[SKU]:
        return [
            SKU(
                sku_id="a4",
                attributes={"规格": "A4"},
                selected=True,
                available=True,
                price=10,
                price_verified=True,
            )
        ]


def test_stdio_purchase_contract_keeps_pending_offers_out_of_verified_ranking() -> None:
    adapter = PurchaseAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "searchProducts",
                "arguments": {
                    "platforms": ["taobao", "jd"],
                    "keyword": "打印纸",
                    "purchase": {"sku": {"规格": "A4"}, "region": "测试地区"},
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "searchProducts",
                "arguments": {"platforms": ["taobao"], "keyword": "打印纸"},
            },
        },
    ]
    stdout = io.StringIO()
    server.serve(io.StringIO("\n".join(map(json.dumps, messages)) + "\n"), stdout)
    listing, result, legacy = map(json.loads, stdout.getvalue().splitlines())
    tool = next(tool for tool in listing["result"]["tools"] if tool["name"] == "searchProducts")
    assert "purchase" in tool["inputSchema"]["properties"]

    assert not result["result"]["isError"]
    purchase_result = json.loads(result["result"]["content"][0]["text"])
    assert [offer["product_id"] for offer in purchase_result["products"]] == ["verified"]
    (choice,) = purchase_result["purchase"]["choices"]
    assert (choice["rank"], choice["role"], choice["total"]) == (1, "lowest_verified_price", 12)
    (pending,) = purchase_result["purchase"]["pending"]
    assert pending["product"]["product_id"] == "pending"
    assert pending["missing"] == ["link"]
    assert "链接" in pending["checks"]["link"]
    assert purchase_result["purchase"]["coverage"]["jd"]["stop_reason"] == "adapter_not_registered"

    assert not legacy["result"]["isError"]
    assert "purchase" not in json.loads(legacy["result"]["content"][0]["text"])


def test_offline_quality_comparison_uses_actual_stdio_results() -> None:
    from decimal import Decimal

    from scripts.recommendation_metrics import (
        Budget,
        Comparison,
        OfferLabel,
        Prediction,
        Run,
        Sample,
        score,
    )

    def run(request: dict) -> Run:
        adapter = PurchaseAdapter(load_fixture("taobao_list.xml"))
        service, _, _ = _service(adapter)
        server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "searchProducts", "arguments": request},
        }
        output = io.StringIO()
        server.serve(io.StringIO(json.dumps(message) + "\n"), output)
        response = json.loads(output.getvalue())["result"]
        assert not response["isError"]
        payload = json.loads(response["content"][0]["text"], parse_float=Decimal)
        return Run(
            recommendations=[
                Prediction(offer_id=product["product_id"], total=product["actual_price"])
                for product in payload["products"]
            ],
            duration_ms=payload["duration_ms"],
        )

    request = {"platforms": ["taobao"], "keyword": "打印纸", "limit": 2, "verify_limit": 2}
    baseline = run(request)
    candidate = run(
        {
            **request,
            "purchase": {"sku": {"规格": "A4"}, "region": "测试地区", "scan_limit": 2},
        }
    )
    comparison = Comparison(
        budget=Budget(
            platforms={"taobao"},
            max_pages_per_platform=3,
            verify_attempts_per_platform=2,
            timeout_seconds=30,
        ),
        samples={
            "链接无法核实": Sample(
                offers={
                    "verified": OfferLabel(status="purchasable", total=Decimal("12")),
                    "pending": OfferLabel(status="unknown"),
                },
                baseline=baseline,
                candidate=candidate,
            ),
        },
    )
    old, new = score(comparison, "baseline"), score(comparison, "candidate")
    assert old["unverified_recommendations"]["numerator"] == 1
    assert new["unverified_recommendations"]["numerator"] == 0
    assert old["top3_purchasable_hits"] == new["top3_purchasable_hits"]
    assert old["lowest_verified_price_hits"] == new["lowest_verified_price_hits"]
    assert new["lowest_verified_price_hits"]["numerator"] == 1
