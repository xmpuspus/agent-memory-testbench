"""Versioned local fixture and receipt types for dated evidence replay."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

SCHEMA_VERSION = 1
MAX_FIXTURE_BYTES = 2 * 1024 * 1024


def _parse_date(value: object) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("dates must use YYYY-MM-DD")
    return date.fromisoformat(value)


IsoDate = Annotated[date, BeforeValidator(_parse_date)]
NonBlank = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class EvidenceRecord(_StrictModel):
    id: NonBlank
    source_id: NonBlank
    turn_id: NonBlank
    text: NonBlank
    subject: NonBlank
    value: NonBlank
    effective_from: IsoDate
    effective_to: IsoDate | None
    published_at: IsoDate | None
    ingested_at: IsoDate | None

    @model_validator(mode="after")
    def _validate_window(self) -> EvidenceRecord:
        if self.effective_to is not None and self.effective_from >= self.effective_to:
            raise ValueError("effective_to must be after effective_from")
        return self

    def observable_at(self, cutoff: date) -> bool:
        return (
            self.published_at is not None
            and self.ingested_at is not None
            and max(self.published_at, self.ingested_at) <= cutoff
        )

    def applicable_at(self, target: date) -> bool:
        return self.effective_from <= target and (
            self.effective_to is None or target < self.effective_to
        )


class Expectation(_StrictModel):
    status: Literal["answered", "abstained"]
    evidence_id: NonBlank | None
    value: NonBlank | None

    @model_validator(mode="after")
    def _validate_outcome(self) -> Expectation:
        answered = self.status == "answered"
        if (self.evidence_id is not None) != answered or (self.value is not None) != answered:
            raise ValueError("only answered expectations carry evidence_id and value")
        return self


class ReplayCase(_StrictModel):
    id: NonBlank
    family: NonBlank
    subject: NonBlank
    query: NonBlank
    target_date: IsoDate
    cutoff: IsoDate
    records: list[EvidenceRecord]
    expected: Expectation

    @model_validator(mode="after")
    def _validate_records(self) -> ReplayCase:
        if len({record.id for record in self.records}) != len(self.records):
            raise ValueError("record IDs must be unique within each case")
        turn_keys = {(record.source_id, record.turn_id) for record in self.records}
        if len(turn_keys) != len(self.records):
            raise ValueError("session and turn pairs must be unique within each case")
        if self.expected.evidence_id is not None and not any(
            record.id == self.expected.evidence_id for record in self.records
        ):
            raise ValueError("expected evidence ID must name a record in this case")
        return self


class ReplayFixture(_StrictModel):
    schema_version: Literal[1]
    cases: Annotated[list[ReplayCase], Field(min_length=1)]

    @model_validator(mode="after")
    def _validate_cases(self) -> ReplayFixture:
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("case IDs must be unique within a fixture")
        return self


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_fixture(path: Path | None = None) -> ReplayFixture:
    resource = path if path is not None else files("memory_arena") / "data/replay/fixture.json"
    with resource.open("rb") as stream:
        content = stream.read(MAX_FIXTURE_BYTES + 1)
    if len(content) > MAX_FIXTURE_BYTES:
        raise ValueError("replay fixture exceeds 2 MiB")
    raw = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object)
    # JSON booleans aren't version numbers, even though True == 1 in Python.
    if not isinstance(raw, dict) or type(raw.get("schema_version")) is not int:
        raise ValueError("schema_version must be an integer")
    return ReplayFixture.model_validate(raw)


def eligible_input_sha256(records: list[EvidenceRecord]) -> str:
    payload = [record.model_dump(mode="json") for record in sorted(records, key=lambda r: r.id)]
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
