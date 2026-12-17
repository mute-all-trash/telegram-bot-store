from app.bot.payment_handlers import _provider_charge_id


def test_missing_provider_charge_id_remains_none() -> None:
    assert _provider_charge_id(None) is None
    assert _provider_charge_id("") is None


def test_provider_charge_id_is_preserved_without_substitution() -> None:
    assert _provider_charge_id("provider-charge-123") == "provider-charge-123"
