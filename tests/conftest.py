import pytest


@pytest.fixture(autouse=True)
def no_cbse_network(monkeypatch):
    """The city runner imports the CBSE directory when it is due; tests never reach the real site."""
    from app import cbse

    def offline():
        raise RuntimeError("no network in tests")
    monkeypatch.setattr(cbse, "new_session", offline)


@pytest.fixture(autouse=True)
def no_nirf_network(monkeypatch):
    """The city runner imports the NIRF rankings when due; tests never reach the real site."""
    from app import nirf

    def offline():
        raise RuntimeError("no network in tests")
    monkeypatch.setattr(nirf, "new_session", offline)


@pytest.fixture(autouse=True)
def no_university_list(monkeypatch, tmp_path):
    """The city runner syncs the university/college seed list every run. By default tests use an empty list so
    exact school counts stay deterministic; the university tests point institutions.DATA at their own CSV."""
    from app import institutions
    empty = tmp_path / "universities-empty.csv"
    empty.write_text("city,name,area,type,website\n", encoding="utf-8")
    monkeypatch.setattr(institutions, "DATA", empty)
