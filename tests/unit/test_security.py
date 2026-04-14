from webarchiver.security import CredentialCipher, SecurityError, hash_token


def test_cipher_round_trip() -> None:
    cipher = CredentialCipher(secret_key="super-secret-key")
    encrypted = cipher.encrypt_text("cookie-data")
    assert cipher.decrypt_text(encrypted) == "cookie-data"


def test_hash_token_is_stable() -> None:
    assert hash_token("abc") == hash_token("abc")


def test_decrypt_invalid_payload_raises() -> None:
    cipher = CredentialCipher(secret_key="super-secret-key")
    try:
        cipher.decrypt_text("invalid")
    except SecurityError:
        pass
    else:
        raise AssertionError("Expected SecurityError")
