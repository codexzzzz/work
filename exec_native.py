import logging
from exec_base import ExecutionResult, MarketAdapter

logger = logging.getLogger(__name__)


class NativeMarketAdapter(MarketAdapter):
    market_name = "native"

    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        return ExecutionResult(
            False,
            error="Нативный маркет работает только в режиме мониторинга/dry-run",
        )

    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        return ExecutionResult(False, error="Нативный маркет: листинг только вручную")

    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        return ExecutionResult(False, error="Нативный маркет: отмена только вручную")

    async def get_status(self) -> dict:
        return {"market": self.market_name, "mode": "monitor_only"}
