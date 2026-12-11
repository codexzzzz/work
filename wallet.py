import logging
from typing import Any, Optional
from tonutils.client import ToncenterV2Client
from tonutils.wallet import WalletV4R2
from config import settings
from db import db
from security import VaultCrypto

logger = logging.getLogger(__name__)


class WalletManager:
    def __init__(self):
        self._crypto = VaultCrypto(settings.WALLET_MASTER_PASSWORD)
        self._client = ToncenterV2Client(
            api_key=settings.TONCENTER_API_KEY or None,
            is_testnet=settings.IS_TESTNET,
        )
        self._wallet: Optional[WalletV4R2] = None
        self._address_str: Optional[str] = None

    async def load_from_db(self) -> bool:
        encrypted_seed = await db.get_secret("ton_wallet_seed")
        if not encrypted_seed:
            logger.warning("Сид-фраза кошелька ещё не задана в /dev.")
            return False
        try:
            mnemonic_str = self._crypto.decrypt(encrypted_seed)
            words = mnemonic_str.strip().split()
            wallet, _, _, _ = WalletV4R2.from_mnemonic(self._client, words)
            self._wallet = wallet
            self._address_str = wallet.address.to_str(is_bounceable=False)
            logger.info(f"TON кошелёк загружен: {self._address_str}")
            return True
        except Exception as e:
            logger.error(f"Ошибка расшифровки/инициализации кошелька: {e}")
            return False

    async def save_seed(self, mnemonic_phrase: str, actor: str) -> str:
        words = mnemonic_phrase.strip().split()
        if len(words) not in (12, 24):
            raise ValueError("Сид-фраза должна содержать 12 или 24 слова.")
        wallet, _, _, _ = WalletV4R2.from_mnemonic(self._client, words)
        addr = wallet.address.to_str(is_bounceable=False)

        encrypted = self._crypto.encrypt(" ".join(words))
        await db.set_secret("ton_wallet_seed", encrypted, actor)
        self._wallet = wallet
        self._address_str = addr
        return addr

    @property
    def is_ready(self) -> bool:
        return self._wallet is not None

    @property
    def address(self) -> str:
        return self._address_str or "Не настроен"

    async def get_balance_ton(self) -> float:
        if not self._wallet:
            if not await self.load_from_db():
                return 0.0
        try:
            balance_nano = await self._wallet.balance()
            return round(balance_nano / 1e9, 4)
        except Exception as e:
            logger.error(f"Ошибка получения баланса TON: {e}")
            return 0.0

    async def send_ton(self, destination: str, amount_ton: float, payload: Any = None) -> str:
        if not self._wallet:
            if not await self.load_from_db():
                raise RuntimeError("Кошелёк не инициализирован")
        tx_hash = await self._wallet.transfer(
            destination=destination,
            amount=amount_ton,
            body=payload,
        )
        return str(tx_hash)


wallet_manager = WalletManager()
