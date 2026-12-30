import pytest
from fastapi.testclient import TestClient
from translator import server
from translator.server import create_app


def test_tools(tmp_path, strategy_payload):
    db = tmp_path / "test.db"
    with TestClient(create_app(db, auto_prepare=False), base_url="http://127.0.0.1:8000") as client:
        assert client.get("/health").is_success

        def rpc(method, params):
            response = client.post("/mcp", json=dict(jsonrpc="2.0", id=1, method=method, params=params),
                                   headers={"Accept": "application/json, text/event-stream"})
            return response.json()["result"]

        def call(name, **kwargs):
            return rpc("tools/call", {"name": name, "arguments": kwargs})

        assert {t["name"] for t in rpc("tools/list", {})["tools"]} == {
            "get_available_fields", "get_operators", "get_strategy_schema",
            "validate_expression", "save_strategy_draft", "list_strategy_drafts"}
        assert call("run_test")["isError"]
        assert not call("validate_expression", expression="raw_open")["structuredContent"]["valid"]
        def save(**patch):
            return call("save_strategy_draft", request_id="one", spec={**strategy_payload, **patch})

        assert save(approved=True)["isError"]
        assert save(expression="raw_open")["isError"]
        saved = save()["structuredContent"]
        assert saved["status"] == "pending" and saved == save()["structuredContent"]
        assert save(intent="changed")["isError"]
        assert len(call("list_strategy_drafts")["structuredContent"]["items"]) == 1
        assert call("save_strategy_draft", request_id="child", parent_id="unknown",
                    spec=strategy_payload)["isError"]
        child = call("save_strategy_draft", request_id="child", parent_id=saved["draft_id"],
                     spec={**strategy_payload, "unsupported": ["수급"]})["structuredContent"]
        assert (child["status"], child["version"]) == ("unsupported", 2)
        assert client.get("/health", headers={"Host":"untrusted.example"}).status_code == 400
    from translator.drafts import DraftStore
    assert DraftStore(db, "another").page()["items"] == []


@pytest.mark.parametrize("env,dotenv,encoding,author", [
    (None, "ALPHA_AUTHOR=alice\n", "utf-8", "alice"),
    ("  ", "ALPHA_AUTHOR=alice\n", "utf-8-sig", "alice"),
    ("bob", "ALPHA_AUTHOR=alice\n", "utf-8", "bob"),
    (None, "ALPHA_AUTHOR=\n", "utf-8", "local"),
    (None, None, None, "local"),
])
def test_author_falls_back_to_dotenv(tmp_path, monkeypatch, env, dotenv, encoding, author):
    monkeypatch.setattr(server.common, "ROOT", tmp_path)
    monkeypatch.delenv("ALPHA_AUTHOR", raising=False)
    if env is not None:
        monkeypatch.setenv("ALPHA_AUTHOR", env)
    if dotenv is not None:
        (tmp_path / ".env").write_text(dotenv, encoding=encoding)
    app = create_app(tmp_path / "app.db", auto_prepare=False)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        assert client.get("/api/state").json()["author"] == author
