from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from greenlight import cohort, merge_authz
from greenlight.pr_hash import BOT_LOGINS

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_HUMAN = "ezyang"


def test_evaluation_cohort_keeps_humans_and_lowercases():
    assert cohort.evaluation_cohort(frozenset({_HUMAN, "OctoCat"})) == frozenset({_HUMAN, "octocat"})


@pytest.mark.parametrize("bot", sorted(BOT_LOGINS))
def test_evaluation_cohort_drops_every_known_bot(bot: str) -> None:
    assert cohort.evaluation_cohort(frozenset({_HUMAN, bot})) == frozenset({_HUMAN})


def test_evaluation_cohort_drops_app_shaped_logins():
    assert cohort.evaluation_cohort(frozenset({_HUMAN, "some-app[bot]"})) == frozenset({_HUMAN})


@pytest.mark.parametrize(
    "login",
    [
        pytest.param(cohort.GREENLIGHT_APP_SLUG, id="bare-slug"),
        pytest.param(cohort.GREENLIGHT_APP_SLUG.upper(), id="uppercased-slug"),
        pytest.param(f"{cohort.GREENLIGHT_APP_SLUG}[bot]", id="rest-app-login"),
    ],
)
def test_evaluation_cohort_never_includes_greenlight_itself(login: str) -> None:
    assert cohort.evaluation_cohort(frozenset({_HUMAN, login})) == frozenset({_HUMAN})


def test_greenlight_slug_is_not_covered_by_the_bot_predicate():
    # The explicit guard is load-bearing, not belt-and-braces: the bare slug merge_rules would
    # name is absent from BOT_LOGINS and carries no [bot] suffix.
    assert cohort.GREENLIGHT_APP_SLUG not in BOT_LOGINS
    assert not cohort.GREENLIGHT_APP_SLUG.endswith("[bot]")


def test_evaluation_cohort_drops_empty_logins():
    assert cohort.evaluation_cohort(frozenset({_HUMAN, ""})) == frozenset({_HUMAN})


def test_evaluation_cohort_of_an_empty_set_is_empty():
    assert cohort.evaluation_cohort(frozenset()) == frozenset()


_AUTHOR = "albanD"
_TORCH = "torch/nn/functional.py"
_DOCS = "docs/source/nn.rst"


@dataclass(frozen=True)
class _Rule:
    approvers: frozenset[str]
    valid: bool = True
    covers_all: bool = False
    paths: frozenset[str] = frozenset()

    def covers(self, files: Iterable[str]) -> bool:
        return set(files) <= self.paths


class _Files:
    """The ``files`` callable for ``assess_coverage``, counting its calls."""

    def __init__(self, files: Sequence[str] | None = (_TORCH,)) -> None:
        self.files = files
        self.calls = 0

    def __call__(self) -> Sequence[str] | None:
        self.calls += 1
        return self.files


def test_evaluation_cohort_membership_is_independent_of_eligibility():
    # A cohort member is evaluated; whether that evaluation has authority is assess_rules's answer.
    resolved = cohort.evaluation_cohort(frozenset({_HUMAN, "octocat"}))
    assert resolved == frozenset({_HUMAN, "octocat"})
    rule = _Rule(frozenset({_HUMAN}))
    assert cohort.assess_rules("octocat", (rule,)).rule is None
    assert cohort.assess_rules(_HUMAN, (rule,)).rule is rule


def test_assess_rules_refuses_greenlight_itself_although_a_rule_names_it():
    greenlight_review_bot = _Rule(frozenset({cohort.GREENLIGHT_APP_SLUG}))
    assert cohort.assess_rules(cohort.GREENLIGHT_APP_SLUG, (greenlight_review_bot,)) == (
        None,
        "excluded (bot or greenlight)",
    )


def test_assess_rules_refuses_a_missing_author():
    assert cohort.assess_rules(None, (_Rule(frozenset({_AUTHOR})),)) == (None, "no author")
    assert cohort.assess_rules("", (_Rule(frozenset({_AUTHOR})),)) == (None, "no author")


def test_assess_rules_matches_approvers_in_exact_case():
    miscased = _Rule(frozenset({"alband"}))
    exact = _Rule(frozenset({_AUTHOR}))

    assert cohort.assess_rules(_AUTHOR, (miscased,)) == (
        None,
        f"no merge rule names {_AUTHOR!r} in exact case; a rule names 'alband'",
    )
    assert cohort.assess_rules(_AUTHOR, (miscased, exact)) == (exact, "eligible")


def test_assess_rules_accepts_any_valid_rule_naming_the_author_whatever_its_paths():
    docs_only = merge_authz.compile_rule("docs", ["docs/**"], frozenset({_AUTHOR}))

    assert cohort.assess_rules(_AUTHOR, (docs_only,)) == (docs_only, "eligible")


def test_assess_rules_never_qualifies_a_login_named_only_by_an_invalid_rule():
    broken = merge_authz.compile_rule("broken", ["docs/{a,b}/**"], frozenset({_AUTHOR}))
    assert not broken.valid

    # The case-variant hint ignores the invalid rule too: it could not qualify the variant either.
    assert cohort.assess_rules(_AUTHOR, (broken,)) == (None, f"no merge rule names {_AUTHOR!r} in exact case")
    assert (
        cohort.assess_rules(_AUTHOR.lower(), (broken,)).reason
        == f"no merge rule names {_AUTHOR.lower()!r} in exact case"
    )


def test_assess_coverage_passes_a_covers_all_rule_without_listing_the_files():
    catch_all = _Rule(frozenset({_AUTHOR}), covers_all=True)
    files = _Files(None)

    assert cohort.assess_coverage(_AUTHOR, (catch_all,), files) == (catch_all, "eligible")
    assert files.calls == 0


def test_assess_coverage_passes_a_path_scoped_rule_that_covers_every_changed_file():
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))
    files = _Files((_DOCS,))

    assert cohort.assess_coverage(_AUTHOR, (docs_only,), files) == (docs_only, "eligible")
    assert files.calls == 1


def test_assess_coverage_refuses_a_path_scoped_rule_that_misses_one_changed_file():
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))

    assert cohort.assess_coverage(_AUTHOR, (docs_only,), _Files((_DOCS, _TORCH))) == (
        None,
        "no single merge rule naming this login covers all changed files (2)",
    )


def test_assess_coverage_never_takes_the_union_of_two_naming_rules():
    torch_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_TORCH}))
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))
    both = _Rule(frozenset({_AUTHOR}), paths=frozenset({_TORCH, _DOCS}))
    files = _Files((_TORCH, _DOCS))

    assert cohort.assess_coverage(_AUTHOR, (torch_only, docs_only), files).rule is None
    assert cohort.assess_coverage(_AUTHOR, (torch_only, docs_only, both), files).rule is both
    assert files.calls == 2


def test_assess_coverage_refuses_unknown_files():
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))

    assert cohort.assess_coverage(_AUTHOR, (docs_only,), _Files(None)) == (None, "file listing unavailable")


def test_assess_coverage_ignores_a_rule_that_names_someone_else():
    covers_torch = _Rule(frozenset({"octocat"}), paths=frozenset({_TORCH}))
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))

    assert cohort.assess_coverage(_AUTHOR, (covers_torch, docs_only), _Files((_TORCH,))).rule is None


@pytest.mark.parametrize("covers_all", [True, False])
def test_assess_coverage_never_qualifies_a_login_through_an_invalid_rule(covers_all: bool) -> None:
    invalid = _Rule(frozenset({_AUTHOR}), valid=False, covers_all=covers_all, paths=frozenset({_TORCH}))
    docs_only = _Rule(frozenset({_AUTHOR}), paths=frozenset({_DOCS}))
    files = _Files((_TORCH,))

    assert cohort.assess_coverage(_AUTHOR, (invalid,), files) == (
        None,
        f"no merge rule names {_AUTHOR!r} in exact case",
    )
    assert files.calls == 0
    assert cohort.assess_coverage(_AUTHOR, (invalid, docs_only), files).rule is None


@pytest.mark.parametrize(
    ("login", "reason"),
    [
        pytest.param(None, "no author", id="no-author"),
        pytest.param(cohort.GREENLIGHT_APP_SLUG, "excluded (bot or greenlight)", id="greenlight"),
        pytest.param("mallory", "no merge rule names 'mallory' in exact case", id="unnamed"),
    ],
)
def test_assess_coverage_refuses_whom_assess_rules_refuses_without_listing_the_files(
    login: str | None, reason: str
) -> None:
    catch_all = _Rule(frozenset({_AUTHOR, cohort.GREENLIGHT_APP_SLUG}), covers_all=True)
    files = _Files()

    assert cohort.assess_coverage(login, (catch_all,), files) == (None, reason)
    assert files.calls == 0


def test_assess_coverage_with_compiled_rules():
    docs = merge_authz.compile_rule("docs", ["docs/**"], frozenset({_AUTHOR}))
    catch_all = merge_authz.compile_rule("all", ["*"], frozenset({"octocat"}))

    assert cohort.assess_coverage(_AUTHOR, (docs, catch_all), _Files(("docs/index.md",))).rule is docs
    assert cohort.assess_coverage(_AUTHOR, (docs, catch_all), _Files(("docs/index.md", "setup.py"))).rule is None
    assert cohort.assess_coverage("octocat", (docs, catch_all), _Files(None)).rule is catch_all
