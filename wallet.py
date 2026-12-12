import logging
from typing import Any, Optional, Union
from tonutils.client import ToncenterClient
from tonutils.wallet import WalletV4R2, WalletV5R1
from config import settings
from db import db
from security import VaultCrypto

logger = logging.getLogger(__name__)


class WalletManager:
    def __init__(self):
        self._crypto = VaultCrypto(settings.WALLET_MASTER_PASSWORD)
        self._client = ToncenterClient(
            api_key=settings.TONCENTER_API_KEY or None,
            is_testnet=settings.IS_TESTNET,
        )
        self._wallet: Optional[Union[WalletV4R2, WalletV5R1]] = None
        self._address_str: Optional[str] = None
        self._version_label: str = "V4R2 (BIP-39)"

    def _derive_wallets(self, words: list[str]) -> tuple[WalletV4R2, WalletV5R1]:
        """Создаёт кошельки V4R2 и W5 по стандарту BIP-39 (как в Trust Wallet)."""
        if hasattr(WalletV4R2, "from_bip39_mnemonic"):
            w_v4, _, _, _ = WalletV4R2.from_bip39_mnemonic(self._client, words)
            w_w5, _, _, _ = WalletV5R1.from_bip39_mnemonic(self._client, words)
        else:
            w_v4, _, _, _ = WalletV4R2.from_mnemonic(self._client, words, is_bip39=True)
            w_w5, _, _, _ = WalletV5R1.from_mnemonic(self._client, words, is_bip39=True)
        return w_v4, w_w5

    async def _select_active_wallet(self, words: list[str]) -> None:
        w_v4, w_w5 = self._derive_wallets(words)

        # Проверяем баланс на V4R2 и W5, чтобы автоматически выбрать активный в Trust Wallet
        bal_v4 = 0
        bal_w5 = 0
        try:
            bal_v4 = await w_v4.get_balance()
        except Exception:
            pass
        try:
            bal_w5 = await w_w5.get_balance()
        except Exception:
            pass

        if bal_w5 > 0 and bal_v4 == 0:
            self._wallet = w_w5
            self._version_label = "W5 (BIP-39)"
        else:
            self._wallet = w_v4
            self._version_label = "V4R2 (BIP-39)"

        self._address_str = self._wallet.address.to_str(is_bounceable=False)

    async def load_from_db(self) -> bool:
        encrypted_seed = await db.get_secret("ton_wallet_seed")
        if not encrypted_seed:
            logger.warning("Сид-фраза кошелька ещё не задана в /dev.")
            return False
        try:
            mnemonic_str = self._crypto.decrypt(encrypted_seed)
            words = mnemonic_str.strip().split()
            await self._select_active_wallet(words)
            logger.info(f"TON кошелёк загружен [{self._version_label}]: {self._address_str}")
            return True
        except Exception as e:
            logger.error(f"Ошибка расшифровки/инициализации кошелька: {e}")
            return False

    async def save_seed(self, mnemonic_phrase: str, actor: str) -> str:
        words = mnemonic_phrase.strip().split()
        if len(words) not in (12, 24):
            raise ValueError("Сид-фраза должна содержать 12 или 24 слова.")

        await self._select_active_wallet(words)

        encrypted = self._crypto.encrypt(" ".join(words))
        await db.set_secret("ton_wallet_seed", encrypted, actor)
        return f"{self._address_str} ({self._version_label})"

    @property
    def is_ready(self) -> bool:
        return self._wallet is not None

    @property
    def address(self) -> str:
        if not self._address_str:
            return "Не настроен"
        return f"{self._address_str} [{self._version_label}]"

    async def get_balance_ton(self) -> float:
        if not self._wallet:
            if not await self.load_from_db():
                return 0.0
        try:
            balance_nano = await self._wallet.get_balance()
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
