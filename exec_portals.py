import logging
import aiohttp
from config import settings
from exec_base import ExecutionResult, MarketAdapter
from tma_auth import tma_auth

logger = logging.getLogger(__name__)


class PortalsAdapter(MarketAdapter):
    market_name = "portals"

    async def _request(self, method: str, path: str, json_body: dict = None, retry_auth: bool = True) -> dict:
        init_data = await tma_auth.get_init_data(
            bot_username=settings.PORTALS_BOT_USERNAME,
            app_url="https://portal-market.com",
        )
        headers = {
            "Authorization": f"tma {init_data}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{settings.PORTALS_API_BASE}{path}"
        async with aiohttp.ClientSession() as session:
            async with session.request(method, url, json=json_body, headers=headers, timeout=10) as resp:
                if resp.status == 401 and retry_auth:
                    await tma_auth.get_init_data(
                        bot_username=settings.PORTALS_BOT_USERNAME,
                        app_url="https://portal-market.com",
                        force_refresh=True,
                    )
                    return await self._request(method, path, json_body, retry_auth=False)
                if resp.status >= 400:
                    text = await resp.text()
                    raise RuntimeError(f"Portals API {resp.status} ({path}): {text[:200]}")
                return await resp.json()

    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            search = await self._request("GET", f"/nfts/search?search={lot_id}&limit=5")
            items = search.get("results") or search.get("nfts") or []
            target = next((x for x in items if str(x.get("id")) == str(lot_id)), None)
            if target:
                actual_price = float(target.get("price", max_price_ton))
                if actual_price > max_price_ton:
                    return ExecutionResult(
                        False,
                        error=f"Проскальзывание на Portals: {actual_price} > {max_price_ton} TON",
                    )

            res = await self._request("POST", "/nfts/buy", {"nft_ids": [lot_id]})
            return ExecutionResult(
                True,
                tx_hash=str(res.get("tx_id") or res.get("id") or "portals_offchain_ok"),
                actual_price=max_price_ton,
            )
        except Exception as e:
            logger.error(f"Portals buy error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            res = await self._request("POST", "/nfts/list", {"nft_id": lot_id, "price": price_ton})
            return ExecutionResult(True, tx_hash=str(res.get("id") or "listed"))
        except Exception as e:
            logger.error(f"Portals list error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            await self._request("POST", "/nfts/delist", {"nft_id": lot_id})
            return ExecutionResult(True)
        except Exception as e:
            return ExecutionResult(False, error=str(e))

    async def get_status(self) -> dict:
        try:
            data = await self._request("GET", "/collections?limit=1")
            cols = len(data.get("collections") or [])
            return {"market": self.market_name, "connected": True, "balance": f"OK (API активен, колл.: {cols})"}
        except Exception as e:
            return {"market": self.market_name, "connected": False, "error": str(e)}
