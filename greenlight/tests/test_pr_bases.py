from __future__ import annotations

import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest
from github.PullRequest import PullRequest

from greenlight import pr_bases
from greenlight.constants import TARGET_REPO
from greenlight.pr_listing import OpenPR
from greenlight.scan_memory import ScanMemory

_STACK_KEY = ("sha1", "stack-below", "stack-top")


def _open_pr(number: int, head_sha: str | None = None, *, base_accepted: bool | None = True) -> OpenPR:
    return OpenPR(
        TARGET_REPO, number, "alice", f"fix {number}", f"https://example.test/{number}", head_sha, None, base_accepted
    )


@pytest.mark.parametrize(
    ("refs", "accepted"),
    [
        pytest.param({"base": {"ref": "main"}}, True, id="no-stack-on-main"),
        pytest.param({"base": {"ref": "release/2.9"}}, False, id="no-stack-off-main"),
        pytest.param({"base": {"ref": "alice/part-1"}, "stack": {"base": {"ref": "main"}}}, True, id="stack-on-main"),
    ],
)
def test_judging_a_listed_pygithub_pulls_base_sends_no_request(refs, accepted):
    requester = Mock()
    requester.requestJsonAndCheck.side_effect = AssertionError("a listed PR was fetched")
    payload = {
        "url": "https://api.github.com/repos/pytorch/pytorch/pulls/1",
        "number": 1,
        "head": {"sha": "abc", "ref": "alice/part-2"},
        **refs,
    }
    # A get_pulls page builds each item this way: from the list payload, not yet completed.
    pull = PullRequest(requester, {}, payload, completed=False)

    assert pr_bases.listed_base_accepted(pull) is accepted
    assert requester.mock_calls == []


class _LiveRef:
    def __init__(self, ref: str, sha: str = "sha1") -> None:
        self.ref = ref
        self.sha = sha


class LivePR:
    def __init__(
        self, base_ref: str, trunk: str | None, *, head_sha: str = "sha1", head_ref: str = "stack-top"
    ) -> None:
        self.base = _LiveRef(base_ref)
        self.head = _LiveRef(head_ref, head_sha)
        self.raw_data: dict[str, object] = {} if trunk is None else {"stack": {"base": {"ref": trunk}}}


def _stacked(number: int, head_sha: str = "sha1", base_ref: str = "stack-below", head_ref: str = "stack-top") -> OpenPR:
    return replace(_open_pr(number, head_sha, base_accepted=None), base_ref=base_ref, head_ref=head_ref)


def _resolve(
    memory: ScanMemory, prs: list[OpenPR], *, live: dict[int, LivePR | Exception]
) -> tuple[list[OpenPR], list[int], list[int]]:
    reads: list[int] = []
    failed: list[int] = []

    def fetch_pr(number: int) -> LivePR:
        reads.append(number)
        answer = live[number]
        if isinstance(answer, Exception):
            raise answer
        return answer

    resolved = pr_bases.resolve_unknown_bases(
        prs, memory=memory, fetch_pr=fetch_pr, failed=failed, cancel_event=threading.Event()
    )
    return resolved, reads, failed


def test_an_accepted_base_is_kept_and_reused_without_a_read():
    memory = ScanMemory()

    first, first_reads, _ = _resolve(memory, [_stacked(1)], live={1: LivePR("stack-below", "main")})
    second, second_reads, failed = _resolve(memory, [_stacked(1)], live={})

    assert first_reads == [1]
    assert second_reads == []
    assert failed == []
    assert [pr.base_accepted for pr in first] == [True]
    assert second == first


def test_a_refused_base_is_never_kept_so_a_trunk_moved_onto_main_is_seen_on_the_next_tick():
    memory = ScanMemory()
    prs = [_stacked(1)]

    first, first_reads, _ = _resolve(memory, prs, live={1: LivePR("stack-below", "release/2.9")})
    second, second_reads, _ = _resolve(memory, prs, live={1: LivePR("stack-below", "main")})

    assert (first_reads, second_reads) == ([1], [1])
    assert [pr.base_accepted for pr in first] == [False]
    assert [pr.base_accepted for pr in second] == [True]


@pytest.mark.parametrize(
    "live",
    [
        pytest.param(LivePR("stack-below", "main", head_sha="sha1-pushed"), id="head-sha"),
        pytest.param(LivePR("main", None), id="base-ref"),
        pytest.param(LivePR("stack-below", "main", head_ref="renamed"), id="head-ref"),
    ],
)
def test_an_accepted_base_read_off_a_live_pr_unlike_the_listing_is_not_kept(live):
    memory = ScanMemory()

    resolved, reads, _ = _resolve(memory, [_stacked(1)], live={1: live})
    _again, again_reads, _ = _resolve(memory, [_stacked(1)], live={1: live})

    assert resolved[0].base_accepted is True
    assert (reads, again_reads) == ([1], [1])
    assert not memory.base_accepted(1, _STACK_KEY)


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"head_sha": "sha1-pushed"}, id="head-sha"),
        pytest.param({"base_ref": "main-ish"}, id="base-ref"),
        pytest.param({"head_ref": "renamed"}, id="head-ref"),
    ],
)
def test_a_pr_listed_under_another_key_has_its_base_read_again(changed):
    memory = ScanMemory()
    memory.remember_base(1, _STACK_KEY)

    resolved, reads, _ = _resolve(memory, [_stacked(1, **changed)], live={1: LivePR("release/2.9", None)})

    assert reads == [1]
    assert resolved[0].base_accepted is False
    assert not memory.base_accepted(1, _STACK_KEY)


def test_a_failed_base_read_is_never_kept():
    memory = ScanMemory()

    resolved, reads, failed = _resolve(memory, [_stacked(1)], live={1: RuntimeError("boom")})
    again, again_reads, _ = _resolve(memory, [_stacked(1)], live={1: LivePR("stack-below", "main")})

    assert (resolved, reads, failed) == ([], [1], [1])
    assert again_reads == [1]
    assert again[0].base_accepted is True


def test_a_failed_read_under_another_key_drops_the_earlier_acceptance():
    memory = ScanMemory()
    memory.remember_base(1, _STACK_KEY)

    _resolve(memory, [_stacked(1, head_sha="sha2")], live={1: RuntimeError("boom")})
    back, reads, _ = _resolve(memory, [_stacked(1)], live={1: LivePR("stack-below", "release/2.9")})

    assert reads == [1]
    assert back[0].base_accepted is False
    assert not memory.base_accepted(1, _STACK_KEY)


def test_a_rate_limit_skip_under_another_key_drops_the_earlier_acceptance():
    memory = ScanMemory()
    memory.remember_base(1, _STACK_KEY)
    cancel = threading.Event()
    cancel.set()
    failed: list[int] = []

    def fetch_pr(number: int) -> LivePR:
        raise AssertionError(f"PR #{number} read after a rate limit")

    pr_bases.resolve_unknown_bases(
        [_stacked(1, head_sha="sha2")], memory=memory, fetch_pr=fetch_pr, failed=failed, cancel_event=cancel
    )

    assert failed == [1]
    assert not memory.base_accepted(1, _STACK_KEY)


def test_a_pr_missing_any_part_of_the_key_is_read_every_time():
    memory = ScanMemory()
    prs = [replace(_stacked(1), head_ref=None)]
    live: dict[int, LivePR | Exception] = {1: LivePR("stack-below", "main")}

    _resolve(memory, prs, live=live)
    _resolved, reads, _ = _resolve(memory, prs, live=live)

    assert reads == [1]


def test_only_the_bases_of_the_listed_prs_whose_base_is_still_unknown_are_kept():
    memory = ScanMemory()
    for number in (5, 6, 7):
        memory.remember_base(number, (f"sha{number}", "stack-below", "stack-top"))

    prs = [_open_pr(6, "sha6"), _stacked(7, "sha7"), _stacked(1)]
    _resolve(memory, prs, live={1: LivePR("stack-below", "main")})

    assert not memory.base_accepted(5, ("sha5", "stack-below", "stack-top"))
    assert not memory.base_accepted(6, ("sha6", "stack-below", "stack-top"))
    assert memory.base_accepted(7, ("sha7", "stack-below", "stack-top"))
    assert memory.base_accepted(1, _STACK_KEY)


def test_a_failed_native_stack_lookup_drops_the_pr_as_a_failed_read():
    failed: list[int] = []

    def resolve(pr: object) -> str | None:
        raise RuntimeError("every stack lookup failed")

    resolved = pr_bases.resolve_unknown_bases(
        [_stacked(1)],
        memory=ScanMemory(),
        fetch_pr=lambda number: LivePR("stack-below", None),
        failed=failed,
        cancel_event=threading.Event(),
        resolve_trunk_for_pr=lambda number: resolve,
    )

    assert resolved == []
    assert failed == [1]


@pytest.mark.parametrize(
    ("base_ref", "stack_trunk", "proven"),
    [
        pytest.param("main", None, True, id="main"),
        pytest.param("alice/part-1", "main", True, id="native-stack-on-main"),
        pytest.param("main", "release/2.9", True, id="main-in-a-stack-on-another-trunk"),
        pytest.param("alice/part-1", "release/2.9", False, id="native-stack-on-another-trunk"),
        pytest.param("gh/alice/1/base", None, False, id="ghstack"),
        pytest.param("release/2.9", None, False, id="another-base"),
        pytest.param(None, None, False, id="issues-endpoint"),
    ],
)
def test_a_gate_repos_listed_base_is_proven_only_on_main_or_a_native_stack_on_main(base_ref, stack_trunk, proven):
    open_pr = replace(_open_pr(1, base_accepted=None), base_ref=base_ref, stack_trunk=stack_trunk)

    assert pr_bases.base_proven(open_pr) is proven


@pytest.mark.parametrize(
    ("base_accepted", "lenient"),
    [pytest.param(True, False, id="accepted"), pytest.param(False, True, id="refused"), (None, False)],
)
def test_only_a_pytorchbot_listing_refuses_a_base_from_the_payload(base_accepted, lenient):
    open_pr = replace(_open_pr(1, base_accepted=base_accepted), base_ref="release/2.9")

    assert pr_bases.base_refused(open_pr, strict_base=False) is lenient
    assert pr_bases.base_refused(open_pr, strict_base=True) is False
