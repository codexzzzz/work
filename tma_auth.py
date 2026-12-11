import logging
import time
from typing import Dict, Optional
from urllib.parse import unquote
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.messages import RequestWebViewRequest
from config import settings
from db import db
from security import VaultCrypto

logger = logging.getLogger(__name__)


class TelegramAuthProvider:
    def __init__(self):
        self._crypto = VaultCrypto(settings.WALLET_MASTER_PASSWORD)
        self._client: Optional[TelegramClient] = None
        self._init_data_cache: Dict[str, tuple[str, float]] = {}

    async def init_client(self) -> bool:
        if not settings.TG_API_ID or not settings.TG_API_HASH:
            logger.warning("TG_API_ID или TG_API_HASH не заданы в переменных окружения.")
            return False

        enc_session = await db.get_secret("telethon_string_session")
        if not enc_session:
            logger.warning("Сессия технического аккаунта ещё не подключена через /dev.")
            return False

        try:
            session_str = self._crypto.decrypt(enc_session)
            client = TelegramClient(
                StringSession(session_str),
                settings.TG_API_ID,
                settings.TG_API_HASH,
            )
            await client.connect()
            if not await client.is_user_authorized():
                logger.error("Сохранённая сессия Telethon не авторизована.")
                return False
            self._client = client
            me = await client.get_me()
            logger.info(f"Telethon аккаунт подключен: @{me.username or me.id}")
            return True
        except Exception as e:
            logger.error(f"Ошибка инициализации Telethon: {e}")
            return False

    async def save_session(self, session_string: str, actor: str):
        encrypted = self._crypto.encrypt(session_string)
        await db.set_secret("telethon_string_session", encrypted, actor)

    async def get_init_data(self, bot_username: str, app_url: str, force_refresh: bool = False) -> str:
        now = time.time()
        if not force_refresh and bot_username in self._init_data_cache:
            cached_data, exp = self._init_data_cache[bot_username]
            if now < exp:
                return cached_data

        if not self._client:
            ok = await self.init_client()
            if not ok:
                raise RuntimeError("Технический аккаунт Telegram не подключен. Настройте его в /dev.")

        bot_entity = await self._client.get_input_entity(bot_username)
        webview = await self._client(
            RequestWebViewRequest(
                peer=bot_entity,
                bot=bot_entity,
                platform="ios",
                url=app_url,
            )
        )
        fragment = webview.url.split("#", 1)[1]
        params = dict(item.split("=", 1) for item in fragment.split("&") if "=" in item)
        raw_init_data = unquote(params["tgWebAppData"])

        self._init_data_cache[bot_username] = (raw_init_data, now + 2700)
        return raw_init_data


tma_auth = TelegramAuthProvider()
