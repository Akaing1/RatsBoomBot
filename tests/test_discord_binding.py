"""Offline-only checks for the encrypted destination boundary."""
import pytest
from cryptography.fernet import Fernet

from config.settings import settings
from bot.services.stream.discord_settings import encrypt, hook_url


@pytest.mark.parametrize("field", ["broadcaster_id", "webhook_id", "guild_id", "channel_id", "client"])
def test_destination_substitution_rejected(monkeypatch, field):
    monkeypatch.setattr(settings, "DISCORD_WEBHOOK_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", "55")
    row = dict(broadcaster_id="11", webhook_id="22", guild_id="33", channel_id="44",
               credential=encrypt("11", "22", "fixture", "33", "44"))
    assert hook_url(row).endswith("/22/fixture")
    if field == "client":
        monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", "99")
    else:
        row[field] = "99"
    with pytest.raises(ValueError, match="binding mismatch"):
        hook_url(row)


def test_draft_has_no_activation_switch():
    assert settings.DISCORD_ANNOUNCEMENTS_ENABLED is False
    assert settings.DISCORD_WEBHOOK_KEY == ""
