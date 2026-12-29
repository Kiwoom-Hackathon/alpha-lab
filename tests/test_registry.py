import pytest
from backtest.engine import ENGINE
from registry.gates import CRITERIA
from translator.drafts import DraftStore
from registry.service import Research


def test_limits(tmp_path, strategy_payload):
    drafts = DraftStore(tmp_path / "a.db", "test")
    drafts.initialize()
    service = Research(drafts)
    service.initialize()
    parent = None
    for i in range(4):
        d = drafts.save(str(i), strategy_payload, parent)
        parent = d["draft_id"]
        with pytest.raises(ValueError):
            service.reserve(parent, "IS", "bad", False)
        service.approve(parent, d["version"])
        rid = service.reserve(parent, "IS", f"is{i}", False)
        service.finish(rid, {"status": "PASS", "metrics": {}, "checks": {}})
        if i == 3:
            with pytest.raises(ValueError):
                service.reserve(parent, "Test", "last", False)
        else:
            rid = service.reserve(parent, "Test", f"t{i}", False)
            assert service.reserve(parent, "Test", f"t{i}", False) == None
            service.finish(rid, {"status": "FAIL", "metrics": {"secret": 1337}})
    assert "secret" not in str(service.history())
    assert service.history()[0]["used"] == 3
    other = drafts.save(
        "other", {**strategy_payload, "expression": "rank(close)"}, None
    )
    with pytest.raises(ValueError, match="다른 아이디어"):
        drafts.save(
            "bypass",
            {**strategy_payload, "expression": "delta(close,1)/delay(close,1)"},
            other["draft_id"],
        )


def test_history_marks_outdated_versions(tmp_path, strategy_payload):
    store = DraftStore(tmp_path / "v.db", "one")
    store.initialize()
    service = Research(store)
    service.initialize()
    key = store.save("a", strategy_payload, None)["draft_id"]
    service.approve(key, 1)
    for i, (criteria, engine, expected) in enumerate([
        (CRITERIA, ENGINE, True), (CRITERIA, "old", False), ("old", ENGINE, False),
    ]):
        rid = service.reserve(key, "IS", str(i), False)
        service.finish(rid, {"status": "PASS", "criteria_version": criteria, "engine_version": engine})
        assert service.history()[0]["current"] is expected


def test_duplicate_idea_and_approval(tmp_path, strategy_payload):
    store = DraftStore(tmp_path / "b.db", "one")
    store.initialize()
    service = Research(store)
    service.initialize()
    a = store.save("a", strategy_payload, None)
    service.approve(a["draft_id"], 1)
    assert store.page()["items"] == []
    b = store.save(
        "b",
        {
            **strategy_payload,
            "intent": "renamed",
            "expression": "delta(close,1)/delay(close,1)",
        },
        None,
    )
    assert b["status"] == "pending"
    assert len({d["idea_id"] for d in service.drafts_list()}) == 1
    with pytest.raises(ValueError):
        service.approve(b["draft_id"], 2)


def test_concurrent_final_slot(tmp_path, strategy_payload):
    from concurrent.futures import ThreadPoolExecutor

    drafts = DraftStore(tmp_path / "a.db", "user")
    drafts.initialize()
    service = Research(drafts)
    service.initialize()
    key = drafts.save("q", strategy_payload, None)["draft_id"]
    service.approve(key, 1)
    service.finish(service.reserve(key, "IS", "is", False), {"status": "PASS"})
    for i in range(2):
        service.finish(service.reserve(key, "Test", str(i), False), {"status": "FAIL"})

    def submit(request):
        try:
            return service.reserve(key, "Test", request, False)
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as executor:
        ids = list(executor.map(submit, ["third", "fourth"]))
    assert sum(bool(x) for x in ids) == 1
    service.initialize()
    assert service.history()[0]["status"] == "INTERRUPTED"
    assert not submit("after-restart")
