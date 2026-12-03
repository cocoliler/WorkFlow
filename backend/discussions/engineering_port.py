"""In-process boundary for the integrated planning and execution modules."""

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from spec_handoff.handoff import SubmissionRecord


class EngineeringModule(Protocol):
    destination_id: str

    def submit_spec(self, submission: SubmissionRecord) -> SubmissionRecord:
        """Commit an immutable revision using expected_revision and idempotency_key."""
        ...

    def read_plan(self, revision_id: UUID) -> Mapping | None:
        ...

    def read_planning_run(self, run_id: UUID) -> Mapping | None:
        """Read a planning run, including immutable diagnostic evidence_refs."""
        ...

    def read_attempt(self, run_id: UUID, task_id: str, attempt_id: str) -> Mapping | None:
        """Read the attempt's plan_revision_id, status and immutable evidence_refs."""
        ...
