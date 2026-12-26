"""A spending limit shared by every experiment.

Each paid run adds what it spends to one ledger file (JSON lines). A run will not
start once the ledger's total has reached the limit, and is interrupted if the
total reaches it while running. An interrupted run keeps its finished samples:
running the same command again resumes it.

Costs are computed here from token counts and the prices in configs/models.yaml,
and are meant to err high: cached input is charged at the full input price, and
cache writes at 1.25 times it. The provider's bill is the real figure.

A run can go over by the calls in flight when the limit is reached, plus what
other runs at the same time have not yet written (up to FLUSH_USD each).
"""

from __future__ import annotations

import atexit
import fcntl
import json
import os
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from inspect_ai.hooks import Hooks, ModelUsageData, hooks

FLUSH_USD = 0.25
FLUSH_SECONDS = 20


class BudgetError(RuntimeError):
    pass


def cost(usage, price: tuple[float, float]) -> float:
    """Dollars for one call. `price` is per million input and output tokens."""
    read, write = usage.input_tokens_cache_read or 0, usage.input_tokens_cache_write or 0
    return (
        (usage.input_tokens + read + 1.25 * write) * price[0] + usage.output_tokens * price[1]
    ) / 1_000_000


def spent(ledger: Path) -> float:
    """The ledger's total. An unreadable line is an error, not zero."""
    if not ledger.exists():
        return 0.0
    try:
        return sum(json.loads(line)["usd"] for line in ledger.read_text().splitlines() if line.strip())
    except (ValueError, KeyError, TypeError) as e:
        raise BudgetError(f"cannot read the spending ledger {ledger}: {e}") from e


class Budget:
    """One run's view of the shared ledger."""

    def __init__(self, ledger: Path, limit: float, prices: dict[str, tuple[float, float]], label: str):
        self.ledger, self.limit, self.prices, self.label = Path(ledger), limit, prices, label
        self.lock = threading.Lock()
        self.pending: dict[str, float] = {}
        self.last_flush = time.monotonic()
        self.total = spent(self.ledger)
        self.stopped = False

    def check(self) -> None:
        self.total = spent(self.ledger)
        if self.total >= self.limit:
            raise BudgetError(f"${self.total:.2f} of the ${self.limit:.2f} limit is spent ({self.ledger})")

    def add(self, model: str, usage) -> bool:
        """Record one call. True once the limit is reached."""
        with self.lock:
            self.pending[model] = self.pending.get(model, 0.0) + cost(usage, self.prices[model])
            waiting = sum(self.pending.values())
            due = time.monotonic() - self.last_flush > FLUSH_SECONDS
            if waiting >= FLUSH_USD or due or self.total + waiting >= self.limit:
                self._flush()
            return self.total >= self.limit

    @contextmanager
    def running(self):
        """Wrap each eval. Exits the script if the limit stopped it: Inspect may
        raise KeyboardInterrupt or return as if the eval had finished."""
        try:
            yield
        except KeyboardInterrupt:
            if not self.stopped:
                raise
        finally:
            self.flush()
        if self.stopped:
            raise SystemExit(f"Stopped early: ${self.total:.2f} spent, limit ${self.limit:.2f}")

    def flush(self) -> None:
        with self.lock:
            self._flush()

    def _flush(self) -> None:
        if self.pending:
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            lines = "".join(
                json.dumps({"time": now, "run": self.label, "pid": os.getpid(), "model": m, "usd": usd})
                + "\n"
                for m, usd in self.pending.items()
            )
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with open(self.ledger, "a") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                f.write(lines)
                f.flush()
                os.fsync(f.fileno())
            self.pending = {}
        self.last_flush = time.monotonic()
        self.total = spent(self.ledger)


_active: Budget | None = None


def activate(ledger: str | Path, limit: float, prices: dict, label: str, models: list[str]) -> Budget:
    """Guard this process. Refuses if the limit is reached, or if any of
    `models` has no price, since its spending could not be counted."""
    global _active
    if missing := sorted(set(models) - set(prices)):
        raise BudgetError(f"no price in configs/models.yaml for: {', '.join(missing)}")
    budget = Budget(Path(ledger), limit, prices, label)
    budget.check()
    _active = budget
    atexit.register(budget.flush)
    return budget


@hooks(name="spending_guard", description="Adds model costs to a shared ledger and stops at a limit")
class SpendingGuard(Hooks):
    def enabled(self) -> bool:
        return _active is not None

    async def on_model_usage(self, data: ModelUsageData) -> None:
        budget = _active
        try:
            reached = budget.add(data.model_name, data.usage)
        except Exception as e:  # noqa: BLE001 - spending that can't be counted must stop the run
            reached, reason = True, f"spending could not be recorded: {type(e).__name__}: {e}"
        else:
            reason = f"${budget.total:.2f} spent, limit ${budget.limit:.2f}"
        if reached and not budget.stopped:
            budget.stopped = True
            print(f"\nStopping: {reason}. Finished samples are kept.", flush=True)
            # The same as Ctrl-C: Inspect cancels the run and leaves it resumable.
            # A sample limit would instead score half-finished episodes.
            os.kill(os.getpid(), signal.SIGINT)
