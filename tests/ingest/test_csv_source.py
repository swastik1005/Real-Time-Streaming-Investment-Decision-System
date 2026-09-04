"""Tests for replay CSV loading and validation.

The loader is a trust boundary: everything downstream assumes bars are valid
and provenance is present. Its failure modes matter as much as its happy path,
so the error messages are asserted too — an operator staring at a silent empty
replay needs to be told which of "no directory", "no files", or "wrong symbol"
actually happened.
"""

from __future__ import annotations

import pytest

from packages.schemas import DataSource
from services.ingest.csv_source import (
    LoadReport,
    ReplayDataError,
    load_csv,
    load_directory,
)

HEADER = "event_ts,open,high,low,close,volume"
GOOD_ROWS = [
    "2026-08-24T13:30:00+0000,100.0,101.0,99.5,100.5,1000",
    "2026-08-24T13:35:00+0000,100.5,102.0,100.0,101.5,1200",
    "2026-08-24T13:40:00+0000,101.5,102.5,101.0,102.0,900",
]


def write_csv(path, rows=GOOD_ROWS, header=HEADER):
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


class TestLoadCsv:
    def test_loads_valid_rows(self, tmp_path):
        report = load_csv(write_csv(tmp_path / "AAPL.csv"))

        assert len(report.ticks) == 3
        assert report.rejected_count == 0
        assert all(t.symbol == "AAPL" for t in report.ticks)

    def test_symbol_defaults_to_filename_stem(self, tmp_path):
        report = load_csv(write_csv(tmp_path / "msft.csv"))
        assert all(t.symbol == "MSFT" for t in report.ticks)

    def test_explicit_symbol_overrides_filename(self, tmp_path):
        report = load_csv(write_csv(tmp_path / "whatever.csv"), symbol="NVDA")
        assert all(t.symbol == "NVDA" for t in report.ticks)

    def test_timestamps_are_timezone_aware(self, tmp_path):
        """A naive timestamp would silently offset every derived latency."""
        report = load_csv(write_csv(tmp_path / "AAPL.csv"))
        assert all(t.event_ts.tzinfo is not None for t in report.ticks)

    def test_parses_offset_without_colon(self, tmp_path):
        """Our own writer emits +0000; fromisoformat rejects it on some versions."""
        report = load_csv(write_csv(tmp_path / "A.csv"))
        assert len(report.ticks) == 3

    def test_parses_offset_with_colon(self, tmp_path):
        rows = ["2026-08-24T13:30:00+00:00,100.0,101.0,99.5,100.5,1000"]
        report = load_csv(write_csv(tmp_path / "A.csv", rows))
        assert len(report.ticks) == 1

    def test_event_ids_are_deterministic(self, tmp_path):
        """Replay idempotency depends on this."""
        path = write_csv(tmp_path / "AAPL.csv")
        assert [t.event_id for t in load_csv(path).ticks] == [
            t.event_id for t in load_csv(path).ticks
        ]

    def test_marks_source_as_replay_by_default(self, tmp_path):
        report = load_csv(write_csv(tmp_path / "AAPL.csv"))
        assert all(t.source is DataSource.REPLAY for t in report.ticks)

    def test_no_order_book_means_no_fabricated_spread(self, tmp_path):
        """Yahoo publishes no book; the spread must be absent, not invented."""
        report = load_csv(write_csv(tmp_path / "AAPL.csv"))
        for tick in report.ticks:
            assert tick.bid is None
            assert tick.ask is None
            assert tick.spread is None
            assert tick.mid_price is None


class TestRejection:
    """Bad rows are counted and described, never silently dropped."""

    def test_rejects_row_violating_ohlc_invariants(self, tmp_path):
        rows = [*GOOD_ROWS, "2026-08-24T13:45:00+0000,100.0,99.0,101.0,100.0,500"]
        report = load_csv(write_csv(tmp_path / "AAPL.csv", rows))

        assert len(report.ticks) == 3
        assert report.rejected_count == 1
        path, line_no, reason = report.rejected[0]
        assert line_no == 5  # header is line 1
        assert reason

    def test_rejects_non_numeric_price(self, tmp_path):
        rows = [*GOOD_ROWS, "2026-08-24T13:45:00+0000,abc,101.0,99.0,100.0,500"]
        report = load_csv(write_csv(tmp_path / "AAPL.csv", rows))
        assert report.rejected_count == 1

    def test_rejects_unparseable_timestamp(self, tmp_path):
        rows = ["not-a-timestamp,100.0,101.0,99.5,100.5,1000"]
        report = load_csv(write_csv(tmp_path / "AAPL.csv", rows))
        assert report.rejected_count == 1
        assert not report.ticks

    def test_rejects_non_positive_price(self, tmp_path):
        rows = ["2026-08-24T13:30:00+0000,0.0,0.0,0.0,0.0,1000"]
        report = load_csv(write_csv(tmp_path / "AAPL.csv", rows))
        assert report.rejected_count == 1

    def test_summary_surfaces_rejections(self, tmp_path):
        rows = [*GOOD_ROWS, "2026-08-24T13:45:00+0000,100.0,99.0,101.0,100.0,500"]
        report = load_csv(write_csv(tmp_path / "AAPL.csv", rows))
        assert "REJECTED" in report.summary()

    def test_summary_is_quiet_when_clean(self, tmp_path):
        report = load_csv(write_csv(tmp_path / "AAPL.csv"))
        assert "REJECTED" not in report.summary()
        assert "3" in report.summary()


class TestStructuralErrors:
    """Unusable input raises rather than yielding a confusing empty result."""

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(ReplayDataError, match="not found"):
            load_csv(tmp_path / "nope.csv")

    def test_missing_required_column_raises_and_names_it(self, tmp_path):
        path = write_csv(
            tmp_path / "AAPL.csv",
            ["2026-08-24T13:30:00+0000,100.0,101.0,99.5,1000"],
            header="event_ts,open,high,low,volume",  # no `close`
        )
        with pytest.raises(ReplayDataError, match="close"):
            load_csv(path)

    def test_missing_directory_raises_with_remedy(self, tmp_path):
        with pytest.raises(ReplayDataError, match="fetch_history"):
            load_directory(tmp_path / "absent")

    def test_empty_directory_raises_with_remedy(self, tmp_path):
        with pytest.raises(ReplayDataError, match="no CSV files"):
            load_directory(tmp_path)

    def test_absent_requested_symbol_lists_what_is_available(self, tmp_path):
        write_csv(tmp_path / "AAPL.csv")
        with pytest.raises(ReplayDataError) as exc:
            load_directory(tmp_path, symbols=["TSLA"])
        assert "TSLA" in str(exc.value)
        assert "AAPL" in str(exc.value)


class TestLoadDirectory:
    def test_loads_every_csv(self, tmp_path):
        write_csv(tmp_path / "AAPL.csv")
        write_csv(tmp_path / "MSFT.csv")

        report = load_directory(tmp_path)
        assert len(report.ticks) == 6
        assert {t.symbol for t in report.ticks} == {"AAPL", "MSFT"}
        assert len(report.files_read) == 2

    def test_filters_to_requested_symbols(self, tmp_path):
        write_csv(tmp_path / "AAPL.csv")
        write_csv(tmp_path / "MSFT.csv")

        report = load_directory(tmp_path, symbols=["msft"])
        assert {t.symbol for t in report.ticks} == {"MSFT"}

    def test_accumulates_rejections_across_files(self, tmp_path):
        bad = "2026-08-24T13:45:00+0000,100.0,99.0,101.0,100.0,500"
        write_csv(tmp_path / "AAPL.csv", [*GOOD_ROWS, bad])
        write_csv(tmp_path / "MSFT.csv", [*GOOD_ROWS, bad])

        report = load_directory(tmp_path)
        assert report.rejected_count == 2
        assert len(report.ticks) == 6


class TestLoadReport:
    def test_empty_report_summarises_cleanly(self):
        assert "0" in LoadReport().summary()
