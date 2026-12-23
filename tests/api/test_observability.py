from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.ingest import IngestSettings


def test_authenticated_metrics_endpoint_returns_real_in_process_samples(tmp_path):
    app = create_app(
        IngestSettings(),
        bearer_token="observability-test-token",
        telemetry_path=tmp_path / "telemetry.jsonl",
        agent_checkpoint_db=tmp_path / "checkpoints.sqlite3",
    )
    with TestClient(app) as client:
        unauthorized = client.get("/observability/metrics")
        response = client.get(
            "/observability/metrics",
            headers={"Authorization": "Bearer observability-test-token"},
        )
        prometheus = client.get("/metrics")

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["workflows"]["total"] == 0
    assert prometheus.status_code == 200
    assert "atlas_workflow_runs_total" in prometheus.text


def test_metrics_endpoint_reports_recorded_workflow_and_never_metric_ids(
    tmp_path,
):
    app = create_app(
        IngestSettings(),
        bearer_token="observability-test-token",
        telemetry_path=tmp_path / "telemetry.jsonl",
        agent_checkpoint_db=tmp_path / "checkpoints.sqlite3",
    )
    with TestClient(app) as client:
        observability = app.state.observability
        with observability.workflow(
            "team", run_id="private-run-id", correlation_id="private-correlation"
        ) as workflow:
            workflow.finish(outcome="success", stop_reason="final")
        response = client.get(
            "/observability/metrics",
            headers={"Authorization": "Bearer observability-test-token"},
        )

    payload = response.json()
    assert payload["workflows"]["total"] == 1
    assert payload["workflows"]["success"] == 1
    assert payload["stop_reasons"] == {"final": 1}
    assert "private-run-id" not in str(payload)
    assert "private-correlation" not in str(payload)
