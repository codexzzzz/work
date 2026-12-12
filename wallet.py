import hashlib
import hmac
import logging
import re
import struct
from typing import Any, Optional, Union
from tonutils.client import ToncenterClient
from tonutils.wallet import WalletV4R2, WalletV5R1
from config import settings
from db import db
from security import VaultCrypto

logger = logging.getLogger(__name__)


def _clean_mnemonic_words(raw_phrase: str) -> list[str]:
    """Очищает сид-фразу от нумерации (1. word), лишних пробелов, переносов строк и приводим к нижнему регистру."""
    cleaned = re.sub(r"\b\d+[\.\)\:\-]?\s*", " ", raw_phrase.lower())
    words = [w.strip() for w in cleaned.split() if w.strip().isalpha()]
    return words


def _bip39_to_ton_private_key(words: list[str]) -> bytes:
    """Вычисляет 32-байтовый приватный ключ Ed25519 по стандарту Trust Wallet (BIP-39 -> SLIP-0010 m/44'/607'/0')."""
    mnemonic = " ".join(words).encode("utf-8")
    seed = hashlib.pbkdf2_hmac("sha512", mnemonic, b"mnemonic", 2048)

    I = hmac.new(b"ed25519 seed", seed, hashlib.sha512).digest()
    key, chain_code = I[:32], I[32:]

    for index in (44, 607, 0):
        data = b"\x00" + key + struct.pack(">I", index | 0x80000000)
        I = hmac.new(chain_code, data, hashlib.sha512).digest()
        key, chain_code = I[:32], I[32:]

    return key


def _build_wallet(wallet_cls, client, priv_key: bytes):
    """Создаёт экземпляр кошелька из 32-байтового приватного ключа независимо от версии tonutils."""
    try:
        res = wallet_cls.from_private_key(client, priv_key)
    except TypeError:
        res = wallet_cls.from_private_key(client, priv_key.hex())
    return res[0] if isinstance(res, tuple) else res


class WalletManager:
    def __init__(self):
        self._crypto = VaultCrypto(settings.WALLET_MASTER_PASSWORD)
        self._client = ToncenterClient(
            api_key=settings.TONCENTER_API_KEY or None,
            is_testnet=settings.IS_TESTNET,
        )
        self._wallet: Optional[Union[WalletV4R2, WalletV5R1]] = None
        self._address_str: Optional[str] = None
        self._version_label: str = "V4R2 (Trust Wallet)"

    def _derive_wallets(self, words: list[str]) -> tuple[WalletV4R2, WalletV5R1]:
        priv_key = _bip39_to_ton_private_key(words)
        w_v4 = _build_wallet(WalletV4R2, self._client, priv_key)
        w_w5 = _build_wallet(WalletV5R1, self._client, priv_key)
        return w_v4, w_w5

    async def _select_active_wallet(self, words: list[str]) -> None:
        w_v4, w_w5 = self._derive_wallets(words)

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
            self._version_label = "W5 (Trust Wallet)"
        else:
            self._wallet = w_v4
            self._version_label = "V4R2 (Trust Wallet)"

        self._address_str = self._wallet.address.to_str(is_bounceable=False)

    async def load_from_db(self) -> bool:
        encrypted_seed = await db.get_secret("ton_wallet_seed")
        if not encrypted_seed:
            logger.warning("Сид-фраза кошелька ещё не задана в /dev.")
            return False
        try:
            mnemonic_str = self._crypto.decrypt(encrypted_seed)
            words = _clean_mnemonic_words(mnemonic_str)
            await self._select_active_wallet(words)
            logger.info(f"TON кошелёк загружен [{self._version_label}]: {self._address_str}")
            return True
        except Exception as e:
            logger.error(f"Ошибка расшифровки/инициализации кошелька: {e}")
            return False

    async def save_seed(self, mnemonic_phrase: str, actor: str) -> str:
        words = _clean_mnemonic_words(mnemonic_phrase)
        if len(words) not in (12, 24):
            raise ValueError(f"Распознано слов: {len(words)}. Нужна фраза из 12 или 24 английских слов.")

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
