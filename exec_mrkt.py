import asyncio
import logging
import time
import aiohttp
from config import settings
from exec_base import ExecutionResult, MarketAdapter
from tma_auth import tma_auth

logger = logging.getLogger(__name__)


class MrktAdapter(MarketAdapter):
    market_name = "mrkt"

    def __init__(self):
        self._bearer_token: str = ""
        self._token_exp: float = 0.0

    def _base_headers(self, token: str = "") -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://tgmrkt.io",
            "Referer": "https://tgmrkt.io/",
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
        }
        if token:
            headers["Authorization"] = token
        return headers

    async def _get_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if not force_refresh and self._bearer_token and now < self._token_exp:
            return self._bearer_token

        init_data = await tma_auth.get_init_data(
            bot_username=settings.MRKT_BOT_USERNAME,
            app_url="https://tgmrkt.io",
            force_refresh=force_refresh,
        )
        url = f"{settings.MRKT_API_BASE}/auth"
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json={"data": init_data},
                headers=self._base_headers(),
                timeout=10,
            ) as resp:
                if resp.status >= 400:
                    text = await resp.text()
                    raise RuntimeError(f"MRKT auth {resp.status}: {text[:200]}")
                data = await resp.json()
                token = data.get("token")
                if not token:
                    raise RuntimeError(f"MRKT auth не вернул token: {data}")
                self._bearer_token = token
                self._token_exp = now + 3600
                return token

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict = None,
        retry_auth: bool = True,
        retry_429: bool = True,
    ) -> dict:
        token = await self._get_token(force_refresh=False)
        url = f"{settings.MRKT_API_BASE}{path}"
        async with aiohttp.ClientSession() as session:
            async with session.request(
                method,
                url,
                json=json_body,
                headers=self._base_headers(token),
                timeout=10,
            ) as resp:
                if resp.status == 401 and retry_auth:
                    await self._get_token(force_refresh=True)
                    return await self._request(method, path, json_body, retry_auth=False, retry_429=retry_429)
                if resp.status == 429 and retry_429:
                    await asyncio.sleep(1.5)
                    return await self._request(method, path, json_body, retry_auth=retry_auth, retry_429=False)
                if resp.status >= 400:
                    text = await resp.text()
                    raise RuntimeError(f"MRKT API {resp.status} ({path}): {text[:200]}")
                return await resp.json()

    async def buy(self, gift_ref: str, max_price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            search_payload = {
                "collectionNames": [],
                "modelNames": [],
                "backdropNames": [],
                "symbolNames": [],
                "ordering": "Price",
                "lowToHigh": True,
                "maxPrice": int(max_price_ton * 1e9),
                "minPrice": None,
                "mintable": None,
                "number": None,
                "count": 20,
                "cursor": "",
                "query": str(lot_id),
                "promotedFirst": False,
            }
            saling = await self._request("POST", "/gifts/saling", search_payload)
            gifts = saling.get("gifts") or []
            target = next((g for g in gifts if str(g.get("id")) == str(lot_id) or str(g.get("giftId")) == str(lot_id)), None)
            if target:
                raw_price = float(target.get("salePrice") or target.get("price") or 0)
                actual_price = raw_price / 1e9 if raw_price > 10000 else raw_price
                if actual_price > max_price_ton:
                    return ExecutionResult(False, error=f"Проскальзывание MRKT: {actual_price} > {max_price_ton} TON")

            res = await self._request("POST", "/gifts/buy", {"giftIds": [lot_id]})
            return ExecutionResult(
                True,
                tx_hash=str(res.get("tx_id") or res.get("id") or "mrkt_offchain_ok"),
                actual_price=max_price_ton,
            )
        except Exception as e:
            logger.error(f"MRKT buy error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def list_for_sale(self, gift_ref: str, price_ton: float, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            price_nano = int(round(price_ton * 1e9))
            res = await self._request("POST", "/gifts/sale", {"giftIds": [lot_id], "price": price_nano})
            return ExecutionResult(True, tx_hash=str(res.get("id") or "listed"))
        except Exception as e:
            logger.error(f"MRKT list error ({gift_ref}): {e}")
            return ExecutionResult(False, error=str(e))

    async def cancel_listing(self, gift_ref: str, meta: dict) -> ExecutionResult:
        try:
            lot_id = meta.get("market_lot_id") or gift_ref
            await self._request("POST", "/gifts/unsale", {"giftIds": [lot_id]})
            return ExecutionResult(True)
        except Exception as e:
            return ExecutionResult(False, error=str(e))

    async def get_status(self) -> dict:
        try:
            await self._get_token()
            return {"market": self.market_name, "connected": True, "balance": "OK (Токен активен)"}
        except Exception as e:
            return {"market": self.market_name, "connected": False, "error": str(e)}
