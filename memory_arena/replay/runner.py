"""Offline as-of replay over fresh session and turn snapshots."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Literal

from memory_arena.replay.contracts import (
    SCHEMA_VERSION,
    EvidenceRecord,
    ReplayCase,
    ReplayFixture,
    eligible_input_sha256,
)
from memory_arena.sessions.schema import Session, Turn

BASELINE = "session_turn_dated_reference_v1"
_TOKEN = re.compile(r"\w+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.casefold())


class ReplayStoreError(RuntimeError):
    """The replay store could not produce a complete cutoff snapshot."""


@dataclass(frozen=True)
class _Snapshot:
    sessions: tuple[Session, ...]
    evidence: dict[tuple[str, str], EvidenceRecord]

    @classmethod
    def ingest(cls, records: list[EvidenceRecord]) -> _Snapshot:
        """Construct a new store with eligible turns only, even within a session."""
        by_session: dict[str, list[Turn]] = defaultdict(list)
        evidence = {}
        for row in records:
            if row.published_at is None or row.ingested_at is None:
                raise ReplayStoreError("missing_observation_date")
            key = (row.source_id, row.turn_id)
            if key in evidence:
                raise ReplayStoreError("duplicate_turn")
            evidence[key] = row
            by_session[row.source_id].append(
                Turn(
                    id=row.turn_id,
                    session_id=row.source_id,
                    role="user",
                    timestamp=row.ingested_at.isoformat(),
                    content=row.text,
                )
            )
        return cls(
            sessions=tuple(
                Session(id=session_id, turns=turns) for session_id, turns in by_session.items()
            ),
            evidence=evidence,
        )

    def _turns(self) -> list[Turn]:
        return [turn for session in self.sessions for turn in session.turns]

    def facts(self) -> list[EvidenceRecord]:
        return [self.evidence[(turn.session_id, turn.id)] for turn in self._turns()]

    def lexical_candidates(self, query: str, top_k: int) -> list[dict[str, str | float]]:
        """Diagnose lexical recall independently of the metadata reference rule."""
        tokens = set(_tokenize(query))
        turns = [(turn, _tokenize(turn.content)) for turn in self._turns()]
        turns = [(turn, words) for turn, words in turns if words]
        if not turns or not tokens:
            return []
        # Positive-IDF BM25 diagnostic, with collection stats computed only
        # from the fresh observed turns. This is not the legacy LLM strategy.
        counts = [Counter(words) for _, words in turns]
        lengths = [len(words) for _, words in turns]
        mean_length = sum(lengths) / len(lengths)
        terms = sorted(tokens)
        term_counts = {term: sum(term in row for row in counts) for term in terms}
        idf = {
            term: math.log1p((len(turns) - count + 0.5) / (count + 0.5))
            for term, count in term_counts.items()
        }
        k1, b = 1.5, 0.75
        scores = [
            math.fsum(
                idf[term]
                * count[term]
                * (k1 + 1)
                / (count[term] + k1 * (1 - b + b * length / mean_length))
                for term in terms
                if count[term]
            )
            for count, length in zip(counts, lengths, strict=True)
        ]
        candidates = [
            {
                "evidence_id": self.evidence[(turn.session_id, turn.id)].id,
                "source_id": turn.session_id,
                "turn_id": turn.id,
                "score": float(score),
            }
            for (turn, words), score in zip(turns, scores, strict=True)
            if tokens.intersection(words)
        ]
        return sorted(
            candidates,
            key=lambda row: (-float(row["score"]), str(row["evidence_id"])),
        )[:top_k]


def _decide(facts: list[EvidenceRecord], case: ReplayCase) -> tuple[EvidenceRecord | None, str]:
    matching = [row for row in facts if row.subject == case.subject]
    if not matching:
        return None, "no_observed_subject"
    applicable = [row for row in matching if row.applicable_at(case.target_date)]
    if not applicable:
        return None, "no_applicable_evidence"
    observed = [row for row in applicable if row.published_at is not None]
    if not observed:
        raise ReplayStoreError("missing_publication_date")
    latest = max(row.published_at for row in observed if row.published_at is not None)
    winners = [row for row in observed if row.published_at == latest]
    if len(winners) != 1:
        return None, "ambiguous_publication"
    return winners[0], "unique_latest_applicable"


def replay_case(case: ReplayCase, top_k: int = 5) -> dict:
    """Build from cutoff-eligible input before any ingest or ranking."""
    if top_k < 1:
        raise ValueError("top_k must be positive")

    eligible = sorted(
        (record for record in case.records if record.observable_at(case.cutoff)),
        key=lambda record: record.id,
    )
    status: Literal["answered", "abstained", "failed"]
    selected = None
    lexical = []
    sessions: list[str] = []
    try:
        store = _Snapshot.ingest(eligible)
        sessions = sorted(session.id for session in store.sessions)
        lexical = store.lexical_candidates(case.query, top_k)
        selected, reason = _decide(store.facts(), case)
        status = "answered" if selected is not None else "abstained"
    except ReplayStoreError as exc:
        status, reason = "failed", str(exc)
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": case.id,
        "family": case.family,
        "target_date": case.target_date.isoformat(),
        "cutoff": case.cutoff.isoformat(),
        "eligible_input_sha256": eligible_input_sha256(eligible),
        "status": status,
        "evidence_id": selected.id if selected else None,
        "source_id": selected.source_id if selected else None,
        "turn_id": selected.turn_id if selected else None,
        "value": selected.value if selected else None,
        "reason": reason,
        "observed_session_ids": sessions,
        "observed_turn_count": len(eligible) if status != "failed" else None,
        "lexical_candidates": lexical,
    }


def run_replay(fixture: ReplayFixture, top_k: int = 5) -> dict:
    """Grade after decisions, keeping abstentions and infrastructure failures distinct."""
    receipts = []
    for case in fixture.cases:
        receipt = replay_case(case, top_k=top_k)
        expected = case.expected
        expected_record = next((r for r in case.records if r.id == expected.evidence_id), None)
        candidates = receipt["lexical_candidates"]
        receipt["expectation_matched"] = all(
            receipt[field] == getattr(expected, field)
            for field in ("status", "evidence_id", "value")
        )
        receipt["lexical_session_hit"] = (
            any(row["source_id"] == expected_record.source_id for row in candidates)
            if expected_record and receipt["status"] != "failed"
            else None
        )
        receipt["lexical_turn_hit"] = (
            any(
                (row["source_id"], row["turn_id"])
                == (expected_record.source_id, expected_record.turn_id)
                for row in candidates
            )
            if expected_record and receipt["status"] != "failed"
            else None
        )
        receipts.append(receipt)
    return {
        "schema_version": SCHEMA_VERSION,
        "baseline": BASELINE,
        "lexical_top_k": top_k,
        "cases": len(receipts),
        "matched": sum(receipt["expectation_matched"] for receipt in receipts),
        "failed": sum(receipt["status"] == "failed" for receipt in receipts),
        "receipts": receipts,
    }
