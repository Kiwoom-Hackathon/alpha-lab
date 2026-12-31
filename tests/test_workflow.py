from fastapi.testclient import TestClient
from translator.server import create_app


def test_http_flow(tmp_path, strategy_payload, monkeypatch):
    from ui import api
    monkeypatch.setenv("ALPHA_UI_PORT","15173")

    def fake(spec, period, pool, **kwargs):
        return {
            "status": "PASS",
            "metrics": {"peer_corr": None},
            "checks": {},
            "chart": [],
            "secret": "hidden",
            "excess": {},
            "criteria_version": api.CRITERIA,
            "policy": api.load_policy(),
            "data_version": "fixture",
        }

    monkeypatch.setattr(api.ingest, "cache_issue", lambda _: None)
    monkeypatch.setattr(api, "snapshot", lambda **kwargs: {})
    monkeypatch.setattr(api, "research_version", lambda: "fixture")
    monkeypatch.setattr("registry.pool.recheck", lambda *args: None)
    monkeypatch.setattr(api.BacktestWorker, "run", staticmethod(fake))
    with TestClient(
        create_app(tmp_path / "a.db", auto_prepare=False), base_url="http://127.0.0.1:8000"
    ) as c:
        assert c.post("/api/drafts", json={}).status_code == 403
        for origin in ("http://localhost:15174", "http://example.org:15173"):
            assert c.get("/api/session", headers={"Origin":origin}).status_code == 403
        c.headers["Origin"]="http://127.0.0.1:15173"
        token = c.get("/api/session").json()["token"]
        c.headers["X-Alpha-Session"] = token
        d = c.post(
            "/api/drafts", json={"request_id": "a", "spec": strategy_payload}
        ).json()
        key = d["draft_id"]
        item = dict(draft=key, period="IS", request="b")
        assert c.post("/api/run", json={**item, "demo": True}).status_code == 422
        assert c.post("/api/run", json=item).status_code == 400
        assert c.post("/api/approve", json={"draft": key, "version": 1}).is_success
        assert c.post("/api/run", json=item).is_success
        assert c.post(
            "/api/run", json={**item, "period": "Test", "request": "c"}
        ).is_success
        resp = c.get("/api/state")
        assert "hidden" not in resp.text
        runs = resp.json()["runs"]
        assert len(runs) == 2 and runs[0]["candidate"] and runs[0]["used"] == 1
        assert c.get("/api/chart/" + runs[0]["id"]).status_code == 400
