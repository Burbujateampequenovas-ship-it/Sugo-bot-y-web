"""
Pruebas automáticas: corren solas en GitHub cada vez que se sube algo a "test" o "main".
Usan una base SQLite temporal (nunca la base real) y datos inventados.
Para correrlas en tu PC:  pip install -r requirements.txt -r web/requirements.txt pytest  y  pytest
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
_base = Path(tempfile.mkdtemp()) / "pruebas.sqlite"
os.environ["DATABASE_URL"] = f"sqlite:///{_base}"
os.environ.setdefault("AGENCIA_ID", "777")
os.environ.setdefault("TELEGRAM_TOKEN", "x")
os.environ.setdefault("ANTHROPIC_API_KEY", "x")
os.environ.setdefault("OWNER_ID", "1")
for carpeta in (RAIZ, RAIZ / "web"):
    if str(carpeta) not in sys.path:
        sys.path.insert(0, str(carpeta))

import db  # noqa: E402  (web/db.py, después de definir DATABASE_URL)

db.preparar()


@pytest.fixture(autouse=True)
def base_vacia():
    """Cada prueba arranca con la base vacía (y con la migración de las planillas ya hecha)."""
    with db.motor.begin() as con:
        for tabla in reversed(db.meta.sorted_tables):
            con.execute(tabla.delete())
    db.marcar_migracion("planillas-altas-y-saludos")
    db.marcar_migracion("planilla-consultas")
    yield


@pytest.fixture
def meses():
    import planilla_web
    return planilla_web.nombres_de_archivo()   # (archivo de este mes, del anterior)
