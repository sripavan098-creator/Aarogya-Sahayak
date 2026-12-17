from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.ingest_protocols import build_index
from src.pipeline import AarogyaPipeline
from src.register_scheduler import load_register_csv


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def config_dir() -> Path:
    return ROOT / "config"


@pytest.fixture(scope="session")
def protocols_dir() -> Path:
    return ROOT / "data" / "protocols"


@pytest.fixture
def protocol_db(tmp_path: Path, protocols_dir: Path) -> str:
    db = tmp_path / "arogya.db"
    build_index(db, protocols_dir)
    return str(db)


@pytest.fixture
def register_db(protocol_db: str) -> str:
    conn = sqlite3.connect(protocol_db)
    conn.row_factory = sqlite3.Row
    try:
        load_register_csv(conn, ROOT / "data" / "sample_register.csv")
    finally:
        conn.close()
    return protocol_db


@pytest.fixture
def pipeline(register_db: str, config_dir: Path):
    instance = AarogyaPipeline(register_db, config_dir=config_dir)
    yield instance
    instance.close()
