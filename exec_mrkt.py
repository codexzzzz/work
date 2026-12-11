import logging
import aiohttp
from config import settings
from exec_base import ExecutionResult, MarketAdapter
from tma_auth import tma_auth

logger = logging.getLogger(__name__)


class MrktAdapter(MarketAdapter):
    market_name = "mrkt"

    async def _request(self, method: str, path: str, json_body: dict = None, retry_auth: bool = True) -> dict:
        init_data = await tma_auth.get_init_data(
            bot_username=settings.MRKT_BOT_USERNAME,
            app_url="https://tgmrkt.io",
        )
        headers = {
            "Authorization": f"tma {init_data}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{settings.MRKT_API_BASE}{path}"
        async with aiohttp.ClientSession() as session:
            async with session.request(method, url, json=json_body, headers=headers, timeout=10) as resp:
                if resp.status == 401 and retry_auth:
                    await tma_auth.get_init_data(
                        bot_username=settings.MRKT_BOT_USERNAME,
                        app_url="https://tgmrkt.io",
                        force_refresh=True,
                    )
                    return await self._request(method, path, json_body, retry_auth=False)
                data = await resp.json()
                if resp.status >= 400:
                    raise RuntimeError(f"MRKT API {resp.status}: {data}")
                return data

    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            info = await self._request("GET", f"/gifts/{lot_id}")
            actual_price = float(info.get("price", max_price_ton))
            if actual_price > max_price_ton:
                return ExecutionResult(
                    False,
                    error=f"Проскальзывание на MRKT: {actual_price} > {max_price_ton} TON",
                )

            res = await self._request("POST", "/gifts/buy", {"id": lot_id, "price": actual_price})
            return ExecutionResult(
                True,
                tx_hash=str(res.get("tx_id") or res.get("id") or "mrkt_offchain_ok"),
                actual_price=actual_price,
            )
        except Exception as e:
            logger.error(f"MRKT buy error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            res = await self._request("POST", "/gifts/sell", {"id": lot_id, "price": price_ton})
            return ExecutionResult(True, tx_hash=str(res.get("id") or "listed"))
        except Exception as e:
            logger.error(f"MRKT list error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            await self._request("POST", "/gifts/cancel", {"id": lot_id})
            return ExecutionResult(True)
        except Exception as e:
            return ExecutionResult(False, error=str(e))

    async def get_status(self) -> dict:
        try:
            me = await self._request("GET", "/user/balance")
            return {"market": self.market_name, "connected": True, "balance": me.get("balance")}
        except Exception as e:
            return {"market": self.market_name, "connected": False, "error": str(e)}
