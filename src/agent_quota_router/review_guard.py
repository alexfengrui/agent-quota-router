"""Enforce reviewer independence and persist per-job decisions."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from ._journal import append, events, locked


def _identity(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Review identities and job IDs must be nonempty")
    return value.strip().casefold()


class CrossModelReviewGuard:
    def __init__(
        self,
        audit_path: str | Path = "reviews.jsonl",
        *,
        strict: bool = True,
        max_rounds: int = 3,
        provider_families: dict[str, str] | None = None,
    ) -> None:
        if type(max_rounds) is not int or max_rounds < 1:
            raise ValueError("max_rounds must be a positive integer")
        self._path = Path(audit_path)
        self._strict = strict
        self._max_rounds = max_rounds
        self._families = {
            _identity(alias): _identity(family)
            for alias, family in (provider_families or {}).items()
        }

    def _family(self, provider: str) -> str:
        full = _identity(provider)
        if full in self._families:
            return self._families[full]
        prefix = full.split("/", 1)[0].strip()
        return self._families.get(prefix, prefix)

    def check(
        self, author_model: str, author_provider: str, reviewer_model: str, reviewer_provider: str
    ) -> bool:
        author = self._family(author_provider)
        reviewer = self._family(reviewer_provider)
        if _identity(author_model) == _identity(reviewer_model):
            raise ValueError("Reviewer must use a different model")
        if self._strict and author == reviewer:
            raise ValueError("Reviewer must use a different provider family")
        return True

    def record(
        self,
        job_id: str,
        verdict: Literal["PASS", "BLOCK"],
        *,
        author_model: str,
        author_provider: str,
        reviewer_model: str,
        reviewer_provider: str,
    ) -> dict[str, str | int]:
        _identity(job_id)
        job_id = job_id.strip()
        self.check(author_model, author_provider, reviewer_model, reviewer_provider)
        if verdict not in ("PASS", "BLOCK"):
            raise ValueError("Expected PASS or BLOCK")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with locked(self._path):
            self._path.touch(exist_ok=True)
            previous = sum(1 for entry in events(self._path) if entry["job_id"] == job_id)
            if previous >= self._max_rounds:
                raise ValueError("Review round limit reached")
            receipt = {
                "job_id": job_id,
                "round": previous + 1,
                "verdict": verdict,
                "author_model": author_model,
                "author_provider": author_provider,
                "reviewer_model": reviewer_model,
                "reviewer_provider": reviewer_provider,
                "ts": datetime.now(timezone.utc).isoformat(),
            }
            append(self._path, receipt)
            return receipt
