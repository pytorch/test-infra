import copy
from unittest import main, TestCase

from torchci import release_portal_config as cfg

from torchci.release_portal_config import ConfigError, resolve, validate_shared


def _step(sid="1.1", **overrides):
    step = {
        "id": sid,
        "phase": int(sid.split(".")[0]),
        "name": "A step",
        "tier": "M",
        "owner": "release-manager",
        "check": {"type": "manual_link", "what_to_check": "x", "link": "https://x"},
    }
    step.update(overrides)
    return step


DISCOVERY = {
    "milestone": {"repo": "pytorch/pytorch", "title": "{version}"},
    "tracker_issue": {
        "repo": "pytorch/pytorch",
        "query": "label:x",
        "title_regex": r"^\[v\.?{version}\] Release Tracker$",
    },
    "validation_issue": {
        "repo": "pytorch/pytorch",
        "query": "in:title validations",
        "title_regex": {
            "minor": "^Release ({minor}|{version}) validations",
            "patch": "^Release {version} validations",
        },
    },
    "release_notes_issue": {
        "repo": "meta-pytorch/torch-release-notes",
        "query": "label:release-notes-review",
        "title_regex": r"(?<![\d.]){version}(?!\.?\d)",
        "match_body": True,
    },
    "google_colab_issue": {
        "repo": "googlecolab/colabtools",
        "query": 'in:title "Upgrading PyTorch"',
        "title_regex": r"(?<![\d.])v{version}(?!\.?\d)",
    },
}


RESOURCES = {
    "wheels": {
        "test": "https://download.pytorch.org/whl/test/",
        "release": "https://download.pytorch.org/whl/",
    },
    "docs": "https://docs.pytorch.org/docs/{minor}/",
}


def _shared(*steps):
    return {
        "version": 1,
        "discovery": copy.deepcopy(DISCOVERY),
        "resources": copy.deepcopy(RESOURCES),
        "phases": [{"id": 1, "name": "One"}, {"id": 2, "name": "Two"}],
        "steps": list(steps) or [_step("1.1"), _step("2.1")],
    }


def _release(**overrides):
    release = {
        "release": "2.16.0",
        "dates": {"branch_cut": None, "final_rc": None, "ga": None},
        "remove": [],
        "override": {},
        "add": [],
    }
    release.update(overrides)
    return release


class TestCommittedConfig(TestCase):
    def test_every_committed_file_is_valid(self):
        self.assertEqual(cfg.validate_all(), [])

    def test_the_shared_steps_cover_five_phases_and_resolve(self):
        resolved = cfg.load_resolved("2.16.0")
        self.assertEqual([p["id"] for p in resolved["phases"]], [1, 2, 3, 4, 5])
        self.assertEqual(len(resolved["steps"]), 61)
        self.assertEqual(resolved["branch"], "release/2.16")

    def test_docker_images_are_checked_on_ghcr_then_docker_hub(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        for step_id, index, depends_on in (
            ("4.4", "ghcr", ["3.4", "3.5", "3.7"]),
            ("4.19", "dockerhub", ["4.4"]),
        ):
            with self.subTest(step_id=step_id):
                self.assertEqual(steps[step_id]["depends_on"], depends_on)
                self.assertEqual(
                    steps[step_id]["check"],
                    {
                        "type": "index_listing",
                        "index": index,
                        "channel": "release",
                        "package_types": ["docker"],
                    },
                )
        for release in ("2.15.0", "2.15.1"):
            with self.subTest(release=release):
                resolved = {
                    step["id"]: step for step in cfg.load_resolved(release)["steps"]
                }
                self.assertNotIn("4.19", resolved)
                self.assertEqual(resolved["4.4"]["name"], "Docker images published")
                self.assertNotIn("runbook", resolved["4.4"])
                self.assertEqual(resolved["4.4"]["check"]["index"], "dockerhub")

    def test_promotion_is_listed_and_validated_in_separate_steps(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["4.1"]["check"],
            {
                "type": "index_listing",
                "index": "download.pytorch.org",
                "channel": "release",
                "package_types": ["wheel", "libtorch"],
            },
        )
        self.assertEqual(steps["4.17"]["depends_on"], ["4.1"])
        self.assertEqual(steps["4.18"]["depends_on"], ["4.1", "4.2"])
        for step_id, dl_only in (("4.17", True), ("4.18", False)):
            with self.subTest(step_id=step_id):
                self.assertEqual(steps[step_id]["window"], {"opens": "branch_cut"})
                self.assertEqual(
                    steps[step_id]["check"],
                    {
                        "type": "github_workflow_run",
                        "repo": "pytorch/test-infra",
                        "workflow": "validate-binaries.yml",
                        "ref": "{branch}",
                        "channel": "release",
                        "use_only_dl_pytorch_org": dl_only,
                    },
                )
        for release in ("2.15.0", "2.15.1"):
            with self.subTest(release=release):
                resolved = {s["id"] for s in cfg.load_resolved(release)["steps"]}
                self.assertIn("4.1", resolved)
                self.assertNotIn("4.17", resolved)
                self.assertNotIn("4.18", resolved)

    def test_rc_docker_images_use_the_ghcr_test_channel(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["2.17"]["check"],
            {
                "type": "index_listing",
                "index": "ghcr",
                "channel": "test",
                "package_types": ["docker"],
            },
        )

    def test_github_release_notes_are_checked_after_the_tag_exists(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(steps["4.5"]["name"], "Release tag and GitHub release created")
        self.assertEqual(
            steps["4.11"],
            {
                "id": "4.11",
                "phase": 4,
                "name": "GitHub release notes published",
                "tier": "M",
                "owner": "release-manager",
                "due": {"anchor": "ga", "offset_days": 0},
                "depends_on": ["4.5"],
                "check": {
                    "type": "github_release_exists",
                    "repo": "pytorch/pytorch",
                    "tag": "v{version}",
                },
            },
        )

    def test_google_colab_issue_is_checked_after_the_release_tag(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["4.8"]["check"],
            {
                "type": "github_issue_state",
                "repo": "googlecolab/colabtools",
                "issue": "{google_colab_issue}",
                "expect": "exists",
                "after_release_tag": True,
            },
        )

    def test_every_step_id_is_unique_and_in_its_phase(self):
        steps = cfg.load_resolved("2.16.0")["steps"]
        self.assertEqual(len({s["id"] for s in steps}), len(steps))


class TestValidateShared(TestCase):
    def errors(self, shared):
        return validate_shared(shared)

    def test_a_minimal_config_is_valid(self):
        self.assertEqual(self.errors(_shared()), [])

    def test_unknown_tier(self):
        errors = self.errors(_shared(_step("1.1", tier="Z")))
        self.assertTrue(any("tier 'Z'" in e for e in errors), errors)

    def test_step_id_must_match_its_phase(self):
        errors = self.errors(_shared(_step("1.1", phase=2)))
        self.assertTrue(any("does not belong to phase 2" in e for e in errors), errors)

    def test_informational_must_be_a_boolean(self):
        self.assertEqual(self.errors(_shared(_step("1.1", informational=True))), [])
        errors = self.errors(_shared(_step("1.1", informational="yes")))
        self.assertTrue(
            any("informational must be true or false" in e for e in errors), errors
        )

    def test_cancels_release_is_a_boolean_for_patch_releases_only(self):
        ok = _step("1.1", cancels_release=True, types=["patch"])
        self.assertEqual(self.errors(_shared(ok)), [])
        errors = self.errors(_shared(_step("1.1", cancels_release="yes")))
        self.assertTrue(
            any("cancels_release must be true or false" in e for e in errors), errors
        )
        for types in ({}, {"types": ["minor"]}, {"types": ["minor", "patch"]}):
            errors = self.errors(_shared(_step("1.1", cancels_release=True, **types)))
            self.assertTrue(
                any("cancels_release is only for patch releases" in e for e in errors),
                (types, errors),
            )

    def test_ends_phase_is_a_boolean(self):
        self.assertEqual(self.errors(_shared(_step("1.1", ends_phase=True))), [])
        errors = self.errors(_shared(_step("1.1", ends_phase="yes")))
        self.assertTrue(
            any("ends_phase must be true or false" in e for e in errors), errors
        )

    def test_the_branch_cut_announcement_ends_the_preparation_phase(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        self.assertIs(steps["1.14"]["ends_phase"], True)
        self.assertEqual(
            [s["id"] for s in steps.values() if s.get("ends_phase")], ["1.14"]
        )
        self.assertEqual(steps["1.2"]["name"], "Open issues and PRs in the milestone")

    def test_blocks_until_branch_cut_is_a_boolean_for_minor_releases_only(self):
        ok = _step("1.1", blocks_until_branch_cut=True, types=["minor"])
        self.assertEqual(self.errors(_shared(ok)), [])
        errors = self.errors(_shared(_step("1.1", blocks_until_branch_cut="yes")))
        self.assertTrue(
            any("blocks_until_branch_cut must be true or false" in e for e in errors),
            errors,
        )
        for types in ({}, {"types": ["patch"]}, {"types": ["minor", "patch"]}):
            errors = self.errors(
                _shared(_step("1.1", blocks_until_branch_cut=True, **types))
            )
            self.assertTrue(
                any("blocks_until_branch_cut is only for minor" in e for e in errors),
                (types, errors),
            )

    def test_blocks_in_phase_is_a_boolean(self):
        self.assertEqual(self.errors(_shared(_step("1.1", blocks_in_phase=True))), [])
        errors = self.errors(_shared(_step("1.1", blocks_in_phase="yes")))
        self.assertTrue(
            any("blocks_in_phase must be true or false" in e for e in errors), errors
        )

    def test_a_phase_can_start_on_a_milestone_date(self):
        shared = _shared()
        shared["phases"][1]["starts"] = "final_rc"
        self.assertEqual(self.errors(shared), [])
        for bad in ("someday", 3, None):
            shared["phases"][1]["starts"] = bad
            errors = self.errors(shared)
            self.assertTrue(any("a phase must be" in e for e in errors), (bad, errors))
        shared["phases"][1].pop("starts")
        shared["phases"][1]["ends"] = "ga"
        self.assertTrue(any("a phase must be" in e for e in self.errors(shared)))

    def test_the_final_rc_phase_starts_on_its_date_and_blocks_on_open_items(self):
        resolved = cfg.load_resolved("2.16.0")
        phases = {p["id"]: p for p in resolved["phases"]}
        self.assertEqual(phases[3].get("starts"), "final_rc")
        self.assertEqual([p["id"] for p in resolved["phases"] if "starts" in p], [3])
        steps = {s["id"]: s for s in resolved["steps"]}
        self.assertEqual(
            sorted(s["id"] for s in steps.values() if s.get("blocks_in_phase")),
            ["3.1", "3.3", "3.6", "3.7"],
        )

    def test_the_cancelled_post_step_is_for_patch_releases_only(self):
        patch = {s["id"]: s for s in cfg.load_resolved("2.15.1")["steps"]}
        minor = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        self.assertNotIn("1.15", minor)
        step = patch["1.15"]
        self.assertIs(step["cancels_release"], True)
        self.assertIs(step["informational"], True)
        self.assertEqual(step["check"]["type"], "dev_discuss_post")

    def test_the_steps_for_information_are_flagged_and_the_removed_steps_are_gone(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        for step_id in ("1.3", "1.7", "2.10", "2.11", "4.8", "5.3"):
            self.assertIs(steps[step_id]["informational"], True, step_id)
        # the go/no-go step 3.9 is gone; its id now holds the Triton PyPI step
        self.assertEqual(steps["3.9"]["check"]["type"], "pypi_release")
        self.assertEqual(steps["3.9"]["phase"], 3)
        self.assertNotIn("5.2", steps)
        self.assertEqual(steps["4.1"]["depends_on"], ["3.4", "3.5", "3.7"])

    def test_duplicate_id(self):
        errors = self.errors(_shared(_step("1.1"), _step("1.1")))
        self.assertTrue(any("duplicate id" in e for e in errors), errors)

    def test_undefined_phase(self):
        errors = self.errors(_shared(_step("3.1")))
        self.assertTrue(any("phase 3 is not defined" in e for e in errors), errors)

    def test_unknown_field_and_missing_field(self):
        step = _step("1.1", colour="red")
        del step["owner"]
        errors = self.errors(_shared(step))
        self.assertTrue(
            any("unknown field" in e and "colour" in e for e in errors), errors
        )
        self.assertTrue(any("missing ['owner']" in e for e in errors), errors)

    def test_unknown_dependency_and_cycle(self):
        errors = self.errors(_shared(_step("1.1", depends_on=["9.9"])))
        self.assertTrue(any("unknown step 9.9" in e for e in errors), errors)
        errors = self.errors(
            _shared(_step("1.1", depends_on=["1.2"]), _step("1.2", depends_on=["1.1"]))
        )
        self.assertTrue(any("dependency cycle" in e for e in errors), errors)
        errors = self.errors(_shared(_step("1.1", depends_on=["1.1"])))
        self.assertTrue(any("depends on itself" in e for e in errors), errors)

    def test_due_needs_a_known_anchor_and_an_integer_offset(self):
        for due in (
            {"anchor": "someday", "offset_days": 1},
            {"anchor": "ga", "offset_days": "1"},
            {"anchor": "ga"},
        ):
            with self.subTest(due=due):
                errors = self.errors(_shared(_step("1.1", due=due)))
                self.assertTrue(any("due must be" in e for e in errors), errors)
        self.assertEqual(
            self.errors(_shared(_step("1.1", due={"anchor": "ga", "offset_days": -2}))),
            [],
        )

    def test_runbook_has_exactly_one_known_key(self):
        for runbook in ({"script": "a", "skill": "b"}, {"wiki": "a"}, {}):
            with self.subTest(runbook=runbook):
                errors = self.errors(_shared(_step("1.1", runbook=runbook)))
                self.assertTrue(any("runbook" in e for e in errors), errors)
        self.assertEqual(
            self.errors(
                _shared(_step("1.1", runbook={"script": "release/promote.sh"}))
            ),
            [],
        )


class TestApplicability(TestCase):
    def errors(self, **fields):
        return validate_shared(_shared(_step("1.1", **fields)))

    def test_types(self):
        self.assertEqual(self.errors(types=["minor"]), [])
        self.assertEqual(self.errors(types=["minor", "patch"]), [])
        for types in ([], ["major"], ["minor", "minor"], "minor"):
            with self.subTest(types=types):
                self.assertTrue(
                    any("types must be" in e for e in self.errors(types=types))
                )

    def test_window(self):
        for window in (
            {"opens": "branch_cut", "closes": "ga"},
            {"opens": "branch_cut"},
            {"closes": "ga"},
        ):
            with self.subTest(window=window):
                self.assertEqual(self.errors(window=window), [])
        for window in (
            {},
            {"opens": "ga"},
            {"closes": "branch_cut"},
            {"after": "ga"},
            "ga",
        ):
            with self.subTest(window=window):
                self.assertTrue(
                    any("window must have" in e for e in self.errors(window=window))
                )

    def test_a_patch_release_leaves_out_minor_only_steps_and_their_dependencies(self):
        shared = _shared(
            _step("1.1", types=["minor"]),
            _step("1.2"),
            _step("2.1", depends_on=["1.1", "1.2"]),
        )
        patch = resolve(shared, _release(release="2.15.1"), "2.15.1.yml")
        self.assertEqual([s["id"] for s in patch["steps"]], ["1.2", "2.1"])
        self.assertEqual(patch["steps"][1]["depends_on"], ["1.2"])
        minor = resolve(shared, _release(), "2.16.0.yml")
        self.assertEqual([s["id"] for s in minor["steps"]], ["1.1", "1.2", "2.1"])
        self.assertEqual(minor["steps"][2]["depends_on"], ["1.1", "1.2"])

    def test_the_committed_patch_release_has_no_branch_cut(self):
        ids = {s["id"] for s in cfg.load_resolved("2.15.1")["steps"]}
        self.assertNotIn("1.8", ids)
        self.assertIn("1.2", ids)  # the milestone is checked for a patch release too
        self.assertIn("2.14", ids)  # and so are the reverts missing from the branch

    def test_the_milestone_is_checked_all_the_time_and_reverts_only_in_a_window(self):
        for version in ("2.15.1", "2.16.0"):
            steps = {s["id"]: s for s in cfg.load_resolved(version)["steps"]}
            self.assertEqual(
                steps["2.14"]["window"], {"opens": "branch_cut", "closes": "ga"}
            )
            for sid in ("1.2", "2.9", "3.1"):
                self.assertEqual(
                    steps[sid]["check"]["type"], "milestone_outstanding_items"
                )
                self.assertNotIn("window", steps[sid])
            for sid in ("2.16", "3.3"):
                self.assertEqual(
                    steps[sid]["check"]["type"], "release_tracker_cherry_picks"
                )
                self.assertNotIn("window", steps[sid])


class TestChecks(TestCase):
    def errors(self, check):
        return validate_shared(_shared(_step("1.1", check=check)))

    def test_unknown_type(self):
        self.assertTrue(
            any("unknown check type" in e for e in self.errors({"type": "magic"}))
        )

    def test_use_only_dl_pytorch_org_is_a_release_channel_boolean(self):
        check = {
            "type": "github_workflow_run",
            "repo": "pytorch/test-infra",
            "workflow": "validate-binaries.yml",
            "ref": "{branch}",
        }
        for extra in (
            {"channel": "release", "use_only_dl_pytorch_org": "true"},
            {"channel": "test", "use_only_dl_pytorch_org": True},
            {"use_only_dl_pytorch_org": False},
        ):
            with self.subTest(extra=extra):
                errors = self.errors({**check, **extra})
                self.assertTrue(
                    any("use_only_dl_pytorch_org" in e for e in errors), errors
                )
        errors = self.errors(
            {**check, "channel": "release", "use_only_dl_pytorch_org": True}
        )
        self.assertFalse(any("use_only_dl_pytorch_org" in e for e in errors), errors)

    def test_missing_and_extra_parameters(self):
        errors = self.errors({"type": "url_exists", "link": "x"})
        self.assertTrue(any("missing ['url']" in e for e in errors), errors)
        self.assertTrue(any("does not take ['link']" in e for e in errors), errors)

    def test_unknown_template_variable(self):
        errors = self.errors({"type": "url_exists", "url": "https://x/{nope}"})
        self.assertTrue(any("unknown template variable" in e for e in errors), errors)
        self.assertEqual(
            self.errors({"type": "url_exists", "url": "https://x/{minor}/{rc}"}), []
        )
        self.assertEqual(
            self.errors({"type": "url_exists", "url": "https://x/{triton_version}"}), []
        )

    def test_github_release_assets_are_file_names(self):
        check = {
            "type": "github_release_exists",
            "repo": "pytorch/pytorch",
            "tag": "v{version}",
            "assets": ["torch-{version}.tar.gz"],
        }
        self.assertEqual(self.errors(check), [])
        for assets in ([], "torch.tar.gz", [""], [1]):
            with self.subTest(assets=assets):
                errors = self.errors({**check, "assets": assets})
                self.assertTrue(any("`assets`" in e for e in errors), errors)
        errors = self.errors({**check, "assets": ["torch-{nope}.tar.gz"]})
        self.assertTrue(any("unknown template variable" in e for e in errors), errors)

    def test_tag_workflow_run_parameters(self):
        check = {
            "type": "tag_workflow_run",
            "repo": "pytorch/pytorch",
            "workflow": "create_release.yml",
            "tag": "v{version}",
            "events": ["push", "release"],
        }
        self.assertEqual(self.errors(check), [])
        no_events = {k: v for k, v in check.items() if k != "events"}
        self.assertEqual(self.errors(no_events), [])
        for change, key in (
            ({"repo": "pytorch"}, "`repo`"),
            ({"workflow": "Create Release"}, "`workflow`"),
            ({"tag": ""}, "`tag`"),
            ({"events": []}, "`events`"),
            ({"events": "push"}, "`events`"),
        ):
            with self.subTest(change=change):
                errors = self.errors({**check, **change})
                self.assertTrue(any(key in e for e in errors), errors)

    def test_release_matrix_step_checks_the_stable_version_on_test_infra_main(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["4.3"]["check"],
            {
                "type": "url_exists",
                "url": "https://raw.githubusercontent.com/pytorch/test-infra/main/tools/scripts/generate_binary_build_matrix.py",
                "contains": 'CURRENT_STABLE_VERSION = "{version}"',
            },
        )

    def test_release_day_checks_the_create_release_run_and_the_sdists(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.15.1")["steps"]}
        self.assertEqual(
            steps["4.13"]["check"],
            {
                "type": "tag_workflow_run",
                "repo": "pytorch/pytorch",
                "workflow": "create_release.yml",
                "tag": "v{version}",
                "events": ["push", "release"],
            },
        )
        self.assertEqual(
            steps["4.14"]["check"]["assets"],
            ["pytorch-v{version}.tar.gz", "torch-{version}.tar.gz"],
        )

    def test_url_exists_contains(self):
        self.assertEqual(
            self.errors(
                {"type": "url_exists", "url": "https://x", "contains": "{version}"}
            ),
            [],
        )
        errors = self.errors({"type": "url_exists", "url": "https://x", "contains": ""})
        self.assertTrue(any("non-empty string" in error for error in errors), errors)

    def test_after_release_tag_must_be_a_boolean(self):
        check = {
            "type": "github_issue_state",
            "repo": "a/b",
            "issue": "1",
            "expect": "exists",
            "after_release_tag": True,
        }
        self.assertEqual(self.errors(check), [])
        errors = self.errors({**check, "after_release_tag": "yes"})
        self.assertTrue(
            any(
                "after_release_tag` must be true or false" in error for error in errors
            ),
            errors,
        )

    def test_require_sha256_is_only_for_release_wheels(self):
        check = {
            "type": "index_listing",
            "index": "download.pytorch.org",
            "channel": "release",
            "package_types": ["wheel"],
            "require_sha256": True,
        }
        self.assertEqual(self.errors(check), [])
        self.assertEqual(
            self.errors({**check, "package_types": ["wheel", "libtorch"]}), []
        )
        for change in (
            {"require_sha256": False},
            {"index": "pypi"},
            {"channel": "test"},
            {"package_types": ["libtorch"]},
        ):
            with self.subTest(change=change):
                errors = self.errors({**check, **change})
                self.assertTrue(any("require_sha256" in e for e in errors), errors)

    def test_enumerated_parameters(self):
        bad = [
            {
                "type": "github_issue_state",
                "repo": "a/b",
                "issue": "1",
                "expect": "maybe",
            },
            {
                "type": "github_ref_exists",
                "repos": ["a/b"],
                "ref": "x",
                "kind": "commit",
            },
            {"type": "github_ref_exists", "repos": ["ab"], "ref": "x", "kind": "tag"},
            {"type": "github_ref_exists", "repos": [], "ref": "x", "kind": "tag"},
            {
                "type": "index_listing",
                "index": "s3",
                "channel": "test",
                "package_types": ["wheel"],
            },
            {
                "type": "index_listing",
                "index": "pypi",
                "channel": "nightly",
                "package_types": ["wheel"],
            },
            {
                "type": "index_listing",
                "index": "pypi",
                "channel": "test",
                "package_types": ["conda"],
            },
            {
                "type": "milestone_outstanding_items",
                "repo": "a/b",
                "milestone": "m",
                "max_outstanding": -1,
            },
            {
                "type": "milestone_outstanding_items",
                "repo": "a/b",
                "milestone": "m",
                "max_outstanding": True,
            },
        ]
        for check in bad:
            with self.subTest(check=check):
                self.assertNotEqual(self.errors(check), [])

    def test_check_types_without_parameters(self):
        self.assertEqual(self.errors({"type": "crcr_summary"}), [])

    def test_the_nightly_binaries_check(self):
        good = {
            "type": "nightly_binaries",
            "repo": "pytorch/pytorch",
            "branch": "nightly",
        }
        self.assertEqual(self.errors(good), [])
        for bad in (
            {"type": "nightly_binaries", "repo": "pytorch/pytorch"},
            {"type": "nightly_binaries", "repo": "pytorch", "branch": "nightly"},
            {"type": "nightly_binaries", "repo": "pytorch/pytorch", "branch": ""},
            {**good, "workflow": "x"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_rc_binaries_check(self):
        good = {"type": "rc_binaries", "repo": "pytorch/pytorch"}
        self.assertEqual(self.errors(good), [])
        for bad in (
            {"type": "rc_binaries"},
            {"type": "rc_binaries", "repo": "pytorch"},
            {**good, "branch": "x"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_rc_validation_check(self):
        good = {"type": "rc_validation", "repo": "pytorch/pytorch"}
        manual = {
            **good,
            "manual_repo": "pytorch/test-infra",
            "manual_workflow": "validate-binaries.yml",
            "manual_ref": "{branch}",
        }
        self.assertEqual(self.errors(good), [])
        self.assertEqual(self.errors(manual), [])
        for bad in (
            {"type": "rc_validation"},
            {**good, "repo": "pytorch"},
            {**manual, "manual_repo": "test-infra"},
            {**good, "manual_workflow": "validate-binaries.yml"},
            {**good, "channel": "test"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_viable_strict_lag_check(self):
        good = {
            "type": "viable_strict_lag",
            "repo": "pytorch/pytorch",
            "branch": "viable/strict",
            "base": "main",
            "max_hours": 12,
        }
        self.assertEqual(self.errors(good), [])
        self.assertEqual(self.errors({**good, "max_hours": 0.5}), [])
        for bad in (
            {k: v for k, v in good.items() if k != "max_hours"},
            {k: v for k, v in good.items() if k != "base"},
            {**good, "repo": "pytorch"},
            {**good, "branch": ""},
            {**good, "max_hours": 0},
            {**good, "max_hours": -3},
            {**good, "max_hours": "12"},
            {**good, "max_hours": True},
            {**good, "workflow": "x"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_release_only_changes_check(self):
        good = {
            "type": "release_only_changes",
            "repo": "pytorch/pytorch",
            "title_regex": "(?i)release[- ]only changes",
        }
        self.assertEqual(self.errors(good), [])
        for bad in (
            {k: v for k, v in good.items() if k != "title_regex"},
            {**good, "repo": "pytorch"},
            {**good, "title_regex": ""},
            {**good, "title_regex": "("},
            {**good, "branch": "release/2.15"},
            {**good, "workflow": "x"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_release_test_pr_check(self):
        good = {
            "type": "release_test_pr",
            "repo": "pytorch/tutorials",
            "label": "release-test",
            "title_regex": r"(?<![\d.]){minor}(?:\.0)?(?!\.?\d)",
        }
        self.assertEqual(self.errors(good), [])
        # without a label the PR is found by a title search; done_when picks merged or green
        for fine in (
            {k: v for k, v in good.items() if k != "label"},
            {**good, "done_when": "green"},
            {**good, "done_when": "merged"},
        ):
            with self.subTest(check=fine):
                self.assertEqual(self.errors(fine), [])
        for bad in (
            {k: v for k, v in good.items() if k != "title_regex"},
            {**good, "repo": "tutorials"},
            {**good, "label": ""},
            {**good, "title_regex": "({minor}"},
            {**good, "branch": "main"},
            {**good, "done_when": "approved"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_release_pipeline_check(self):
        good = {
            "type": "release_pipeline",
            "workflow": "release-stage-pypi.yml",
            "outcome": "staged",
        }
        self.assertEqual(self.errors(good), [])
        for bad in (
            {k: v for k, v in good.items() if k != "outcome"},
            {**good, "outcome": ""},
            {**good, "workflow": "no-such-workflow.yml"},
            {**good, "ref": "main"},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_dev_discuss_post_check(self):
        for good in (
            {"type": "dev_discuss_post", "title_starts_with": "PyTorch {minor} RC1"},
            {
                "type": "dev_discuss_post",
                "title_starts_with": [
                    "PyTorch {minor} RC1",
                    "PyTorch Release {minor} RC1",
                ],
            },
            {
                "type": "dev_discuss_post",
                "carries_dates": True,
                "title_starts_with": {
                    "minor": ["Release {minor} | Key Dates"],
                    "patch": "PyTorch Release {version}",
                },
            },
        ):
            with self.subTest(check=good):
                self.assertEqual(self.errors(good), [])
        for bad in (
            {"type": "dev_discuss_post"},
            {"type": "dev_discuss_post", "title_regex": "^PyTorch {minor} RC1"},
            {"type": "dev_discuss_post", "title_starts_with": ""},
            {"type": "dev_discuss_post", "title_starts_with": []},
            {"type": "dev_discuss_post", "title_starts_with": ["ok", " "]},
            {"type": "dev_discuss_post", "title_starts_with": ["ok", 3]},
            {"type": "dev_discuss_post", "title_starts_with": "PyTorch {branch}"},
            {"type": "dev_discuss_post", "title_starts_with": {"minor": "x"}},
            {
                "type": "dev_discuss_post",
                "title_starts_with": "x",
                "carries_dates": "yes",
            },
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_milestone_prs_on_branch_check(self):
        good = {
            "type": "milestone_prs_on_branch",
            "repo": "pytorch/pytorch",
            "milestone": "{milestone}",
        }
        self.assertEqual(self.errors(good), [])
        for bad in (
            {"type": "milestone_prs_on_branch", "repo": "a/b"},
            {**good, "x": 1},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])

    def test_the_milestone_and_revert_checks(self):
        self.assertEqual(
            self.errors(
                {
                    "type": "milestone_outstanding_items",
                    "repo": "a/b",
                    "milestone": "{milestone}",
                    "max_outstanding": 0,
                }
            ),
            [],
        )
        for bad in (
            {
                "type": "release_tracker_cherry_picks",
                "repo": "a/b",
                "issue": "",
                "branch": "{branch}",
                "max_outstanding": 0,
            },
            {
                "type": "release_tracker_cherry_picks",
                "repo": "a/b",
                "issue": "{tracker_issue}",
                "branch": "",
                "max_outstanding": 0,
            },
            {
                "type": "release_tracker_cherry_picks",
                "repo": "not-a-repo",
                "issue": "{tracker_issue}",
                "branch": "{branch}",
                "max_outstanding": -1,
            },
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])
        self.assertEqual(
            self.errors(
                {
                    "type": "release_tracker_cherry_picks",
                    "repo": "a/b",
                    "issue": "{tracker_issue}",
                    "branch": "{branch}",
                    "max_outstanding": 0,
                }
            ),
            [],
        )
        self.assertEqual(
            self.errors(
                {
                    "type": "reverts_missing_from_branch",
                    "repo": "a/b",
                    "branch": "{branch}",
                }
            ),
            [],
        )
        checklist = {
            "type": "issue_checklist",
            "repo": "a/b",
            "issue": "{validation_issue}",
            "max_unchecked": 0,
        }
        self.assertEqual(self.errors(checklist), [])
        for bad in (
            {**checklist, "issue": ""},
            {**checklist, "repo": "not-a-repo"},
            {**checklist, "max_unchecked": -1},
            {**checklist, "max_unchecked": True},
        ):
            with self.subTest(check=bad):
                self.assertNotEqual(self.errors(bad), [])
        # the old name is gone
        self.assertTrue(
            any(
                "unknown check type" in e
                for e in self.errors(
                    {
                        "type": "github_milestone_open_items",
                        "repo": "a/b",
                        "milestone": "m",
                        "max_open": 0,
                    }
                )
            )
        )


class TestResolve(TestCase):
    def test_no_changes_returns_the_shared_steps(self):
        resolved = resolve(_shared(), _release())
        self.assertEqual([s["id"] for s in resolved["steps"]], ["1.1", "2.1"])
        self.assertEqual(resolved["release"], "2.16.0")
        self.assertEqual(
            resolved["dates"], {"branch_cut": None, "final_rc": None, "ga": None}
        )

    def test_resolve_does_not_change_its_inputs(self):
        shared = _shared()
        before = copy.deepcopy(shared)
        resolve(
            shared,
            _release(
                remove=["1.1"], override={"2.1": {"owner": "x"}}, add=[_step("2.2")]
            ),
        )
        self.assertEqual(shared, before)

    def test_remove_override_and_add(self):
        resolved = resolve(
            _shared(),
            _release(
                remove=["1.1"],
                override={"2.1": {"owner": "docs-team", "rc_scoped": True}},
                add=[_step("2.2", name="Extra")],
            ),
        )
        steps = {s["id"]: s for s in resolved["steps"]}
        self.assertEqual(sorted(steps), ["2.1", "2.2"])
        self.assertEqual(steps["2.1"]["owner"], "docs-team")
        self.assertIs(steps["2.1"]["rc_scoped"], True)
        self.assertEqual(steps["2.2"]["name"], "Extra")

    def test_an_override_set_to_null_drops_the_field(self):
        shared = _shared(
            _step("1.1", due={"anchor": "ga", "offset_days": 1}), _step("2.1")
        )
        resolved = resolve(shared, _release(override={"1.1": {"due": None}}))
        self.assertNotIn("due", resolved["steps"][0])

    def test_type_and_branch_follow_from_the_version(self):
        for version, release_type, branch in (
            ("2.16.0", "minor", "release/2.16"),
            ("2.15.1", "patch", "release/2.15"),
        ):
            with self.subTest(version):
                resolved = resolve(
                    _shared(), _release(release=version), f"{version}.yml"
                )
                self.assertEqual(resolved["type"], release_type)
                self.assertEqual(resolved["branch"], branch)

    def test_links_are_empty_unless_set_and_the_rules_are_carried(self):
        resolved = resolve(_shared(), _release())
        self.assertEqual(
            resolved["links"],
            dict.fromkeys(cfg.DISCOVERY_KINDS),
        )
        self.assertEqual(resolved["discovery"], DISCOVERY)
        resolved = resolve(_shared(), _release(links={"tracker_issue": 123}))
        self.assertEqual(resolved["links"]["tracker_issue"], 123)

    def test_versions_are_null_unless_the_release_sets_them(self):
        none = {"triton": None, "torchvision": None, "torchaudio": None}
        self.assertEqual(resolve(_shared(), _release())["versions"], none)
        resolved = resolve(
            _shared(),
            _release(
                versions={
                    "triton": "3.9.0",
                    "torchvision": "0.30.0",
                    "torchaudio": None,
                }
            ),
        )
        self.assertEqual(
            resolved["versions"],
            {"triton": "3.9.0", "torchvision": "0.30.0", "torchaudio": None},
        )

    def test_a_library_may_be_left_out_but_triton_may_not(self):
        resolved = resolve(_shared(), _release(versions={"triton": "3.9.0"}))
        self.assertEqual(
            resolved["versions"],
            {"triton": "3.9.0", "torchvision": None, "torchaudio": None},
        )
        self.assert_rejected(
            _release(versions={"torchvision": "0.30.0"}), "versions.triton is required"
        )
        self.assert_rejected(
            _release(versions={"triton": None}), "versions.triton is required"
        )

    def test_version_values_and_names_are_checked(self):
        self.assert_rejected(
            _release(versions={"triton": "3.9"}), "versions.triton must be a string"
        )
        self.assert_rejected(
            _release(versions={"triton": "3.9.0", "torchvision": 0.3}),
            "versions.torchvision must be a string like",
        )
        self.assert_rejected(
            _release(versions={"triton": "3.9.0", "torchtext": "0.18.0"}),
            "versions may only have",
        )
        self.assert_rejected(_release(versions=["3.9.0"]), "versions may only have")

    def test_the_committed_versions(self):
        from torchci.release_portal_config import load_resolved

        self.assertEqual(
            load_resolved("2.15.0")["versions"],
            {"triton": "3.9.0", "torchvision": "0.29.2", "torchaudio": "2.11.1"},
        )

    def test_dates_are_strings(self):
        import datetime

        resolved = resolve(
            _shared(),
            _release(dates={"ga": datetime.date(2027, 1, 20), "branch_cut": None}),
        )
        self.assertEqual(resolved["dates"]["ga"], "2027-01-20")

    def assert_rejected(self, release, text, shared=None):
        with self.assertRaises(ConfigError) as raised:
            resolve(shared or _shared(), release, "2.16.0.yml")
        self.assertTrue(
            any(text in e for e in raised.exception.errors), raised.exception.errors
        )

    def test_unknown_step_in_remove_and_override(self):
        self.assert_rejected(_release(remove=["9.9"]), "remove names unknown step 9.9")
        self.assert_rejected(
            _release(override={"9.9": {}}), "override names unknown step 9.9"
        )

    def test_override_cannot_change_id_or_phase(self):
        self.assert_rejected(
            _release(override={"1.1": {"phase": 2}}), "cannot change id or phase"
        )

    def test_an_added_step_must_be_complete_and_unique(self):
        incomplete = _step("2.2")
        del incomplete["tier"]
        self.assert_rejected(_release(add=[incomplete]), "missing ['tier']")
        self.assert_rejected(_release(add=[_step("2.1")]), "duplicate id")

    def test_an_override_that_breaks_a_step_is_rejected(self):
        self.assert_rejected(_release(override={"1.1": {"tier": "Z"}}), "tier 'Z'")

    def test_removing_a_step_another_step_needs_is_rejected(self):
        shared = _shared(_step("1.1"), _step("2.1", depends_on=["1.1"]))
        self.assert_rejected(
            _release(remove=["1.1"]), "depends on unknown step 1.1", shared
        )

    def test_release_file_checks(self):
        self.assert_rejected(_release(release="2.16"), "release must be")
        self.assert_rejected(_release(release="2.17.0"), "does not match the file name")
        self.assert_rejected(_release(type="patch"), "does not follow from the version")
        self.assert_rejected(_release(branch="release/2.15"), "should be release/2.16")
        self.assert_rejected(_release(links={"milestone": ["x"]}), "a link must be")
        self.assert_rejected(_release(dates={"ga": "next week"}), "YYYY-MM-DD")
        self.assert_rejected(_release(dates={"launch": None}), "dates may only have")
        self.assert_rejected(_release(links={"blog": "x"}), "links may only have")
        self.assert_rejected(_release(extra=1), "unknown field")


class TestResources(TestCase):
    def errors(self, mutate):
        shared = _shared()
        mutate(shared["resources"])
        return validate_shared(shared)

    def test_valid(self):
        self.assertEqual(self.errors(lambda r: None), [])

    def test_a_link_is_a_url_or_a_test_release_pair(self):
        self.assertEqual(
            self.errors(lambda r: r.update(notes="https://x/{version}/{branch}")), []
        )
        for bad in (
            "http://x",
            "",
            3,
            {"test": "https://x"},
            {"a": "https://x", "b": "https://y"},
        ):
            with self.subTest(bad=bad):
                self.assertTrue(self.errors(lambda r: r.update(notes=bad)))

    def test_unknown_variable_and_bad_name(self):
        errors = self.errors(lambda r: r.update(notes="https://x/{rc}"))
        self.assertTrue(any("unknown variable" in e for e in errors), errors)
        self.assertTrue(self.errors(lambda r: r.update({"Bad-Name": "https://x"})))

    def test_resources_are_required_and_carried_to_the_resolved_config(self):
        shared = _shared()
        del shared["resources"]
        self.assertTrue(any("resources must be" in e for e in validate_shared(shared)))
        self.assertEqual(resolve(_shared(), _release())["resources"], RESOURCES)

    def test_the_committed_resources(self):
        resources = cfg.load_resolved("2.16.0")["resources"]
        self.assertEqual(
            set(resources),
            {"wheels", "libtorch", "docs", "release_notes", "build_matrix"},
        )


class TestDiscoveryRules(TestCase):
    def errors(self, mutate):
        shared = _shared()
        mutate(shared["discovery"])
        return validate_shared(shared)

    def test_a_valid_rule_set(self):
        self.assertEqual(self.errors(lambda d: None), [])

    def test_each_kind_is_required_and_nothing_else_is_allowed(self):
        self.assertTrue(self.errors(lambda d: d.pop("milestone")))
        self.assertTrue(self.errors(lambda d: d.update(blog={})))

    def test_a_rule_needs_exactly_its_fields(self):
        self.assertTrue(self.errors(lambda d: d["milestone"].update(query="x")))
        self.assertTrue(self.errors(lambda d: d["tracker_issue"].pop("query")))
        self.assertTrue(
            self.errors(lambda d: d["tracker_issue"].update(repo="pytorch"))
        )

    def test_unknown_variable_and_bad_regex(self):
        errors = self.errors(lambda d: d["milestone"].update(title="{release}"))
        self.assertTrue(any("unknown variable" in e for e in errors), errors)
        errors = self.errors(lambda d: d["tracker_issue"].update(title_regex="^(open"))
        self.assertTrue(any("not a valid regex" in e for e in errors), errors)

    def test_a_regex_map_has_one_pattern_per_release_type(self):
        errors = self.errors(
            lambda d: d["validation_issue"].update(title_regex={"minor": "x"})
        )
        self.assertTrue(any("needs exactly" in e for e in errors), errors)


# Titles as they are in pytorch/pytorch.
MILESTONES = [
    {"number": 71, "title": "2.16.0", "html_url": "u/71"},
    {"number": 72, "title": "2.15.1", "html_url": "u/72"},
]
ISSUES = [
    {"number": 199813, "title": "[v.2.15.0] Release Tracker", "html_url": "u/199813"},
    {"number": 198239, "title": "[v2.14.1] Release Tracker", "html_url": "u/198239"},
    {
        "number": 201644,
        "title": "Release 2.15 validations checklist and cherry-picks",
        "html_url": "u/201644",
    },
    {
        "number": 167476,
        "title": "Release 2.9.1 validations checklist and cherry-picks",
        "html_url": "u/167476",
    },
    {
        "number": 164758,
        "title": "Release 2.9.0 validations and cherry picks",
        "html_url": "u/164758",
    },
    {
        "number": 5,
        "title": "[v.2.15.0] Release Tracker",
        "html_url": "u/5",
        "pull_request": {},
    },
]


class TestDiscovery(TestCase):
    def discover(self, version, **links):
        resolved = resolve(
            _shared(), _release(release=version, links=links), f"{version}.yml"
        )
        seen = []
        found = cfg.discover_links(
            resolved,
            milestones=lambda repo: MILESTONES,
            search=lambda repo, query: (seen.append(query), ISSUES)[1],
        )
        return found, seen

    def test_issue_discovery_does_not_look_up_the_milestone(self):
        resolved = resolve(_shared(), _release(release="2.15.0"), "2.15.0.yml")
        seen = []
        found = cfg.discover_issue_links(
            resolved,
            search=lambda repo, query: (seen.append(query), ISSUES)[1],
        )
        self.assertEqual(found["tracker_issue"]["number"], 199813)
        self.assertEqual(found["validation_issue"]["number"], 201644)
        self.assertEqual(len(seen), 4)

    def test_issue_discovery_can_be_limited_to_the_needed_issue(self):
        resolved = resolve(_shared(), _release(release="2.15.0"), "2.15.0.yml")
        seen = []
        found = cfg.discover_issue_links(
            resolved,
            search=lambda repo, query: (seen.append(query), ISSUES)[1],
            kinds=("tracker_issue",),
        )
        self.assertEqual(found["tracker_issue"]["number"], 199813)
        self.assertEqual(seen, ["label:x"])

    def test_issue_discovery_preserves_a_numeric_or_url_override(self):
        for link in (199813, "https://github.com/pytorch/pytorch/issues/199813"):
            with self.subTest(link=link):
                resolved = resolve(
                    _shared(),
                    _release(release="2.15.0", links={"tracker_issue": link}),
                    "2.15.0.yml",
                )
                found = cfg.discover_issue_links(
                    resolved, search=lambda repo, query: []
                )
                self.assertEqual(found["tracker_issue"], link)

    def test_the_milestone_is_the_one_titled_with_the_version(self):
        found, _ = self.discover("2.16.0")
        self.assertEqual(
            found["milestone"], {"number": 71, "title": "2.16.0", "url": "u/71"}
        )
        found, _ = self.discover("2.15.1")
        self.assertEqual(found["milestone"]["number"], 72)
        found, _ = self.discover("2.99.0")
        self.assertIsNone(found["milestone"])

    def test_the_tracker_title_is_found_with_or_without_the_dot_after_v(self):
        rule = DISCOVERY["tracker_issue"]
        self.assertEqual(
            cfg.match_issue(ISSUES, rule, "2.15.0", "minor")["number"], 199813
        )
        self.assertEqual(
            cfg.match_issue(ISSUES, rule, "2.14.1", "patch")["number"], 198239
        )
        self.assertIsNone(cfg.match_issue(ISSUES, rule, "2.16.0", "minor"))

    def test_a_pull_request_is_never_a_match(self):
        rule = DISCOVERY["tracker_issue"]
        only_pr = [i for i in ISSUES if "pull_request" in i]
        self.assertIsNone(cfg.match_issue(only_pr, rule, "2.15.0", "minor"))

    def test_the_version_is_matched_literally_not_as_a_regex(self):
        rule = DISCOVERY["tracker_issue"]
        issues = [
            {"number": 1, "title": "[v.2x15y0] Release Tracker", "html_url": "u/1"}
        ]
        self.assertIsNone(cfg.match_issue(issues, rule, "2.15.0", "minor"))

    def test_the_validation_issue_of_a_minor_is_titled_with_the_minor_or_the_version(
        self,
    ):
        rule = DISCOVERY["validation_issue"]
        self.assertEqual(
            cfg.match_issue(ISSUES, rule, "2.15.0", "minor")["number"], 201644
        )
        self.assertEqual(
            cfg.match_issue(ISSUES, rule, "2.9.0", "minor")["number"], 164758
        )

    def test_a_patch_release_does_not_pick_up_its_minors_validation_issue(self):
        rule = DISCOVERY["validation_issue"]
        self.assertIsNone(cfg.match_issue(ISSUES, rule, "2.15.1", "patch"))
        self.assertEqual(
            cfg.match_issue(ISSUES, rule, "2.9.1", "patch")["number"], 167476
        )

    def test_the_newest_of_several_matches_wins(self):
        rule = DISCOVERY["tracker_issue"]
        issues = [
            {"number": 10, "title": "[v2.16.0] Release Tracker", "html_url": "u/10"},
            {"number": 30, "title": "[v.2.16.0] Release Tracker", "html_url": "u/30"},
            {"number": 20, "title": "[v2.16.0] Release Tracker", "html_url": "u/20"},
        ]
        self.assertEqual(cfg.match_issue(issues, rule, "2.16.0", "minor")["number"], 30)

    def test_a_link_set_in_the_release_file_is_not_searched_for(self):
        found, seen = self.discover(
            "2.15.0",
            milestone="m",
            tracker_issue=1,
            validation_issue=2,
            release_notes_issue=3,
            google_colab_issue=4,
        )
        self.assertEqual(
            [found[k] for k in cfg.DISCOVERY_KINDS],
            ["m", 1, 2, 3, 4],
        )
        self.assertEqual(seen, [])

    def test_the_searches_use_the_rules_queries(self):
        _, seen = self.discover("2.15.0")
        self.assertEqual(
            seen,
            [
                "label:x",
                "in:title validations",
                "label:release-notes-review",
                'in:title "Upgrading PyTorch"',
            ],
        )

    def test_the_release_notes_issue_is_found_by_title_before_body(self):
        rule = DISCOVERY["release_notes_issue"]

        def issue(number, title, body=""):
            return {"number": number, "title": title, "body": body, "html_url": "u"}

        issues = [
            issue(481, "[2.16.0] Release notes review", "The notes for PyTorch 2.16.0"),
            issue(490, "[2.16.1] Release notes review", "Fixes since 2.16.0"),
            issue(470, "Release notes review", "The notes for PyTorch 2.15.0"),
        ]
        # 490 is newer and its body names 2.16.0, but 481 has it in the title
        self.assertEqual(
            cfg.match_issue(issues, rule, "2.16.0", "minor")["number"], 481
        )
        self.assertEqual(
            cfg.match_issue(issues, rule, "2.16.1", "patch")["number"], 490
        )
        # no title names 2.15.0: the body does
        self.assertEqual(
            cfg.match_issue(issues, rule, "2.15.0", "minor")["number"], 470
        )
        # a longer version is not a match
        for title in ("[12.16.0] notes", "[2.16.0.1] notes", "[2.16.01] notes"):
            self.assertIsNone(
                cfg.match_issue([issue(1, title)], rule, "2.16.0", "minor"), title
            )
        self.assertEqual(
            cfg.match_issue([issue(1, "Notes for 2.16.0.")], rule, "2.16.0", "minor")[
                "number"
            ],
            1,
        )

    def test_without_match_body_the_body_is_not_searched(self):
        rule = DISCOVERY["tracker_issue"]
        issues = [
            {
                "number": 1,
                "title": "Tracker",
                "body": "[v2.16.0] Release Tracker",
                "html_url": "u",
            }
        ]
        self.assertIsNone(cfg.match_issue(issues, rule, "2.16.0", "minor"))

    def test_google_colab_issue_can_name_multiple_releases(self):
        rule = DISCOVERY["google_colab_issue"]
        issues = [
            {
                "number": 6191,
                "title": "Upgrading PyTorch v2.15.0 and v2.16.0",
                "html_url": "u/6191",
            },
            {
                "number": 6192,
                "title": "Upgrading PyTorch v2.16.0.1",
                "html_url": "u/6192",
            },
        ]
        self.assertEqual(
            cfg.match_issue(issues, rule, "2.16.0", "minor")["number"], 6191
        )

    def test_match_body_must_be_a_boolean_and_only_on_issue_rules(self):
        shared = _shared()
        shared["discovery"]["release_notes_issue"]["match_body"] = "yes"
        self.assertIn(
            "steps.yml: discovery.release_notes_issue: match_body must be true or false",
            cfg.validate_shared(shared),
        )
        shared = _shared()
        shared["discovery"]["milestone"]["match_body"] = True
        self.assertTrue(
            any(
                "discovery.milestone must have" in e
                for e in cfg.validate_shared(shared)
            )
        )


if __name__ == "__main__":
    main()
