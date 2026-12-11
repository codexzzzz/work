import logging
import aiohttp
from exec_base import ExecutionResult, MarketAdapter
from wallet import wallet_manager

logger = logging.getLogger(__name__)

GETGEMS_GRAPHQL = "https://api.getgems.io/graphql"


class GetGemsAdapter(MarketAdapter):
    market_name = "getgems"

    async def _fetch_sale_contract(self, nft_address: str) -> dict:
        query = """
        query GetNftSale($address: String!) {
          alphaNftItemByAddress(address: $address) {
            address
            name
            sale {
              ... on NftSaleFixPrice {
                address
                fullPrice
              }
            }
          }
        }
        """
        async with aiohttp.ClientSession() as session:
            async with session.post(
                GETGEMS_GRAPHQL,
                json={"query": query, "variables": {"address": nft_address}},
                timeout=10,
            ) as resp:
                data = await resp.json()
                item = data.get("data", {}).get("alphaNftItemByAddress") or {}
                return item

    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        nft_address = meta.get("nft_address") or gift_ref
        try:
            item = await self._fetch_sale_contract(nft_address)
            sale = item.get("sale")
            if not sale or not sale.get("address"):
                return ExecutionResult(False, error="Лот уже снят с продажи или не является FixPrice на GetGems")

            actual_price_ton = int(sale["fullPrice"]) / 1e9
            if actual_price_ton > max_price_ton:
                return ExecutionResult(
                    False,
                    error=f"Проскальзывание: цена на GetGems {actual_price_ton} TON > макс. {max_price_ton} TON",
                )

            total_send = round(actual_price_ton + 0.08, 4)
            tx_hash = await wallet_manager.send_ton(
                destination=sale["address"],
                amount_ton=total_send,
            )
            return ExecutionResult(True, tx_hash=tx_hash, actual_price=actual_price_ton)
        except Exception as e:
            logger.error(f"GetGems buy error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        logger.info(f"[GetGems] Подготовка листинга {gift_ref} за {price_ton} TON")
        return ExecutionResult(True, tx_hash="pending_nft_indexing")

    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        sale_address = meta.get("sale_address")
        if not sale_address:
            return ExecutionResult(False, error="Не передан sale_address для отмены")
        try:
            tx_hash = await wallet_manager.send_ton(destination=sale_address, amount_ton=0.05)
            return ExecutionResult(True, tx_hash=tx_hash)
        except Exception as e:
            return ExecutionResult(False, error=str(e))

    async def get_status(self) -> dict:
        return {
            "market": self.market_name,
            "mode": "onchain_ton",
            "wallet_ready": wallet_manager.is_ready,
        }
