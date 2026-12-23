"""
WorkflowResolver: Resolve GitHub Actions workflows by exact display or file name.

- Exact matches only (no lowercasing or fuzzy matching)
- Caches per-repo resolver instances, re-listing workflows when a lookup misses
- Reads the declared name from the workflow file when GitHub reports the file path
  as the workflow name, as it does after a run fails at startup
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

import github
import yaml

from .github_client_helper import GHClientFactory
from .utils import RetryWithBackoff


# Minimum delay between workflow list refreshes, and between attempts to read a
# workflow file after a failed read.
REFRESH_COOLDOWN_SECONDS = 60.0


@dataclass(frozen=True)
class WorkflowRef:
    """Reference to a workflow's identities in a repository."""

    display_name: str
    file_name: str  # basename, e.g., "pull.yml"


@dataclass(frozen=True)
class WorkflowInputSupport:
    """Describes which workflow_dispatch inputs a workflow accepts."""

    jobs_to_include: bool = False
    tests_to_include: bool = False

    @property
    def supports_filtering(self) -> bool:
        """True if workflow supports any filtering inputs."""
        return self.jobs_to_include or self.tests_to_include


class WorkflowResolver:
    """Caches workflows for a repo and resolves by exact names.

    Usage:
        resolver = WorkflowResolver.get("owner/repo")
        wf = resolver.resolve("pull")        # display name
        wf = resolver.resolve("pull.yml")    # file basename
    """

    def __init__(
        self, repo_full_name: str, repository: "github.Repository.Repository"
    ) -> None:
        if re.match(r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+$", repo_full_name) is None:
            raise ValueError(
                f"Invalid repo format: {repo_full_name}. Expected 'owner/repo'."
            )
        if repository is None or not isinstance(
            repository, github.Repository.Repository
        ):
            raise ValueError(f"Invalid repository object for {repo_full_name}.")

        self._repo_full_name = repo_full_name
        self._repository = repository
        self._by_display: dict[str, WorkflowRef] = {}
        self._by_file: dict[str, WorkflowRef] = {}
        self._by_path: dict[str, WorkflowRef] = {}
        self._input_support_cache: dict[str, WorkflowInputSupport] = {}
        # File name -> path of workflows listed under their path whose declared
        # name has not been read from the workflow file.
        self._path_named: dict[str, str] = {}
        # Path -> last real name seen, so that a refresh cannot lose a name.
        self._known_names: dict[str, str] = {}
        self._last_refresh: Optional[float] = None
        self._contents_failed_at: Optional[float] = None
        self._not_found_at: dict[str, float] = {}
        self._build_indices()

    @staticmethod
    @lru_cache(maxsize=None)
    def get(repo: str) -> "WorkflowResolver":
        """Get a cached resolver for a repo in owner/repo format.

        Internally creates a GitHub Repository client using GHClientFactory when
        available; otherwise falls back to an anonymous client for public repos.
        """
        for attempt in RetryWithBackoff():
            with attempt:
                repository = GHClientFactory().client.get_repo(repo)
                return WorkflowResolver(repo_full_name=repo, repository=repository)

    def resolve(self, input_name: str) -> Optional[WorkflowRef]:
        """Resolve by exact display name, file basename, or full path.

        Returns None if no exact match is found.
        """
        ref = self._lookup(input_name)
        if ref is not None and ref.file_name not in self._path_named:
            return ref

        self._refresh_if_stale()
        ref = self._lookup(input_name)
        if ref is not None:
            if ref.file_name in self._path_named:
                self._recover_declared_name(ref.file_name)
                ref = self._lookup(input_name)
            return ref

        # Most workflows are named after their file, so try that file first.
        for file_name in sorted(
            self._path_named,
            key=lambda f: os.path.splitext(f)[0].lower() != input_name.lower(),
        ):
            self._recover_declared_name(file_name)
            ref = self._lookup(input_name)
            if ref is not None:
                return ref
        return None

    def _lookup(self, input_name: str) -> Optional[WorkflowRef]:
        return (
            self._by_display.get(input_name)
            or self._by_file.get(input_name)
            or self._by_path.get(input_name)
        )

    def require(self, input_name: str) -> WorkflowRef:
        """Resolve or raise ValueError with a helpful message."""
        ref = self.resolve(input_name)
        if ref is None:
            display = ", ".join(sorted(self._by_display))
            files = ", ".join(sorted(self._by_file))
            raise ValueError(
                f"Workflow '{input_name}' not found in {self._repo_full_name}. "
                f"Available display names: [{display}]. Available files: [{files}]"
            )
        return ref

    def _build_indices(self) -> None:
        for attempt in RetryWithBackoff():
            with attempt:
                by_display: dict[str, WorkflowRef] = {}
                by_file: dict[str, WorkflowRef] = {}
                by_path: dict[str, WorkflowRef] = {}
                path_named: dict[str, str] = {}
                for w in self._repository.get_workflows():
                    # Skip disabled workflows (deleted files may leave stale entries)
                    state = getattr(w, "state", "") or ""
                    if state != "active":
                        continue
                    name = getattr(w, "name", "") or ""
                    path = getattr(w, "path", "") or ""
                    base = os.path.basename(path) if path else ""
                    if not (name and base):
                        continue
                    if name == path:
                        name = self._known_names.get(path, path)
                    else:
                        self._known_names[path] = name
                    ref = WorkflowRef(display_name=name, file_name=base)
                    if not self._add_display_name(by_display, ref):
                        continue
                    by_file[base] = ref
                    by_path[path] = ref
                    if name == path:
                        path_named[base] = path

        self._by_display = by_display
        self._by_file = by_file
        self._by_path = by_path
        self._path_named = path_named
        self._input_support_cache = {}
        self._last_refresh = time.monotonic()

    @staticmethod
    def _add_display_name(by_display: dict[str, WorkflowRef], ref: WorkflowRef) -> bool:
        """Index ref by display name unless another workflow already has that name."""
        existing = by_display.setdefault(ref.display_name, ref)
        if existing is ref:
            return True
        logging.warning(
            "Duplicate workflow display name '%s': %s vs %s, keeping %s",
            ref.display_name,
            existing.file_name,
            ref.file_name,
            existing.file_name,
        )
        return False

    @staticmethod
    def _in_cooldown(since: Optional[float]) -> bool:
        return since is not None and time.monotonic() - since < REFRESH_COOLDOWN_SECONDS

    def _refresh_if_stale(self) -> None:
        """Re-list workflows, keeping the current indices if GitHub fails."""
        if self._in_cooldown(self._last_refresh):
            return
        try:
            self._build_indices()
        except Exception:
            logging.warning(
                "Failed to refresh workflows of %s, keeping the cached list",
                self._repo_full_name,
                exc_info=True,
            )
            self._last_refresh = time.monotonic()

    def _recover_declared_name(self, file_name: str) -> None:
        """Re-index a workflow listed under its path by the name its file declares."""
        if self._in_cooldown(self._contents_failed_at) or self._in_cooldown(
            self._not_found_at.get(file_name)
        ):
            return

        path = self._path_named[file_name]
        try:
            yaml_content = self._fetch_workflow_yaml(path)
        except Exception:
            logging.warning(
                "Failed to read the workflow name from %s", path, exc_info=True
            )
            self._contents_failed_at = time.monotonic()
            return
        if yaml_content is None:
            self._not_found_at[file_name] = time.monotonic()
            return

        del self._path_named[file_name]
        workflow = self._load_workflow_yaml(yaml_content)
        self._input_support_cache[file_name] = self._extract_input_support(workflow)

        name = workflow.get("name")
        if not isinstance(name, str) or not name.strip():
            return
        ref = WorkflowRef(display_name=name.strip(), file_name=file_name)
        self._by_file[file_name] = ref
        self._by_path[path] = ref
        self._by_display.pop(path, None)
        if self._add_display_name(self._by_display, ref):
            self._known_names[path] = ref.display_name

    def get_input_support(self, workflow_name: str) -> WorkflowInputSupport:
        """Check if workflow supports filtering inputs by parsing its YAML.

        Args:
            workflow_name: Display name or file name of the workflow

        Returns:
            WorkflowInputSupport describing which inputs are accepted
        """
        ref = self.require(workflow_name)

        if ref.file_name in self._input_support_cache:
            return self._input_support_cache[ref.file_name]

        yaml_content = self._fetch_workflow_yaml(f".github/workflows/{ref.file_name}")
        if yaml_content is None:
            return WorkflowInputSupport()
        support = self._parse_workflow_inputs(yaml_content)
        self._input_support_cache[ref.file_name] = support
        return support

    def _fetch_workflow_yaml(self, path: str) -> Optional[str]:
        """Fetch a workflow file from GitHub, or None if it does not exist.

        GitHub keeps listing some deleted workflows as active, so a missing file
        is an expected answer and is not retried.
        """
        for attempt in RetryWithBackoff():
            with attempt:
                try:
                    contents = self._repository.get_contents(path)
                except github.UnknownObjectException:
                    logging.warning("Workflow file %s not found", path, exc_info=True)
                    return None
                return contents.decoded_content.decode("utf-8")

    def _parse_workflow_inputs(self, yaml_content: str) -> WorkflowInputSupport:
        """Parse workflow YAML content to detect supported dispatch inputs.

        Args:
            yaml_content: Raw YAML content of the workflow file

        Returns:
            WorkflowInputSupport with detected input support
        """
        return self._extract_input_support(self._load_workflow_yaml(yaml_content))

    @staticmethod
    def _load_workflow_yaml(yaml_content: str) -> dict:
        """Parse workflow YAML, returning an empty dict if it is not a valid mapping."""
        try:
            workflow = yaml.safe_load(yaml_content)
        except Exception:
            logging.warning("Failed to parse workflow YAML", exc_info=True)
            return {}
        return workflow if isinstance(workflow, dict) else {}

    def _extract_input_support(self, workflow: dict) -> WorkflowInputSupport:
        # YAML 1.1 parses "on" as boolean True, so check for both
        on_section = workflow.get("on") or workflow.get(True) or {}
        if not isinstance(on_section, dict):
            # Simple triggers like "on: push" or "on: [push, pull_request]"
            return WorkflowInputSupport()

        workflow_dispatch = on_section.get("workflow_dispatch", {})
        if not isinstance(workflow_dispatch, dict):
            return WorkflowInputSupport()

        inputs = workflow_dispatch.get("inputs", {})
        if not isinstance(inputs, dict):
            return WorkflowInputSupport()

        support = WorkflowInputSupport(
            jobs_to_include="jobs-to-include" in inputs,
            tests_to_include="tests-to-include" in inputs,
        )

        logging.debug(
            "Workflow %s input support: jobs=%s, tests=%s",
            self._repo_full_name,
            support.jobs_to_include,
            support.tests_to_include,
        )

        return support
