"""Minimal job state machine with file-backed checkpoints (Stage 0)."""

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from ..errors import JobError

JOB_STATES = (
    "QUEUED",
    "RUNNING",
    "CHECKPOINTED",
    "RETRYING",
    "PAUSED",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
)


@dataclass
class Job:
    id: str
    state: str = "QUEUED"
    document_path: str = ""
    fingerprint: str = ""
    scene_id: str = ""
    completed_scenes: List[str] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "document_path": self.document_path,
            "fingerprint": self.fingerprint,
            "scene_id": self.scene_id,
            "completed_scenes": list(self.completed_scenes),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data) -> "Job":
        if not isinstance(data, dict):
            raise JobError("Invalid job state file.")
        state = data.get("state")
        if state not in JOB_STATES:
            raise JobError(f"Invalid job state: {state!r}.")
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex),
            state=state,
            document_path=str(data.get("document_path") or ""),
            fingerprint=str(data.get("fingerprint") or ""),
            scene_id=str(data.get("scene_id") or ""),
            completed_scenes=list(data.get("completed_scenes") or []),
            error=data.get("error"),
        )

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Optional["Job"]:
        if not path.exists():
            return None
        try:
            return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, JobError):
            return None
