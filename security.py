import base64
import hashlib
import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class VaultCrypto:
    def __init__(self, master_password: str):
        if not master_password or len(master_password) < 8:
            raise ValueError("WALLET_MASTER_PASSWORD должен быть не короче 8 символов")
        self._key = hashlib.pbkdf2_hmac(
            "sha256",
            master_password.encode("utf-8"),
            b"ton_gift_trader_salt_v1",
            100_000,
            dklen=32,
        )
        self._aesgcm = AESGCM(self._key)

    def encrypt(self, plaintext: str) -> str:
        nonce = os.urandom(12)
        ciphertext = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def decrypt(self, token: str) -> str:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        nonce, ciphertext = raw[:12], raw[12:]
        return self._aesgcm.decrypt(nonce, ciphertext, None).decode("utf-8")
