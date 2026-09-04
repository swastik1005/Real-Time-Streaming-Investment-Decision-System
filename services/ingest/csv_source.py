"""Load replay CSVs into validated ``MarketTick`` objects.

Reads what ``services.ingest.fetch_history`` wrote. Kept separate from the
replay CLI so loading and validation can be tested without any I/O scheduling,
and so the same loader can back the Phase 3 indicator fixtures.

Every row goes through ``MarketTick`` validation. A malformed bar fails here,
at the edge, rather than becoming a corrupt window ten stages downstream.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from packages.schemas import DataSource, MarketTick

REQUIRED_COLUMNS = ("event_ts", "open", "high", "low", "close", "volume")


class ReplayDataError(RuntimeError):
    """Raised when replay input is missing or structurally unusable.

    Distinct from a per-row validation failure: this means the caller cannot
    proceed at all, so it is raised rather than collected.
    """


@dataclass(slots=True)
class LoadReport:
    """Outcome of loading one or more CSVs.

    Rejected rows are *counted and described*, never silently skipped — a
    replay that quietly drops 40% of its input would make every downstream
    latency and accuracy number meaningless.
    """

    ticks: list[MarketTick] = field(default_factory=list)
    rejected: list[tuple[str, int, str]] = field(default_factory=list)
    files_read: list[Path] = field(default_factory=list)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)

    def summary(self) -> str:
        symbols = sorted({t.symbol for t in self.ticks})
        line = (
            f"loaded {len(self.ticks):,} bars for {len(symbols)} symbol(s) "
            f"from {len(self.files_read)} file(s)"
        )
        if self.rejected:
            line += f"; REJECTED {self.rejected_count} row(s)"
        return line


def _parse_ts(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp, tolerating both ``+0000`` and ``+00:00``."""
    value = raw.strip()
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        # Python's fromisoformat rejects a UTC offset without a colon on some
        # versions; normalise it rather than failing on our own output format.
        if len(value) >= 5 and value[-5] in "+-" and value[-3] != ":":
            return datetime.fromisoformat(f"{value[:-2]}:{value[-2:]}")
        raise


def load_csv(
    path: Path,
    *,
    symbol: str | None = None,
    source: DataSource = DataSource.REPLAY,
    report: LoadReport | None = None,
) -> LoadReport:
    """Load one CSV. Symbol defaults to the filename stem."""
    report = report or LoadReport()
    symbol = (symbol or path.stem).upper()

    if not path.exists():
        raise ReplayDataError(f"replay file not found: {path}")

    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ReplayDataError(
                f"{path}: missing required column(s) {missing}; "
                f"found {reader.fieldnames}"
            )

        for line_no, row in enumerate(reader, start=2):  # line 1 is the header
            try:
                report.ticks.append(
                    MarketTick.from_bar(
                        source=source,
                        symbol=symbol,
                        event_ts=_parse_ts(row["event_ts"]),
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    )
                )
            except Exception as exc:  # noqa: BLE001 - record and continue
                report.rejected.append((str(path), line_no, str(exc)))

    report.files_read.append(path)
    return report


def load_directory(
    directory: Path,
    *,
    symbols: list[str] | None = None,
    source: DataSource = DataSource.REPLAY,
) -> LoadReport:
    """Load every ``<SYMBOL>.csv`` in a directory, optionally filtered.

    Raises:
        ReplayDataError: if the directory is absent, holds no CSVs, or none of
            the requested symbols are present. Each is a distinct message so
            the operator knows which of the three went wrong.
    """
    if not directory.is_dir():
        raise ReplayDataError(
            f"replay directory not found: {directory}. "
            f"Run: python -m services.ingest.fetch_history --symbols ..."
        )

    available = {p.stem.upper(): p for p in sorted(directory.glob("*.csv"))}
    if not available:
        raise ReplayDataError(
            f"no CSV files in {directory}. "
            f"Run: python -m services.ingest.fetch_history --symbols ..."
        )

    if symbols:
        wanted = [s.strip().upper() for s in symbols if s.strip()]
        absent = [s for s in wanted if s not in available]
        if absent:
            raise ReplayDataError(
                f"requested symbol(s) {absent} have no CSV in {directory}. "
                f"Available: {sorted(available)}"
            )
        paths = [available[s] for s in wanted]
    else:
        paths = list(available.values())

    report = LoadReport()
    for path in paths:
        load_csv(path, source=source, report=report)
    return report
