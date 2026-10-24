"""Compatibility with synthetic data encrypted before the cryptography upgrade."""

import pytest
from cryptography.fernet import InvalidToken

from shopbot.security import Vault

# Public test-only key and ciphertext generated with cryptography 46.0.7.
KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
LEGACY_CIPHER = (
    "gAAAAABq3J3De35OcnB-mgzR8LjL7ZZFl_trC51ZotvggqR-XN8CaebjvH9h9GK6U2sVslJNbrdr"
    "HxsVR4iF1y6MCL4bxgwcBvfSwoqsN5F4pa_6p3SIZNsD4f0STajxiwBLO1mhZUe_"
)
LEGACY_SCOPED_CIPHER = (
    "gAAAAABq3J3DYtMnTUPuXXI3TpRNlQrChV-6pLtedcAvUnP_43oStR4nfUlVVRwQTMf7KC4hi__H"
    "GhxVUDDcu8BeKS_69pTFCfl6iV3j_L15tnVaE-kRjkY="
)


def test_existing_ciphertext_and_stock_fingerprints_survive_dependency_upgrade():
    vault = Vault(KEY)
    assert vault.decrypt(LEGACY_CIPHER) == "synthetic-login:synthetic-password"
    scoped = vault.scoped(123)
    assert scoped.decrypt(LEGACY_SCOPED_CIPHER) == "synthetic-shop-secret"
    assert scoped.fingerprint("synthetic-shop-secret") == (
        "43fe40bc71296e84ed7e70c1d72a35335bd30069e289762bcf84ca76460296ba"
    )
    with pytest.raises(InvalidToken):
        vault.scoped(456).decrypt(LEGACY_SCOPED_CIPHER)
    with pytest.raises(InvalidToken):
        vault.decrypt(LEGACY_SCOPED_CIPHER)
