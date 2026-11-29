import importlib


def test_db_pool_settings_read_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "2")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "15")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")

    import app.config as config

    importlib.reload(config)

    assert config.DB_POOL_SIZE == 3
    assert config.DB_MAX_OVERFLOW == 2
    assert config.DB_POOL_TIMEOUT == 15
    assert config.DB_POOL_RECYCLE == 900


def test_db_pool_settings_use_defaults_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("DB_POOL_SIZE", raising=False)
    monkeypatch.delenv("DB_MAX_OVERFLOW", raising=False)
    monkeypatch.delenv("DB_POOL_TIMEOUT", raising=False)
    monkeypatch.delenv("DB_POOL_RECYCLE", raising=False)

    import app.config as config

    importlib.reload(config)

    assert config.DB_POOL_SIZE == 5
    assert config.DB_MAX_OVERFLOW == 5
    assert config.DB_POOL_TIMEOUT == 30
    assert config.DB_POOL_RECYCLE == 1800
