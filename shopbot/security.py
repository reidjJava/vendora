import base64
import hashlib
import hmac

from cryptography.fernet import Fernet


class Vault:
    def __init__(self, key: str):
        self._key = key.encode()
        self._cipher = Fernet(key.encode())
        self._fingerprint_key = hashlib.sha256(key.encode() + b"stock-dedup").digest()

    def encrypt(self, value: str) -> str:
        return self._cipher.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        return self._cipher.decrypt(value.encode()).decode()

    def fingerprint(self, value: str) -> str:
        return hmac.new(self._fingerprint_key, value.encode(), hashlib.sha256).hexdigest()

    def scoped(self, store_id: int) -> "Vault":
        key = hmac.new(self._key, f"store:{store_id}".encode(), hashlib.sha256).digest()
        return Vault(base64.urlsafe_b64encode(key).decode())
