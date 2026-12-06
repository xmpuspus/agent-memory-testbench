"""Contract, clock isolation and CLI behavior for the dated replay."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from memory_arena.cli import app
from memory_arena.replay import runner as replay
from memory_arena.replay.contracts import ReplayFixture, load_fixture


def _permit(case_id: str):
    return next(case for case in load_fixture().cases if case.id == case_id)


def _clone(case, **changes):
    return type(case).model_validate(case.model_dump(mode="json") | changes)


def _record(case, suffix: str):
    return next(row for row in case.records if row.id == f"permit-{suffix}").model_dump(mode="json")


def test_bundled_receipts_come_from_source_and_turn():
    fixture = load_fixture()
    report = replay.run_replay(fixture)
    assert report["cases"] == report["matched"] == 24
    assert report["failed"] == 0
    for case, receipt in zip(fixture.cases, report["receipts"], strict=True):
        assert receipt["case_id"] == case.id
        if receipt["status"] == "abstained":
            assert receipt["evidence_id"] is receipt["source_id"] is receipt["turn_id"] is None
            assert receipt["value"] is None
        else:
            source = next(record for record in case.records if record.id == receipt["evidence_id"])
            assert (receipt["source_id"], receipt["turn_id"]) == (source.source_id, source.turn_id)
            assert source.observable_at(case.cutoff)
            assert source.applicable_at(case.target_date)


@pytest.mark.parametrize(
    ("case_id", "status", "value"),
    [
        ("permit-historical", "answered", "30 days"),
        ("permit-not-yet-published", "abstained", None),
        ("permit-not-yet-ingested", "abstained", None),
    ],
)
def test_target_date_and_cutoff_are_independent(case_id, status, value):
    receipt = replay.replay_case(_permit(case_id))
    assert (receipt["status"], receipt["value"]) == (status, value)


def test_future_turns_never_reach_the_store_even_inside_an_observed_session(monkeypatch):
    case = _permit("permit-historical")
    original = _record(case, "old")
    future = _record(case, "future") | {"source_id": original["source_id"]}
    future_only_same_session = _clone(case, records=[original, future])
    without_future = _clone(case, records=[original])
    real_ingest = replay._Snapshot.ingest
    calls = []

    def capture(records):
        calls.append([row.id for row in records])
        return real_ingest(records)

    monkeypatch.setattr(replay._Snapshot, "ingest", staticmethod(capture))
    assert replay.replay_case(future_only_same_session) == replay.replay_case(without_future)
    assert calls == [[original["id"]], [original["id"]]]


def test_no_case_can_read_previous_case_ingest():
    before = _permit("permit-not-yet-published")
    after = _clone(before, cutoff="2026-10-16")
    assert replay.replay_case(after)["value"] == "60 days"
    assert replay.replay_case(before)["status"] == "abstained"


def test_digest_matches_shared_contract_ignores_order_and_changes_on_eligible_content():
    case = _permit("permit-historical")
    raw = case.model_dump(mode="json")["records"]
    eligible = sorted(
        (row for row in raw if row["id"] != "permit-future"),
        key=lambda row: row["id"],
    )
    canonical = json.dumps(eligible, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert replay.replay_case(case)["eligible_input_sha256"] == digest
    assert replay.replay_case(case) == replay.replay_case(_clone(case, records=raw[::-1]))
    eligible[0]["text"] += " Changed."
    changed = _clone(case, records=eligible)
    assert replay.replay_case(changed)["eligible_input_sha256"] != digest


@pytest.mark.parametrize("field", ["published_at", "ingested_at"])
def test_missing_observation_dates_never_ingest(field):
    case = _permit("permit-historical")
    invisible = _record(case, "old") | {field: None}
    receipt = replay.replay_case(_clone(case, records=[invisible]))
    assert receipt["status"] == "abstained"
    assert receipt["reason"] == "no_observed_subject"
    assert receipt["observed_session_ids"] == []
    assert receipt["lexical_candidates"] == []


def test_publication_tie_abstains_even_when_one_was_ingested_later():
    case = _permit("permit-historical")
    first = _record(case, "old")
    second = first | {
        "id": "tie",
        "turn_id": "tie",
        "value": "other",
        "ingested_at": "2026-09-03",
    }
    receipt = replay.replay_case(_clone(case, records=[first, second]))
    assert receipt["status"] == "abstained"
    assert receipt["reason"] == "ambiguous_publication"


def test_lexical_session_hit_is_not_a_turn_hit():
    case = _permit("permit-historical")
    correct = _record(case, "old") | {"text": "renewal"}
    decoy = _record(case, "similar") | {
        "source_id": correct["source_id"],
        "text": "trade permit renewal",
    }
    one = _clone(case, records=[correct, decoy])
    result = replay.run_replay(ReplayFixture(schema_version=1, cases=[one]), top_k=1)
    receipt = result["receipts"][0]
    assert receipt["lexical_session_hit"] is True
    assert receipt["lexical_turn_hit"] is False
    assert receipt["turn_id"] == correct["turn_id"]


def test_failed_store_does_not_count_as_correct_abstention(monkeypatch):
    def fail(_):
        raise replay.ReplayStoreError("test_store_failure")

    monkeypatch.setattr(replay._Snapshot, "ingest", staticmethod(fail))
    case = _permit("permit-not-yet-published")
    result = replay.run_replay(ReplayFixture(schema_version=1, cases=[case]))
    assert (result["failed"], result["matched"]) == (1, 0)
    assert result["receipts"][0]["status"] == "failed"
    assert result["receipts"][0]["reason"] == "test_store_failure"


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"cases": []},
    ],
)
def test_fixture_validation_rejects_invalid_envelope(tmp_path, changes):
    path = tmp_path / "fixture.json"
    payload = load_fixture().model_dump(mode="json") | changes
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        load_fixture(path)


def test_fixture_validation_rejects_duplicate_keys(tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text('{"schema_version":1,"schema_version":1,"cases":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_fixture(path)


def test_fixture_validation_rejects_invalid_date_and_duplicate_evidence():
    case = _permit("permit-historical")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _clone(case, cutoff="20261016")
    with pytest.raises(ValueError, match="record IDs"):
        _clone(case, records=case.model_dump(mode="json")["records"] * 2)


def test_cli_runs_from_outside_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["replay", "--top-k", "2"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["cases"] == report["matched"] == 24
    assert report["lexical_top_k"] == 2
    assert all(len(receipt["lexical_candidates"]) <= 2 for receipt in report["receipts"])


def test_cli_failure_is_a_nonzero_with_receipts(tmp_path):
    case = _permit("permit-historical")
    path = tmp_path / "fixture.json"
    raw = case.model_dump(mode="json")
    raw["expected"]["value"] = "incorrect expected value"
    path.write_text(json.dumps({"schema_version": 1, "cases": [raw]}), encoding="utf-8")
    result = CliRunner().invoke(app, ["replay", "--fixture", str(path)])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["matched"] == 0


def test_real_cli_imports_no_model_clients(tmp_path):
    entrypoint = shutil.which("memory-arena")
    if entrypoint is None:
        pytest.skip("requires installed memory-arena entry point")
    code = """
import runpy
import sys
from importlib.abc import MetaPathFinder

class ProviderGuard(MetaPathFinder):
    def find_spec(self, fullname, *args):
        forbidden = ("memory_arena.llm", "memory_arena.strategies", "openai", "anthropic")
        if any(fullname == p or fullname.startswith(p + ".") for p in forbidden):
            raise AssertionError(f"offline replay imported {fullname}")
        return None

sys.meta_path.insert(0, ProviderGuard())
runpy.run_path(sys.argv.pop(1), run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", code, entrypoint, "replay"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["matched"] == 24


def test_decision_does_not_consume_answer_key():
    case = _permit("permit-historical")
    wrong_expected = {"status": "answered", "evidence_id": "permit-new", "value": "wrong"}
    assert replay.replay_case(case) == replay.replay_case(_clone(case, expected=wrong_expected))


def test_cli_fixture_error_remains_separate_from_replay_results(tmp_path):
    result = CliRunner().invoke(app, ["replay", "--fixture", str(tmp_path / "missing.json")])
    assert result.exit_code == 2
    assert "Replay fixture error" in result.output
