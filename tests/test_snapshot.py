import pandas as pd
import pytest

from src import config
from src.ingest.load_raw_data import REQUIRED_COLUMNS, persist_tables, prepare_tables


def snapshot():
    return {name: pd.DataFrame({col: [1, 2] for col in columns})
            for name, columns in REQUIRED_COLUMNS.items()}


def test_cycle_cleanup_preserves_input():
    source = snapshot()
    source["cycles"] = pd.concat([source["cycles"], source["cycles"]])
    assert len(prepare_tables(source)["cycles"]) == 2
    assert len(source["cycles"]) == 4


@pytest.mark.parametrize("name, column, value", [
    ("cycles", "discharge_capacity_ah", 0),
    ("cycles", "cycle_index", None),
    ("factory", "cell_id", 2),
    ("usage", "cell_id", None),
    ("failure_events", "cell_id", 4),
])
def test_bad_snapshot_rejected(name, column, value):
    source = snapshot()
    source[name].loc[0, column] = value
    with pytest.raises(ValueError):
        prepare_tables(source)


def test_failed_serialization_does_not_publish_partial_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROCESSED_DIR", tmp_path)
    for key in ("FACTORY_CSV", "CYCLES_CSV", "USAGE_CSV", "FAILURES_CSV"):
        path = tmp_path / key
        path.write_text("previous")
        monkeypatch.setattr(config, key, path)
    tables = prepare_tables(snapshot())

    def fail(*args, **kwargs):
        raise OSError("cannot serialize")

    monkeypatch.setattr(tables["failure_events"], "to_csv", fail)
    with pytest.raises(OSError):
        persist_tables(tables)
    assert [p.read_text() for p in tmp_path.iterdir()] == ["previous"] * 4
