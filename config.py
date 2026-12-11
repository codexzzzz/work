from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    DATABASE_URL: str
    BOT_TOKEN: str
    DEV_WHITELIST: str = ""
    SEETG_TOKEN: str = ""

    TG_API_ID: int = 0
    TG_API_HASH: str = ""

    WALLET_MASTER_PASSWORD: str

    PORTALS_BOT_USERNAME: str = "portals_market_bot"
    PORTALS_API_BASE: str = "https://portal-market.com/api"
    MRKT_BOT_USERNAME: str = "mrkt"
    MRKT_API_BASE: str = "https://api.tgmrkt.io/api/v1"

    TONCENTER_API_KEY: str = ""
    IS_TESTNET: bool = False

    DEFAULT_PROFIT_MULTIPLIER: float = 1.15
    DEFAULT_MAX_TRADE_TON: float = 10.0
    DEFAULT_DAILY_LIMIT_TON: float = 50.0
    DEFAULT_GAS_RESERVE_TON: float = 0.08

    @property
    def whitelist_ids(self) -> List[int]:
        if not self.DEV_WHITELIST:
            return []
        return [int(x.strip()) for x in self.DEV_WHITELIST.split(",") if x.strip().isdigit()]


settings = Settings()
