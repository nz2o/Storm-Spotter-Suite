import pytest

from apps.core.crypto import SecretUnavailable, decrypt, encrypt


def test_round_trip_and_ciphertext_differs():
    token = "xoxb-123-secret"
    stored = encrypt(token)
    assert stored != token and token not in stored
    assert decrypt(stored) == token
    assert encrypt("") == "" and decrypt("") == ""


def test_wrong_key_is_reported(settings):
    stored = encrypt("xoxb-abc")
    settings.FIELD_ENCRYPTION_KEY = "Pj5o7m9o9nS2nV8p3v3cF6yQ0dXg2pX1nF6uT5w9yKc="
    with pytest.raises(SecretUnavailable):
        decrypt(stored)


def test_missing_key_is_reported(settings):
    stored = encrypt("xoxb-abc")
    settings.FIELD_ENCRYPTION_KEY = ""
    with pytest.raises(SecretUnavailable):
        decrypt(stored)
