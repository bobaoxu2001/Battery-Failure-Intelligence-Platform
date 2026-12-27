"""Ingest the synthetic landing-zone files into a clean ``processed`` layer.

In a real engineering data platform this step would read vendor cycler exports,
MES factory dumps and field telemetry. Here it reads the synthetic landing zone
(``data/synthetic``), applies light validation/cleaning, enforces dtypes, and
writes the canonical processed tables the warehouse and feature code consume.

Run as a module::

    python -m src.ingest.load_raw_data
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from src import config
from src.ingest.generate_synthetic_battery_data import generate
from src.utils.logging_utils import get_logger, log_dataframe

log = get_logger(__name__)

# Required columns per table; used to fail fast on malformed source files.
REQUIRED_COLUMNS = {
    "factory": ["cell_id", "lot_id", "batch_id", "station_id", "manufacturing_date"],
    "cycles": ["cell_id", "cycle_index", "discharge_capacity_ah", "internal_resistance_mohm"],
    "usage": ["cell_id", "usage_profile", "fast_charge_ratio"],
    "failure_events": ["cell_id", "escalation_required", "failure_severity"],
}


def _read_or_generate() -> dict[str, pd.DataFrame]:
    """Load synthetic source files, generating them first if they are missing."""
    expected = {name: config.SYNTHETIC_DIR / f"{name}.csv" for name in REQUIRED_COLUMNS}
    if not all(path.exists() for path in expected.values()):
        log.info("Synthetic source files missing -> generating them now")
        return generate()
    if not _sources_match_config(expected):
        log.info("Synthetic source files do not match the active run mode -> regenerating them now")
        return generate()
    return {name: pd.read_csv(path) for name, path in expected.items()}


def _sources_match_config(expected: dict[str, object]) -> bool:
    """Return True when existing synthetic sources match the active config size."""
    try:
        factory_rows = len(pd.read_csv(expected["factory"], usecols=["cell_id"]))
    except Exception:
        return False
    return factory_rows == config.N_CELLS


def _validate(name: str, frame: pd.DataFrame) -> None:
    missing = [c for c in REQUIRED_COLUMNS[name] if c not in frame.columns]
    if missing:
        raise ValueError(f"Source table '{name}' is missing required columns: {missing}")
    if frame.empty:
        raise ValueError(f"Source table '{name}' is empty")


def _clean_cycles(cycles: pd.DataFrame) -> pd.DataFrame:
    """Drop physically-impossible rows and de-duplicate cell/cycle keys."""
    before = len(cycles)
    cycles = cycles.dropna(subset=["discharge_capacity_ah", "internal_resistance_mohm"])
    cycles = cycles[cycles["discharge_capacity_ah"] > 0]
    cycles = cycles[cycles["internal_resistance_mohm"] > 0]
    cycles = cycles.drop_duplicates(subset=["cell_id", "cycle_index"])
    cycles = cycles.sort_values(["cell_id", "cycle_index"]).reset_index(drop=True)
    removed = before - len(cycles)
    if removed:
        log.info("Cleaned cycles: removed %d invalid/duplicate rows", removed)
    return cycles


def prepare_tables(raw: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Check the full synthetic snapshot before writing any processed files."""
    missing = REQUIRED_COLUMNS.keys() - raw.keys()
    if missing:
        raise ValueError(f"Missing source tables: {sorted(missing)}")
    tables = {name: raw[name].copy() for name in REQUIRED_COLUMNS}
    for name, frame in tables.items():
        _validate(name, frame)
        keys = frame["cell_id"]
        if keys.isna().any() or keys.astype(str).str.strip().eq("").any():
            raise ValueError(f"Missing cell_id in {name}")
        if name != "cycles" and keys.duplicated().any():
            raise ValueError(f"Duplicate cell_id in {name}")

    tables["cycles"] = _clean_cycles(tables["cycles"])
    if tables["cycles"]["cycle_index"].isna().any():
        raise ValueError("Missing cycle_index in cycles")
    factory_keys = set(tables["factory"]["cell_id"])
    for name, frame in tables.items():
        if set(frame["cell_id"]) != factory_keys:
            raise ValueError(f"Cell coverage in {name} does not match factory")
    return tables


def persist_tables(tables: dict[str, pd.DataFrame]) -> None:
    """Serialize the complete batch first, then replace each processed file."""
    targets = {
        "factory": config.FACTORY_CSV,
        "cycles": config.CYCLES_CSV,
        "usage": config.USAGE_CSV,
        "failure_events": config.FAILURES_CSV,
    }
    with TemporaryDirectory(dir=config.PROCESSED_DIR) as stage:
        for name, target in targets.items():
            tables[name].to_csv(Path(stage) / target.name, index=False)
        for name, target in targets.items():
            (Path(stage) / target.name).replace(target)
            log_dataframe(log, f"processed/{name}", tables[name])


def load() -> dict[str, pd.DataFrame]:
    """Validate, clean and persist the processed tables; return them as a dict."""
    config.ensure_dirs()
    tables = prepare_tables(_read_or_generate())
    persist_tables(tables)
    log.info("Processed layer written to %s", config.PROCESSED_DIR)
    return tables


if __name__ == "__main__":
    load()
