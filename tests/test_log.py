from __future__ import annotations

from listenbrainz_proxy.log import redact_url
from listenbrainz_proxy.secret import Secret


def test_redacts_credential_parameters() -> None:
    redacted = redact_url("https://host/path?token=SECRET&apiKey=OTHER&c=ok")

    assert "SECRET" not in redacted
    assert "OTHER" not in redacted
    assert "token=***" in redacted
    assert "apiKey=***" in redacted
    assert "c=ok" in redacted


def test_secret_never_renders_itself() -> None:
    secret = Secret("hunter2")

    assert "hunter2" not in repr(secret)
    assert "hunter2" not in str(secret)
    assert secret == Secret("hunter2")
    assert secret.reveal() == "hunter2"
    assert bool(secret)
    assert not Secret("")
