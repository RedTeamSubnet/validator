import datetime as dt
import json
from pathlib import Path

import pytest

from src.validator.cache import ValidatorCache
from src.validator.core_api import MatrixRow, WeightMatrix

from .fakes import iter_records

UTC = dt.timezone.utc


def test_cache_persists_fresh_weight_matrix(tmp_path):
    now = dt.datetime(2026, 10, 5, 23, 0, tzinfo=UTC)
    matrix = WeightMatrix(
        refreshed_at=now - dt.timedelta(minutes=5),
        rows=(MatrixRow(0, "cr-0", 0.0), MatrixRow(7, "cr-7", 0.75)),
    )
    cache = ValidatorCache(str(tmp_path))

    cache.save_weight_matrix(matrix, now)

    assert ValidatorCache(str(tmp_path)).load_weight_matrix() == matrix


def test_cache_keeps_daily_matrix_without_age_expiry(tmp_path):
    now = dt.datetime(2026, 10, 5, 23, 0, tzinfo=UTC)
    cache = ValidatorCache(str(tmp_path))
    cache.save_weight_matrix(
        WeightMatrix(
            refreshed_at=now - dt.timedelta(seconds=3601),
            rows=(MatrixRow(7, "cr-7", 0.75),),
        ),
        now,
    )

    assert cache.load_weight_matrix() is not None


def test_cache_ignores_legacy_payload(tmp_path):
    path = tmp_path / "validator-weight-cache.json"
    path.write_text(
        json.dumps({"seen_commits": ["old"], "latest_weight_matrix": [0.25, 0.75]})
    )

    assert ValidatorCache(str(tmp_path)).load_weight_matrix() is None


def matrix_of(*rows, refreshed_at=dt.datetime(2026, 10, 5, 22, 0, tzinfo=UTC)):
    return WeightMatrix(refreshed_at=refreshed_at, rows=tuple(rows))


def test_missing_cache_is_normal_on_first_start(tmp_path, records):
    cache = ValidatorCache(str(tmp_path / "not" / "yet" / "there"))

    assert cache.load_weight_matrix() is None
    assert records == []


def test_cache_directory_expands_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    ValidatorCache("~/cache").save_weight_matrix(matrix_of(MatrixRow(1, "cr-1", 1.0)))

    assert (tmp_path / "cache" / "validator-weight-cache.json").is_file()


def test_saved_file_has_the_documented_shape(tmp_path):
    saved_at = dt.datetime(2026, 10, 5, 23, 0, tzinfo=UTC)
    matrix = matrix_of(MatrixRow(7, "cr-b", 0.5), MatrixRow(7, "cr-a", 0.25))

    ValidatorCache(str(tmp_path)).save_weight_matrix(matrix, saved_at)

    (path,) = tmp_path.iterdir()  # No temporary file is left.
    assert json.loads(path.read_text()) == {
        "version": 4,
        "weight_matrix": {
            "refreshed_at": "2026-10-05T22:00:00+00:00",
            "saved_at": "2026-10-05T23:00:00+00:00",
            "rows": [
                {"uid": 7, "commit_result_id": "cr-a", "score": 0.25},
                {"uid": 7, "commit_result_id": "cr-b", "score": 0.5},
            ],
        },
    }


_VALID = {
    "refreshed_at": "2026-10-05T22:00:00Z",
    "saved_at": "2026-10-05T23:00:00Z",
    "rows": [{"uid": 7, "commit_result_id": "cr-7", "score": 0.75}],
}


def _payload(**changes):
    return json.dumps({"version": 4, "weight_matrix": {**_VALID, **changes}})


def test_cache_reads_timestamps_with_z_suffix(tmp_path):
    (tmp_path / "validator-weight-cache.json").write_text(_payload())

    assert ValidatorCache(str(tmp_path)).load_weight_matrix() == matrix_of(
        MatrixRow(7, "cr-7", 0.75)
    )


@pytest.mark.parametrize(
    "content",
    [
        "",
        '{"version": 4, "weight_mat',
        "[]",
        '{"version": 3, "weight_matrix": {}}',
        '{"version": 4}',
        _payload(refreshed_at="2026-10-05T22:00:00"),
        _payload(refreshed_at=None),
        _payload(saved_at="yesterday"),
        _payload(rows=None),
        _payload(rows=[{"uid": 7, "score": 0.75}]),
        _payload(rows=[{"uid": "x", "commit_result_id": "cr-7", "score": 0.75}]),
    ],
    ids=[
        "empty",
        "truncated",
        "not-an-object",
        "old-version",
        "no-matrix",
        "naive-time",
        "null-time",
        "bad-time",
        "null-rows",
        "missing-field",
        "bad-uid",
    ],
)
def test_unusable_cache_is_ignored_with_a_warning(tmp_path, records, content):
    path = tmp_path / "validator-weight-cache.json"
    path.write_text(content)

    assert ValidatorCache(str(tmp_path)).load_weight_matrix() is None
    (warning,) = iter_records(records, "WARNING")
    assert str(path) in warning


def test_unreadable_cache_is_ignored_with_a_warning(tmp_path, records):
    (tmp_path / "validator-weight-cache.json").mkdir()

    assert ValidatorCache(str(tmp_path)).load_weight_matrix() is None
    assert len(list(iter_records(records, "WARNING"))) == 1


def test_interrupted_save_keeps_the_previous_matrix(tmp_path, monkeypatch):
    cache = ValidatorCache(str(tmp_path))
    previous = matrix_of(MatrixRow(1, "cr-1", 1.0))
    cache.save_weight_matrix(previous)

    def half_write(path, _text):
        with path.open("w") as file:
            file.write('{"version"')
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "write_text", half_write)
    with pytest.raises(OSError, match="No space left"):
        cache.save_weight_matrix(matrix_of(MatrixRow(2, "cr-2", 1.0)))

    assert cache.load_weight_matrix() == previous
