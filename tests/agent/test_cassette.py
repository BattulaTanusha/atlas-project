import json

import pytest

from atlas.agent.cassette import Cassette, CassetteMiss


def test_request_hash_is_canonical_and_does_not_store_request_content(
    tmp_path,
) -> None:
    path = tmp_path / "synthetic-calls.jsonl"
    cassette = Cassette(path, "record")
    request = {"query": "synthetic fixture only", "owner": ["team-a"]}
    first_hash = cassette.request_hash("search_kb", request)
    reordered_hash = cassette.request_hash(
        "search_kb", {"owner": ["team-a"], "query": "synthetic fixture only"}
    )

    assert first_hash == reordered_hash
    cassette.record(
        "search_kb",
        request,
        {"results": [{"id": "fixture-1", "text": "synthetic result"}]},
        synthetic=True,
    )
    serialized = path.read_text(encoding="utf-8")
    assert "synthetic fixture only" not in serialized
    assert "synthetic result" in serialized


def test_replay_matches_exact_request_and_changed_prompt_misses(tmp_path) -> None:
    path = tmp_path / "replay.jsonl"
    cassette = Cassette(path, "record")
    cassette.record(
        "chat",
        {"prompt": "synthetic prompt A"},
        {"answer": "synthetic answer"},
        synthetic=True,
    )

    replay = Cassette(path, "replay")
    assert replay.replay("chat", {"prompt": "synthetic prompt A"}) == {
        "answer": "synthetic answer"
    }
    with pytest.raises(CassetteMiss):
        replay.replay("chat", {"prompt": "synthetic prompt B"})


def test_cassette_rejects_live_data_and_conflicting_records(tmp_path) -> None:
    cassette = Cassette(tmp_path / "calls.jsonl", "record")
    request = {"query": "fixture"}
    with pytest.raises(ValueError, match="synthetic data"):
        cassette.record("search", request, {"result": "x"}, synthetic=False)

    cassette.record("search", request, {"result": "first"}, synthetic=True)
    with pytest.raises(ValueError, match="Conflicting"):
        cassette.record("search", request, {"result": "second"}, synthetic=True)


def test_cassette_rejects_corrupted_or_nonfixture_files(tmp_path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text(
        json.dumps({"request_hash": "0" * 64, "response": {}, "synthetic": False}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="invalid"):
        Cassette(path, "replay")
