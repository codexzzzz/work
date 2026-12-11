from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass
class ExecutionResult:
    success: bool
    tx_hash: Optional[str] = None
    error: Optional[str] = None
    actual_price: Optional[float] = None


class MarketAdapter(ABC):
    market_name: str

    @abstractmethod
    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        pass

    @abstractmethod
    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        pass

    @abstractmethod
    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        pass

    @abstractmethod
    async def get_status(self) -> dict:
        pass
