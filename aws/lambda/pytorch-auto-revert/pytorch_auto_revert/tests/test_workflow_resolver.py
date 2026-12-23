import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import github


# Ensure package import when running from repo root
sys.path.insert(0, "aws/lambda/pytorch-auto-revert")

from pytorch_auto_revert.github_client_helper import GHClientFactory
from pytorch_auto_revert.workflow_resolver import (
    REFRESH_COOLDOWN_SECONDS,
    WorkflowResolver,
)


class TestWorkflowResolverRealRepo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            GHClientFactory.setup_client(token=token)
        else:
            raise unittest.SkipTest(
                "Skipping real GitHub resolver tests: GITHUB_TOKEN not configured"
            )

    def test_resolve_pull_workflow(self):
        resolver = WorkflowResolver.get("pytorch/pytorch")

        # Resolve by display name
        pull_by_name = resolver.resolve("pull")
        self.assertIsNotNone(pull_by_name, "Expected to resolve 'pull' by display name")
        self.assertEqual(pull_by_name.display_name, "pull")

        # Resolve by basename
        pull_by_file = resolver.resolve("pull.yml")
        self.assertIsNotNone(
            pull_by_file, "Expected to resolve 'pull.yml' by file name"
        )
        self.assertTrue(
            pull_by_file.file_name.endswith("pull.yml"),
            "Resolved file name should be 'pull.yml'",
        )

    def test_resolve_trunk_workflow(self):
        resolver = WorkflowResolver.get("pytorch/pytorch")

        trunk_by_name = resolver.resolve("trunk")
        self.assertIsNotNone(
            trunk_by_name, "Expected to resolve 'trunk' by display name"
        )
        self.assertEqual(trunk_by_name.display_name, "trunk")

        trunk_by_file = resolver.resolve("trunk.yml")
        self.assertIsNotNone(
            trunk_by_file, "Expected to resolve 'trunk.yml' by file name"
        )
        self.assertTrue(
            trunk_by_file.file_name.endswith("trunk.yml"),
            "Resolved file name should be 'trunk.yml'",
        )


class TestParseWorkflowInputs(unittest.TestCase):
    """Unit tests for _parse_workflow_inputs without GitHub API calls."""

    def _create_resolver(self) -> WorkflowResolver:
        """Create a resolver with mocked repository for testing."""
        mock_repo = MagicMock(spec=github.Repository.Repository)
        mock_repo.get_workflows.return_value = []
        return WorkflowResolver(repo_full_name="test/repo", repository=mock_repo)

    def test_parse_workflow_with_both_inputs(self):
        resolver = self._create_resolver()
        yaml_content = """
name: trunk
on:
  workflow_dispatch:
    inputs:
      jobs-to-include:
        description: 'Space-separated job names'
        required: false
        type: string
      tests-to-include:
        description: 'Space-separated test modules'
        required: false
        type: string
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertTrue(result.jobs_to_include)
        self.assertTrue(result.tests_to_include)
        self.assertTrue(result.supports_filtering)

    def test_parse_workflow_with_jobs_only(self):
        resolver = self._create_resolver()
        yaml_content = """
name: trunk
on:
  workflow_dispatch:
    inputs:
      jobs-to-include:
        type: string
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertTrue(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)

    def test_parse_workflow_with_tests_only(self):
        resolver = self._create_resolver()
        yaml_content = """
name: trunk
on:
  workflow_dispatch:
    inputs:
      tests-to-include:
        type: string
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertFalse(result.jobs_to_include)
        self.assertTrue(result.tests_to_include)

    def test_parse_workflow_no_inputs(self):
        resolver = self._create_resolver()
        yaml_content = """
name: trunk
on:
  workflow_dispatch:
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertFalse(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)
        self.assertFalse(result.supports_filtering)

    def test_parse_workflow_no_workflow_dispatch(self):
        resolver = self._create_resolver()
        yaml_content = """
name: ci
on:
  push:
    branches: [main]
  pull_request:
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertFalse(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)

    def test_parse_workflow_simple_on_trigger(self):
        resolver = self._create_resolver()
        yaml_content = """
name: simple
on: push
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertFalse(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)

    def test_parse_workflow_list_on_trigger(self):
        resolver = self._create_resolver()
        result = resolver._parse_workflow_inputs("on: [push, pull_request]")
        self.assertFalse(result.supports_filtering)

    def test_parse_workflow_empty_yaml(self):
        resolver = self._create_resolver()
        result = resolver._parse_workflow_inputs("")
        self.assertFalse(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)

    def test_parse_workflow_invalid_yaml(self):
        resolver = self._create_resolver()
        # Invalid YAML is caught and returns empty support (doesn't raise)
        result = resolver._parse_workflow_inputs("{{invalid yaml::")
        self.assertFalse(result.jobs_to_include)
        self.assertFalse(result.tests_to_include)

    def test_parse_workflow_on_as_true_yaml11(self):
        """YAML 1.1 parses 'on' as boolean True in some cases."""
        resolver = self._create_resolver()
        # This simulates what happens when YAML parser treats 'on' as True
        yaml_content = """
name: trunk
true:
  workflow_dispatch:
    inputs:
      jobs-to-include:
        type: string
"""
        result = resolver._parse_workflow_inputs(yaml_content)
        self.assertTrue(result.jobs_to_include)


def _path(file_name: str) -> str:
    return f".github/workflows/{file_name}"


def _listed(file_name: str, name: str | None = None) -> SimpleNamespace:
    """A workflow as GitHub lists it; without a name, it is listed under its path."""
    path = _path(file_name)
    return SimpleNamespace(state="active", name=name or path, path=path)


TRUNK_YAML = """
name: trunk
on:
  workflow_dispatch:
    inputs:
      jobs-to-include:
        type: string
"""


class TestPathNamedWorkflows(unittest.TestCase):
    """GitHub lists a workflow under its file path after a run fails at startup."""

    def setUp(self):
        self.now = 1000.0
        self.workflows = []
        # File name -> YAML content, or the exception reading the file raises.
        self.files = {}
        self.repo = MagicMock(spec=github.Repository.Repository)
        self.repo.get_workflows.side_effect = lambda: list(self.workflows)
        self.repo.get_contents.side_effect = self._get_contents

        self._patch(
            "pytorch_auto_revert.workflow_resolver.time.monotonic",
            side_effect=lambda: self.now,
        )
        self.sleep = self._patch("pytorch_auto_revert.utils.time.sleep")

    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _get_contents(self, path):
        content = self.files.get(
            os.path.basename(path), github.UnknownObjectException(404)
        )
        if isinstance(content, Exception):
            raise content
        return SimpleNamespace(decoded_content=content.encode())

    def _resolver(self) -> WorkflowResolver:
        return WorkflowResolver(repo_full_name="test/repo", repository=self.repo)

    def _fetched(self) -> list[str]:
        return [
            os.path.basename(call.args[0])
            for call in self.repo.get_contents.call_args_list
        ]

    def _pass_cooldown(self) -> None:
        self.now += REFRESH_COOLDOWN_SECONDS

    def test_resolves_declared_name_with_one_read(self):
        self.workflows = [_listed("a.yml"), _listed("lint.yml"), _listed("trunk.yml")]
        self.files = {
            "a.yml": "name: a",
            "lint.yml": "name: Lint",
            "trunk.yml": TRUNK_YAML,
        }
        resolver = self._resolver()

        ref = resolver.resolve("Lint")
        self.assertEqual((ref.display_name, ref.file_name), ("Lint", "lint.yml"))
        self.assertEqual(resolver.resolve("trunk").file_name, "trunk.yml")
        self.assertEqual(self._fetched(), ["lint.yml", "trunk.yml"])
        self.assertIsNone(resolver.resolve("lint"))

    def test_resolves_name_that_differs_from_file_name(self):
        self.workflows = [_listed("gone.yml"), _listed("torchtitan.yml")]
        self.files = {"torchtitan.yml": "name: torchtitan-test"}

        ref = self._resolver().resolve("torchtitan-test")
        self.assertEqual(ref.file_name, "torchtitan.yml")
        self.assertEqual(self._fetched(), ["gone.yml", "torchtitan.yml"])
        self.sleep.assert_not_called()

    def test_file_name_and_path_lookups_return_declared_name(self):
        self.workflows = [_listed("trunk.yml")]
        self.files = {"trunk.yml": TRUNK_YAML}

        for name in ("trunk.yml", _path("trunk.yml")):
            with self.subTest(name=name):
                resolver = self._resolver()
                for _ in range(2):
                    self.assertEqual(resolver.require(name).display_name, "trunk")
                self.assertTrue(resolver.get_input_support(name).jobs_to_include)
                self.assertNotIn(_path("trunk.yml"), resolver._by_display)

    def test_name_recovery_also_caches_input_support(self):
        self.workflows = [_listed("trunk.yml")]
        self.files = {"trunk.yml": TRUNK_YAML}
        resolver = self._resolver()

        resolver.require("trunk")
        self.assertTrue(resolver.get_input_support("trunk").jobs_to_include)
        self.assertEqual(self._fetched(), ["trunk.yml"])

    def test_missing_file_is_read_again_after_cooldown(self):
        self.workflows = [_listed("trunk.yml")]
        resolver = self._resolver()

        self.assertEqual(resolver.require("trunk.yml").display_name, _path("trunk.yml"))
        self.assertFalse(resolver.get_input_support("trunk.yml").jobs_to_include)

        self.files = {"trunk.yml": TRUNK_YAML}
        self._pass_cooldown()
        self.assertEqual(resolver.require("trunk.yml").display_name, "trunk")
        self.assertTrue(resolver.get_input_support("trunk.yml").jobs_to_include)

    def test_failed_input_support_fetch_is_not_cached(self):
        self.workflows = [_listed("trunk.yml", "trunk")]
        resolver = self._resolver()
        self.assertFalse(resolver.get_input_support("trunk").jobs_to_include)

        self.files = {"trunk.yml": TRUNK_YAML}
        self.assertTrue(resolver.get_input_support("trunk").jobs_to_include)

    def test_contents_outage_stops_the_scan(self):
        self.workflows = [_listed(f"{n}.yml") for n in ("a", "b", "c", "trunk")]
        self.files = {
            os.path.basename(w.path): github.GithubException(503)
            for w in self.workflows
        }
        resolver = self._resolver()

        for name in ("trunk", "trunk", "a", "nonexistent"):
            self.assertIsNone(resolver.resolve(name))
        self.assertEqual(set(self._fetched()), {"trunk.yml"})
        attempts = len(self._fetched())

        self._pass_cooldown()
        self.workflows = [_listed("trunk.yml", "trunk")]
        self.assertEqual(resolver.resolve("trunk").file_name, "trunk.yml")
        self.assertEqual(len(self._fetched()), attempts)

    def test_file_without_a_usable_name_is_read_once(self):
        for content in ("on: push", "name: [", "name: 3", "name: ' '", ""):
            with self.subTest(content=content):
                self.repo.get_contents.reset_mock()
                self.workflows = [_listed("_link_check.yml")]
                self.files = {"_link_check.yml": content}
                resolver = self._resolver()

                for _ in range(2):
                    self.assertIsNone(resolver.resolve("link-check"))
                self.assertEqual(
                    resolver.resolve("_link_check.yml").display_name,
                    _path("_link_check.yml"),
                )
                self.assertEqual(self._fetched(), ["_link_check.yml"])

    def test_recovered_duplicate_name_keeps_the_listed_workflow(self):
        self.workflows = [_listed("trunk.yml", "trunk"), _listed("copy.yml")]
        self.files = {"copy.yml": "name: trunk"}
        resolver = self._resolver()

        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(resolver.resolve("copy.yml").file_name, "copy.yml")
        self.assertIn("Duplicate workflow display name 'trunk'", logs.output[0])
        self.assertEqual(resolver.resolve("trunk").file_name, "trunk.yml")

    def test_recovered_duplicate_name_does_not_take_over_on_refresh(self):
        self.workflows = [_listed("copy.yml"), _listed("trunk.yml", "trunk")]
        self.files = {"copy.yml": "name: trunk"}
        resolver = self._resolver()
        self.assertEqual(resolver.require("copy.yml").display_name, "trunk")

        self._pass_cooldown()
        self.assertIsNone(resolver.resolve("nonexistent"))
        self.assertEqual(self.repo.get_workflows.call_count, 2)
        for name in ("trunk", "trunk.yml"):
            self.assertEqual(resolver.require(name).file_name, "trunk.yml")

    def test_miss_refreshes_the_list_once_per_cooldown(self):
        resolver = self._resolver()
        self.workflows = [_listed("new.yml", "new")]

        self.assertIsNone(resolver.resolve("new"))
        self.assertEqual(self.repo.get_workflows.call_count, 1)

        self._pass_cooldown()
        self.assertEqual(resolver.resolve("new").file_name, "new.yml")
        for _ in range(3):
            self.assertIsNone(resolver.resolve("nonexistent"))
        self.assertEqual(self.repo.get_workflows.call_count, 2)

    def test_refresh_keeps_known_names(self):
        self.workflows = [_listed("trunk.yml", "trunk"), _listed("pull.yml")]
        self.files = {"pull.yml": "name: pull"}
        resolver = self._resolver()
        resolver.require("pull")

        self.workflows = [_listed("trunk.yml"), _listed("pull.yml")]
        self.files = {}
        self._pass_cooldown()
        self.assertIsNone(resolver.resolve("nonexistent"))
        self.assertEqual(self.repo.get_workflows.call_count, 2)
        for name in ("trunk", "pull"):
            self.assertEqual(resolver.require(f"{name}.yml").display_name, name)
            self.assertEqual(resolver.require(name).file_name, f"{name}.yml")

    def test_failed_refresh_keeps_the_cached_list(self):
        self.workflows = [_listed("trunk.yml", "trunk")]
        resolver = self._resolver()

        self.repo.get_workflows.side_effect = github.GithubException(503)
        self._pass_cooldown()
        self.assertIsNone(resolver.resolve("nonexistent"))
        calls = self.repo.get_workflows.call_count
        self.assertIsNone(resolver.resolve("nonexistent"))
        self.assertEqual(self.repo.get_workflows.call_count, calls)
        self.assertEqual(resolver.resolve("trunk").file_name, "trunk.yml")

    def test_list_retry_does_not_report_duplicates(self):
        def interrupted_listing():
            yield _listed("trunk.yml", "trunk")
            raise github.GithubException(502)

        listings = [interrupted_listing(), [_listed("trunk.yml", "trunk")]]
        self.repo.get_workflows.side_effect = listings
        with self.assertNoLogs(level="WARNING"):
            resolver = self._resolver()
        self.assertEqual(resolver.resolve("trunk").file_name, "trunk.yml")


if __name__ == "__main__":
    unittest.main()
