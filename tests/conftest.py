import pytest


@pytest.fixture(autouse=True)
def no_cbse_network(monkeypatch):
    """The city runner imports the CBSE directory when it is due; tests never reach the real site."""
    from app import cbse

    def offline():
        raise RuntimeError("no network in tests")
    monkeypatch.setattr(cbse, "new_session", offline)
