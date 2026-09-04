"""The evaluation test set: a temporal hold-out over the committed bars.

Built from ``data/replay/*.csv`` — 22,560 real 5-minute OHLCV bars, 60 US
equities, 2026-08-24 to 2026-08-28, fetched from Yahoo Finance. Those CSVs are
committed, so the split is pinned: the same code produces the same split on any
machine.

**Why a temporal split and not a random one.** Shuffling bars and holding out a
random 30% would leak the future into the past — the model would train on
bar t+1 and be scored on bar t. For a time series the only sound hold-out is
chronological, so the first ``train_frac`` of each symbol's history warms the
model and the remainder is scored.

**Why per symbol.** Each symbol gets its own model (a shared model would learn a
blend of unrelated return distributions), so each symbol gets its own split at
the same fractional boundary.

Two evaluation modes, reported separately because they answer different
questions:

* **hold-out** — score only the last ``1 - train_frac`` of each symbol. Nothing
  scored here was ever seen before it was predicted. The conservative number.
* **prequential** (test-then-train) — the standard streaming-ML protocol: every
  bar is predicted before it is learned from, so effectively every bar past
  warm-up is held out at the moment it is scored. Uses more of the data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from packages.schemas.events import MarketTick

DEFAULT_DATA_DIR = Path("data/replay")
DEFAULT_TRAIN_FRAC = 0.70


@dataclass(slots=True)
class SymbolSplit:
    """One symbol's chronological train/test split."""

    symbol: str
    train: list[MarketTick]
    test: list[MarketTick]

    @property
    def n_train(self) -> int:
        return len(self.train)

    @property
    def n_test(self) -> int:
        return len(self.test)

    @property
    def all_bars(self) -> list[MarketTick]:
        return self.train + self.test


@dataclass(slots=True)
class TestSet:
    """The full evaluation set, and the facts needed to describe it."""

    splits: list[SymbolSplit]
    train_frac: float
    data_dir: str
    rejected_rows: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def n_symbols(self) -> int:
        return len(self.splits)

    @property
    def n_bars(self) -> int:
        return sum(s.n_train + s.n_test for s in self.splits)

    @property
    def n_train(self) -> int:
        return sum(s.n_train for s in self.splits)

    @property
    def n_test(self) -> int:
        return sum(s.n_test for s in self.splits)

    @property
    def span(self) -> tuple[str, str]:
        stamps = [t.event_ts for s in self.splits for t in s.all_bars]
        return (min(stamps).isoformat(), max(stamps).isoformat())

    def describe(self) -> dict:
        start, end = self.span
        per_symbol = self.n_bars // self.n_symbols if self.n_symbols else 0
        return {
            "source": self.data_dir,
            "provenance": "Yahoo Finance 5-minute OHLCV, committed to the repo",
            "symbols": self.n_symbols,
            "total_bars": self.n_bars,
            "bars_per_symbol": per_symbol,
            "span_utc": f"{start} .. {end}",
            "split": "temporal (chronological), per symbol",
            "train_frac": self.train_frac,
            "train_bars": self.n_train,
            "test_bars": self.n_test,
            "rejected_rows": self.rejected_rows,
            "warnings": self.warnings,
        }


def load_test_set(
    data_dir: Path = DEFAULT_DATA_DIR,
    *,
    train_frac: float = DEFAULT_TRAIN_FRAC,
    min_bars: int = 50,
) -> TestSet:
    """Build the split. Deterministic: no shuffling, no sampling, no RNG."""
    if not 0.0 < train_frac < 1.0:
        raise ValueError(f"train_frac must be in (0, 1), got {train_frac}")

    from services.ingest.csv_source import load_directory

    report = load_directory(data_dir)

    by_symbol: dict[str, list[MarketTick]] = {}
    for tick in report.ticks:
        by_symbol.setdefault(tick.symbol, []).append(tick)

    splits: list[SymbolSplit] = []
    warnings: list[str] = []

    for symbol in sorted(by_symbol):
        bars = sorted(by_symbol[symbol], key=lambda t: t.event_ts)
        if len(bars) < min_bars:
            warnings.append(f"{symbol}: only {len(bars)} bars, below min_bars={min_bars}; excluded")
            continue
        cut = int(len(bars) * train_frac)
        splits.append(SymbolSplit(symbol=symbol, train=bars[:cut], test=bars[cut:]))

    if not splits:
        raise RuntimeError(
            f"no symbol in {data_dir} had at least {min_bars} bars. "
            f"Run: python -m services.ingest.fetch_history --symbols AAPL,MSFT "
            f"--interval 5m --period 5d"
        )

    return TestSet(
        splits=splits,
        train_frac=train_frac,
        data_dir=str(data_dir),
        rejected_rows=report.rejected_count,
        warnings=warnings,
    )
