"""A made-up incident on services that appear in no fixture, shared by the attribution tests."""
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.attribute import ServiceAttribution, attribute
from chabagan.core.observe import observe

from conftest import SLO_YAML
from factories import dataset_contents, failing_traffic, log, metric, revision, span
from fakes import FakeTelemetry

EDGE, CALLER, UPSTREAM, SIBLING = "front-door", "shop-api", "stock-svc", "stock-cache"
CLUSTER = f"outbound|8080||{UPSTREAM}.shop.svc.cluster.local"
POOL_FIELD = "trafficPolicy.connectionPool.tcp.maxConnections"
COMMIT = "feed123"


def made_up_config(tmp_path):
    path = tmp_path / "slo.yaml"
    path.write_text(SLO_YAML.replace("payments-api", CALLER).replace("gateway-edge", EDGE), encoding="utf-8")
    return load_slo_config(path)


def overflow_incident(**overrides):
    """A pool overflow between shop-api and stock-svc, with a pool limit lowered ten minutes ago."""
    records = {
        "metric_series": [
            metric("m1", "envoy_cluster_upstream_rq_pending_overflow", 100, cluster=CLUSTER, workload=CALLER),
            metric("m2", "kube_deployment_status_replicas_ready", 4, deployment=UPSTREAM),
        ],
        "log_lines": [log("l1", CALLER, '{"msg":"reset reason: overflow","upstream":"stock-svc"}', flags="UO")],
        "trace_spans": [
            span("s1", CALLER, "CLIENT", {"http.response.status_code": 503, "server.address": UPSTREAM, "response_flags": "UO"}),
            span("s2", UPSTREAM, "SERVER", {"http.response.status_code": 200}, trace="trace-2", failed=False),
        ],
        "config_revisions": [revision("r1", UPSTREAM, POOL_FIELD, "300", "30", sha=COMMIT)],
    }
    records.update(overrides)
    return dataset_contents(failing_traffic(CALLER), [CALLER, UPSTREAM, SIBLING, EDGE], **records)


def attribution_for(contents, config, reasoner=None) -> ServiceAttribution:
    telemetry = FakeTelemetry(contents)
    report = observe(contents.dataset, config, telemetry)
    return attribute(report, config, telemetry, telemetry, telemetry, telemetry, reasoner).services[0]
