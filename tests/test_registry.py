import pytest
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
