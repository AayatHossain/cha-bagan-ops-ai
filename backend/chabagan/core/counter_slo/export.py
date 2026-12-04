"""The counter SLOs as OpenSLO documents and as Prometheus alerting rules (statement R8)."""
from chabagan.core.counter_slo.config import AVAILABILITY, CounterSli, CounterSlos, SeriesMatch
from chabagan.core.slo_config import BurnTier

WINDOW = "__WINDOW__"  # replaced by each tier's window; PromQL's own braces rule out str.format


def openslo(slos: CounterSlos, window_days: int = 30) -> str:
    documents = []
    for sli in slos.slis:
        good, total = _queries(sli)
        documents.append("\n".join([
            "apiVersion: openslo/v1",
            "kind: SLO",
            "metadata:",
            f"  name: {sli.id}",
            "spec:",
            f"  service: {_service(sli)}",
            f"  budgetingMethod: {'Timeslices' if slos.budgeting_method == 'timeslices' else 'Occurrences'}",
            "  timeWindow:",
            f"    - duration: {window_days}d",
            "      isRolling: true",
            "  objectives:",
            f"    - target: {sli.objective}",
            "  indicator:",
            "    metadata:",
            f"      name: {sli.id}-ratio",
            "    spec:",
            "      ratioMetric:",
            "        good:",
            "          metricSource:",
            "            type: Prometheus",
            "            spec:",
            f"              query: {good}",
            "        total:",
            "          metricSource:",
            "            type: Prometheus",
            "            spec:",
            f"              query: {total}",
        ]))
    return "\n---\n".join(documents) + "\n"


def prometheus_rules(slos: CounterSlos, ladder: tuple[BurnTier, ...]) -> str:
    lines = ["groups:"]
    for sli in slos.slis:
        good, total = _queries(sli, rate=True)
        lines += [f"  - name: {sli.id}", "    rules:"]
        for tier in ladder:
            long, short = _duration(tier.long_window), _duration(tier.short_window)
            threshold = round(tier.factor * sli.allowed_error_rate, 6)
            ratio = lambda window: f"(1 - ({good.replace(WINDOW, window)}) / ({total.replace(WINDOW, window)}))"  # noqa: E731
            lines += [
                f"      - alert: {sli.id}-burn-tier-{tier.tier}",
                f"        expr: {ratio(long)} > {threshold} and {ratio(short)} > {threshold}",
                "        labels:",
                f"          severity: {tier.action}",
                "        annotations:",
                f"          summary: {sli.id} burns its budget at {tier.factor}x over {long} and {short}",
            ]
        lines += [
            f"      - alert: {sli.id}-no-data",
            f"        expr: absent_over_time({_selector(sli.series[0] if sli.series else sli.count)}[2m])",
            "        labels:",
            "          severity: no-data",
        ]
    return "\n".join(lines) + "\n"


def _queries(sli: CounterSli, rate: bool = False) -> tuple[str, str]:
    wrap = (lambda selector: f"sum(rate({selector}[{WINDOW}]))") if rate else (lambda selector: f"sum({selector})")
    if sli.kind == AVAILABILITY:
        selectors = [_selector(rule, sli.skip_breakdowns) for rule in sli.series if not rule.only_bad]
        good = " + ".join(wrap(selector[:-1] + f',{sli.bad_label}!~"{sli.bad_pattern}"}}') for selector in selectors)
        total = " + ".join(
            wrap(_selector(rule)[:-1] + f',{sli.bad_label}=~"{sli.bad_pattern}"}}' if rule.only_bad else _selector(rule, sli.skip_breakdowns))
            for rule in sli.series
        )
        return good, total
    return wrap(_selector(sli.bucket)), wrap(_selector(sli.count))


def _selector(rule: SeriesMatch, skip: tuple[str, ...] = ()) -> str:
    """A PromQL selector. label="" keeps out the breakdown series that repeat requests already counted."""
    matchers = [f'{key}="{value}"' for key, value in rule.match.items()] + [f'{label}=""' for label in skip if label not in rule.match]
    labels = ",".join(matchers)
    return f"{rule.name}{{{labels}}}"


def _service(sli: CounterSli) -> str:
    for rule in (*sli.series, sli.count):
        if rule is not None:
            for key in ("destination_service", "source_workload"):
                if key in rule.match:
                    return rule.match[key]
    return sli.id


def _duration(length) -> str:
    minutes = int(length.total_seconds() // 60)
    return f"{minutes // 1440}d" if minutes % 1440 == 0 else f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"
