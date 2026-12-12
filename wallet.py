import hashlib
import hmac
import logging
import os
import re
import struct
from typing import Any, Optional, Tuple, Union
from nacl.signing import SigningKey
from tonutils.client import ToncenterClient
from tonutils.wallet import WalletV4R2, WalletV5R1
from config import settings
from db import db
from security import VaultCrypto

logger = logging.getLogger(__name__)


def _clean_mnemonic_words(raw_phrase: str) -> list[str]:
    cleaned = re.sub(r"\b\d+[\.\)\:\-]?\s*", " ", raw_phrase.lower())
    return [w.strip() for w in cleaned.split() if w.strip().isalpha()]


def _bip39_to_nacl_secret_key(words: list[str]) -> bytes:
    """
    Вычисляет 32-байтовый seed по стандарту Trust Wallet (BIP-39 -> SLIP-0010 m/44'/607'/0')
    и преобразует его в 64-байтовый секретный ключ Ed25519 (seed + pubkey) для tonutils/PyNaCl.
    """
    mnemonic = " ".join(words).encode("utf-8")
    seed = hashlib.pbkdf2_hmac("sha512", mnemonic, b"mnemonic", 2048)

    I = hmac.new(b"ed25519 seed", seed, hashlib.sha512).digest()
    key, chain_code = I[:32], I[32:]

    for index in (44, 607, 0):
        data = b"\x00" + key + struct.pack(">I", index | 0x80000000)
        I = hmac.new(chain_code, data, hashlib.sha512).digest()
        key, chain_code = I[:32], I[32:]

    signing_key = SigningKey(key)
    # PyNaCl _signing_key содержит ровно 64 байта (32 байта private seed + 32 байта public key)
    return bytes(signing_key._signing_key)


def _build_wallet(wallet_cls, client, secret_key_64: bytes):
    """Создаёт экземпляр кошелька из 64-байтового секретного ключа."""
    try:
        res = wallet_cls.from_private_key(client, secret_key_64)
    except Exception:
        res = wallet_cls.from_private_key(client, secret_key_64.hex())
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
        self._version_label: str = "V4R2"

    def _derive_wallets(self, words: list[str]) -> tuple[WalletV4R2, WalletV5R1]:
        secret_key_64 = _bip39_to_nacl_secret_key(words)
        w_v4 = _build_wallet(WalletV4R2, self._client, secret_key_64)
        w_w5 = _build_wallet(WalletV5R1, self._client, secret_key_64)
        return w_v4, w_w5

    async def _probe_chain(self, wallet_obj) -> Tuple[bool, float]:
        """Проверяет реальность адреса в блокчейне TON и возвращает (достижим_ли_ончейн, баланс_TON)."""
        try:
            balance_nano = await wallet_obj.get_balance()
            return True, round(balance_nano / 1e9, 4)
        except Exception as e:
            logger.warning(f"Проверка блокчейна вернула предупреждение: {e}")
            return False, 0.0

    async def _select_active_wallet(self, words: list[str]) -> Tuple[bool, float]:
        w_v4, w_w5 = self._derive_wallets(words)

        ok_v4, bal_v4 = await self._probe_chain(w_v4)
        ok_w5, bal_w5 = await self._probe_chain(w_w5)

        if bal_w5 > 0 and bal_v4 == 0:
            self._wallet = w_w5
            self._version_label = "W5 (Trust/TON)"
            self._address_str = w_w5.address.to_str(is_bounceable=False)
            return ok_w5, bal_w5

        self._wallet = w_v4
        self._version_label = "V4R2 (Trust/TON)"
        self._address_str = w_v4.address.to_str(is_bounceable=False)
        return ok_v4, bal_v4

    async def create_new_wallet(self, actor: str) -> dict:
        """Создаёт новый реальный кошелёк TON в боте, шифрует сид-фразу и сохраняет в БД."""
        wallet_obj, _, _, mnemonic_list = WalletV4R2.create(self._client)
        words = _clean_mnemonic_words(" ".join(mnemonic_list))
        if len(words) not in (12, 24):
            raise RuntimeError("Сбой генерации криптографической сид-фразы.")

        ok_chain, bal = await self._select_active_wallet(words)
        encrypted = self._crypto.encrypt(" ".join(words))
        await db.set_secret("ton_wallet_seed", encrypted, actor)

        return {
            "address": self._address_str,
            "version": self._version_label,
            "mnemonic": " ".join(words),
            "words_count": len(words),
            "chain_verified": ok_chain,
            "balance": bal,
        }

    async def save_seed(self, mnemonic_phrase: str, actor: str) -> str:
        """Проверяет реальность сид-фразы, тестирует адрес в блокчейне TON и сохраняет в БД."""
        words = _clean_mnemonic_words(mnemonic_phrase)
        if len(words) not in (12, 24):
            raise ValueError(
                f"Неверный формат сид-фразы: найдено {len(words)} слов (должно быть ровно 12 или 24 английских слова)."
            )

        if len(set(words)) < 6:
            raise ValueError("Сид-фраза не прошла проверку энтропии (слишком много повторяющихся слов).")

        ok_chain, bal = await self._select_active_wallet(words)
        if not self._address_str or not self._address_str.startswith(("UQ", "EQ")):
            raise ValueError("Не удалось вычислить валидный TON-адрес из этой сид-фразы.")

        encrypted = self._crypto.encrypt(" ".join(words))
        await db.set_secret("ton_wallet_seed", encrypted, actor)

        chain_status = f"подтверждён в сети TON, баланс: {bal} TON" if ok_chain else "адрес валиден (ожидает первого пополнения)"
        return f"{self._address_str} [{self._version_label}] — {chain_status}"

    async def reveal_seed_with_password(self, provided_password: str) -> dict:
        """Проверяет секретный пароль из Variables и возвращает реальную расшифрованную сид-фразу."""
        expected_pwd = (
            os.getenv("SEED_REVEAL_PASSWORD")
            or os.getenv("WALLET_MASTER_PASSWORD")
            or settings.WALLET_MASTER_PASSWORD
        )
        if not expected_pwd:
            raise RuntimeError("В Railway Variables не задан секретный пароль (SEED_REVEAL_PASSWORD / WALLET_MASTER_PASSWORD).")

        if not provided_password or not hmac.compare_digest(provided_password.strip(), expected_pwd.strip()):
            raise PermissionError("Неверный секретный пароль. Доступ к сид-фразе отклонён.")

        encrypted_seed = await db.get_secret("ton_wallet_seed")
        if not encrypted_seed:
            raise LookupError("В базе данных ещё нет сохранённого кошелька. Сначала создайте или импортируйте его.")

        try:
            mnemonic_str = self._crypto.decrypt(encrypted_seed)
        except Exception:
            raise RuntimeError("Ошибка расшифровки: сохранённая фраза была зашифрована другим WALLET_MASTER_PASSWORD.")

        words = _clean_mnemonic_words(mnemonic_str)
        if len(words) not in (12, 24):
            raise RuntimeError("Повреждённые данные сид-фразы в базе.")

        ok_chain, bal = await self._select_active_wallet(words)
        return {
            "mnemonic": " ".join(words),
            "address": self._address_str,
            "version": self._version_label,
            "chain_verified": ok_chain,
            "balance": bal,
        }

    async def load_from_db(self) -> bool:
        encrypted_seed = await db.get_secret("ton_wallet_seed")
        if not encrypted_seed:
            return False
        try:
            mnemonic_str = self._crypto.decrypt(encrypted_seed)
            words = _clean_mnemonic_words(mnemonic_str)
            await self._select_active_wallet(words)
            return True
        except Exception as e:
            logger.error(f"Ошибка инициализации кошелька из БД: {e}")
            return False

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
        _, bal = await self._probe_chain(self._wallet)
        return bal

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
