"""The Observe stage for counter data: every counter SLO of a dataset, judged minute by minute."""
from dataclasses import dataclass
from datetime import datetime

from chabagan.core.counter_slo.evaluate import SloResult, evaluate
from chabagan.core.model import Dataset
from chabagan.core.ports import MetricsQuery
from chabagan.core.slo_config import SloConfig


@dataclass(frozen=True)
class CounterReport:
    dataset: Dataset
    evaluated_at: datetime
    results: list[SloResult]


def observe_counters(dataset: Dataset, config: SloConfig, metrics: MetricsQuery) -> CounterReport | None:
    """None when the dataset holds no counters, or no counter SLO is configured."""
    series = metrics.counter_series(dataset.id)
    if not series or config.counter_slos is None:
        return None
    first = series[0]
    results = evaluate(config.counter_slos, config.burn_rate_ladder, series, first.start, first.step_seconds)
    return CounterReport(dataset, dataset.window_end, results)
