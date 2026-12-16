"""Versioned on-disk contracts. No credentials or cached GitHub state live here."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class WorksetError(Exception):
    """An actionable, expected user-facing error."""


def safe_component(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise ValueError(
            "use 1–64 letters, digits, underscores or hyphens; start with a letter/digit"
        )
    return value


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RepoConfig(Model):
    path: str
    remote: str = "origin"
    base: str | None = None
    github: str | None = None

    @field_validator("remote")
    @classmethod
    def validate_remote(cls, value: str) -> str:
        return safe_component(value)

    @field_validator("github")
    @classmethod
    def validate_github(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[\w.-]+/[\w.-]+", value, flags=re.ASCII):
            raise ValueError("github must be OWNER/REPO")
        return value


class WorkspaceConfig(Model):
    schema_version: Literal[1] = 1
    feature_root: str = ".workset/features"
    repos: dict[str, RepoConfig] = Field(min_length=1)

    @field_validator("repos")
    @classmethod
    def validate_aliases(cls, value: dict[str, RepoConfig]) -> dict[str, RepoConfig]:
        for alias in value:
            safe_component(alias)
        return value


class FeatureRepo(Model):
    source: str
    common_dir: str
    worktree: str
    remote: str
    remote_identity: str
    github: str | None
    base: str
    base_commit: str | None = None
    state: Literal["pending", "branch-created", "ready"] = "pending"

    @field_validator("base_commit")
    @classmethod
    def validate_commit(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
            raise ValueError("invalid full Git commit ID")
        return value


class Feature(Model):
    schema_version: Literal[1] = 1
    id: str
    title: str
    branch: str
    created_at: str
    repos: dict[str, FeatureRepo] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        return safe_component(value)
