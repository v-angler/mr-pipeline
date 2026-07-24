"""Data structures for full-pipeline orchestration."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class PipelineRunStatus(str, Enum):
    """Lifecycle states for one full-pipeline run."""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PipelineStageStatus(str, Enum):
    """Lifecycle states for a stage inside a full-pipeline run."""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


@dataclass
class PipelineRun:
    """Persisted metadata for one full-pipeline run."""

    status: PipelineRunStatus = PipelineRunStatus.CREATED
    config: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    failure_message: str | None = None
    id: int | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass
class PipelineStageRun:
    """Persisted metadata for one stage inside a full-pipeline run."""

    pipeline_run_id: int
    stage_name: str
    stage_order: int
    status: PipelineStageStatus = PipelineStageStatus.CREATED
    input: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)
    failure_message: str | None = None
    id: int | None = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass
class PipelineExecutionContext:
    """In-memory state shared by serial pipeline stages."""

    pipeline_run_id: int
    config: dict[str, Any]
    values: dict[str, Any] = field(default_factory=dict)


PipelineStageRunner = Callable[[PipelineExecutionContext], dict[str, Any] | None]


@dataclass
class PipelineStage:
    """Executable stage definition for serial orchestration."""

    name: str
    input: dict[str, Any]
    runner: PipelineStageRunner
