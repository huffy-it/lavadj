import pytest

from core import config


@pytest.fixture(autouse=True)
def archivo_de_colas(tmp_path, monkeypatch):
    """Ningún test escribe en el `estado/` del proyecto: el archivo de colas va a una carpeta temporal."""
    ruta = tmp_path / "estado" / "colas.json"
    monkeypatch.setattr(config, "ARCHIVO_DE_COLAS", ruta)
    return ruta


@pytest.fixture(autouse=True)
def sin_sponsorblock(monkeypatch):
    """Ningún test sale a la red a preguntar por segmentos: los que prueban SponsorBlock lo arman a mano."""
    monkeypatch.setattr(config, "SPONSORBLOCK", False)
