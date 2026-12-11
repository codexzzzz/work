import asyncio
import json
import logging
import time
from typing import Any, Callable, Coroutine, Dict, Optional
import aiohttp
import websockets
from config import settings

logger = logging.getLogger(__name__)

REST_BASE = "https://kartoshka.free/v1"
WS_URL = "wss://live.see.tg/v1/ws"


class SeeTGClient:
    def __init__(self, on_event: Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]):
        self.on_event = on_event
        self._running = False
        self._seen_events: Dict[str, float] = {}
        self._paused_402_until: float = 0.0
        self.last_event_ts: float = 0.0
        self.ws_connected: bool = False
        self.rest_calls_today: int = 0

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {settings.SEETG_TOKEN}",
            "Accept": "application/json",
        }

    def _is_duplicate(self, event_id: str) -> bool:
        now = time.time()
        if len(self._seen_events) > 5000:
            self._seen_events = {k: v for k, v in self._seen_events.items() if now - v < 300}
        if event_id in self._seen_events:
            return True
        self._seen_events[event_id] = now
        return False

    async def get_gift_info(self, gift_ref: str) -> Optional[Dict[str, Any]]:
        if time.time() < self._paused_402_until:
            logger.warning("REST see.tg на паузе после 402 Payment Required.")
            return None

        url = f"{REST_BASE}/gift/{gift_ref}"
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=self._headers(), timeout=10) as resp:
                self.rest_calls_today += 1
                if resp.status == 200:
                    return await resp.json()
                elif resp.status == 402:
                    self._paused_402_until = time.time() + 3600
                    logger.error("see.tg вернул 402: исчерпан бесплатный лимит или баланс TON.")
                    return None
                elif resp.status == 429:
                    retry_after = int(resp.headers.get("Retry-After", "5"))
                    logger.warning(f"see.tg 429 Too Many Requests, ждём {retry_after} сек.")
                    await asyncio.sleep(retry_after)
                    return None
                else:
                    text = await resp.text()
                    logger.error(f"see.tg REST ошибка {resp.status}: {text[:200]}")
                    return None

    async def run_ws(self):
        self._running = True
        backoff = 1.0

        while self._running:
            try:
                logger.info("Подключение к see.tg WebSocket...")
                async with websockets.connect(
                    WS_URL,
                    additional_headers=self._headers(),
                    ping_interval=25,
                    ping_timeout=15,
                ) as ws:
                    self.ws_connected = True
                    backoff = 1.0
                    await ws.send(json.dumps({"type": "subscribe", "events": ["all"]}))
                    logger.info("Подписка на see.tg WS активна.")

                    async for raw_msg in ws:
                        if not self._running:
                            break
                        try:
                            data = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            continue

                        event_id = str(data.get("event_id") or data.get("id") or hash(raw_msg))
                        if self._is_duplicate(event_id):
                            continue

                        self.last_event_ts = time.time()
                        await self.on_event(data)

            except websockets.exceptions.ConnectionClosed as e:
                self.ws_connected = False
                if e.code == 4008:
                    logger.warning("see.tg WS закрыт с кодом 4008 (таймаут/переподключение). Реконнект...")
                    backoff = 1.0
                else:
                    logger.warning(f"see.tg WS разорван (код {e.code}): {e.reason}. Реконнект через {backoff}с")
            except Exception as e:
                self.ws_connected = False
                logger.error(f"Ошибка WS see.tg: {e}. Реконнект через {backoff}с")

            if self._running:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    def stop(self):
        self._running = False
