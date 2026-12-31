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
            service.reserve(parent, "IS", "bad")
        service.approve(parent, d["version"])
        rid = service.reserve(parent, "IS", f"is{i}")
        service.finish(rid, {"status": "PASS", "metrics": {}, "checks": {}})
        if i == 3:
            with pytest.raises(ValueError):
                service.reserve(parent, "Test", "last")
        else:
            rid = service.reserve(parent, "Test", f"t{i}")
            assert service.reserve(parent, "Test", f"t{i}") == None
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
        rid = service.reserve(key, "IS", str(i))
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
    service.finish(service.reserve(key, "IS", "is"), {"status": "PASS"})
    for i in range(2):
        service.finish(service.reserve(key, "Test", str(i)), {"status": "FAIL"})

    def submit(request):
        try:
            return service.reserve(key, "Test", request)
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as executor:
        ids = list(executor.map(submit, ["third", "fourth"]))
    assert sum(bool(x) for x in ids) == 1
    service.initialize()
    assert service.history()[0]["status"] == "INTERRUPTED"
    assert service.history()[0]["used"] == 2
    retry = submit("after-restart")
    assert retry
    service.finish(retry, {"status": "FAIL"})
    assert not submit("over-limit")


def test_runs_without_a_verdict_do_not_use_attempts(tmp_path, strategy_payload):
    drafts = DraftStore(tmp_path / "a.db", "user")
    drafts.initialize()
    service = Research(drafts)
    service.initialize()
    keys, parent = [], None
    for i in range(2):
        d = drafts.save(str(i), strategy_payload, parent)
        parent = d["draft_id"]
        keys.append(parent)
        service.approve(parent, d["version"])
        service.finish(service.reserve(parent, "IS", f"is{i}"), {"status": "PASS"})

    first = service.reserve(keys[0], "Test", "first")
    second = service.reserve(keys[1], "Test", "second")
    service.finish(first, {"status": "ERROR"})
    # Slot 1 is free again while the sibling draft still holds slot 2.
    third = service.reserve(keys[0], "Test", "third")
    service.finish(second, {"status": "INCOMPLETE"})
    service.finish(third, {"status": "FAIL"})
    service.reserve(keys[0], "Test", "fourth")
    assert service.history()[0]["used"] == 3
    with pytest.raises(ValueError, match="한도"):
        service.reserve(keys[1], "Test", "fifth")


def test_restart_releases_attempts_charged_by_older_versions(tmp_path, strategy_payload):
    drafts = DraftStore(tmp_path / "a.db", "user")
    drafts.initialize()
    service = Research(drafts)
    service.initialize()
    key = drafts.save("q", strategy_payload, None)["draft_id"]
    service.approve(key, 1)
    service.finish(service.reserve(key, "IS", "is"), {"status": "PASS"})
    for i, status in enumerate(["INTERRUPTED", "ERROR", "FAIL"]):
        rid = service.reserve(key, "Test", str(i))
        with service.db(True) as db:
            db.execute("UPDATE runs SET status=? WHERE id=?", (status, rid))
    assert service.history()[0]["used"] == 3
    service.initialize()
    assert service.history()[0]["used"] == 1
