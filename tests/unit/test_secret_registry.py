"""SecretRegistry carries the Exa key alongside provider keys (v1.2)."""

from dataclasses import replace

from doccondenser.app import SecretRegistry

from tests.unit.test_summarizer import make_config


def test_registry_includes_exa_key():
    config = replace(make_config(), exa_api_key="exa-secret-key")
    registry = SecretRegistry(config)
    assert "exa-secret-key" in registry()


def test_registry_update_includes_exa_key():
    registry = SecretRegistry(make_config())
    updated = replace(make_config(), exa_api_key="rotated-exa-key")
    registry.update(updated)
    assert "rotated-exa-key" in registry()
