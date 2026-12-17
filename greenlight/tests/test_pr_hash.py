from dataclasses import replace

import pytest

from greenlight.pr_hash import (
    BOT_COMMAND_MENTIONS,
    BOT_LOGINS,
    HASH_SCHEME_VERSION,
    HumanEvent,
    PRFingerprint,
    compute_pr_hash,
    is_bot,
    is_bot_command,
    normalize_pr_body,
)


def _fingerprint(
    *,
    head_sha: str = "def456",
    human_events: tuple[HumanEvent, ...] | None = None,
    scheme_version: int = HASH_SCHEME_VERSION,
    body: str = "",
) -> PRFingerprint:
    events = (
        human_events
        if human_events is not None
        else (
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        )
    )
    return PRFingerprint(head_sha=head_sha, human_events=events, scheme_version=scheme_version, body=body)


def test_compute_pr_hash_is_deterministic_for_same_input():
    fp = _fingerprint()

    assert compute_pr_hash(fp) == compute_pr_hash(fp)


def test_compute_pr_hash_ignores_human_events_order():
    fp = _fingerprint()
    reordered = PRFingerprint(
        head_sha=fp.head_sha,
        human_events=tuple(reversed(fp.human_events)),
        scheme_version=fp.scheme_version,
    )

    assert compute_pr_hash(fp) == compute_pr_hash(reordered)


def test_compute_pr_hash_same_id_human_events_are_order_independent_when_body_differs():
    event_a = HumanEvent(id=9, body="a")
    event_b = HumanEvent(id=9, body="b")
    order_1 = _fingerprint(human_events=(event_a, event_b))
    order_2 = _fingerprint(human_events=(event_b, event_a))

    assert compute_pr_hash(order_1) == compute_pr_hash(order_2)


def test_compute_pr_hash_changes_with_head_sha():
    fp = _fingerprint()
    other = _fingerprint(head_sha="different-head-sha")

    assert compute_pr_hash(fp) != compute_pr_hash(other)


def test_compute_pr_hash_changes_when_human_event_added():
    fp = _fingerprint()
    extra_event = HumanEvent(id=3, body="nit")
    other = PRFingerprint(
        head_sha=fp.head_sha,
        human_events=(*fp.human_events, extra_event),
        scheme_version=fp.scheme_version,
    )

    assert compute_pr_hash(fp) != compute_pr_hash(other)


def test_compute_pr_hash_changes_with_human_event_id():
    fp = _fingerprint()
    events = (
        HumanEvent(id=99, body="lgtm"),
        HumanEvent(id=1, body="hi"),
    )
    other = _fingerprint(human_events=events)

    assert compute_pr_hash(fp) != compute_pr_hash(other)


def test_compute_pr_hash_changes_with_human_event_body():
    fp = _fingerprint()
    edited = tuple(HumanEvent(id=e.id, body="EDITED") if e.id == 1 else e for e in fp.human_events)
    other = PRFingerprint(head_sha=fp.head_sha, human_events=edited, scheme_version=fp.scheme_version)

    assert compute_pr_hash(fp) != compute_pr_hash(other)


def test_compute_pr_hash_changes_with_scheme_version():
    fp = _fingerprint()
    other = _fingerprint(scheme_version=fp.scheme_version + 1)

    assert compute_pr_hash(fp) != compute_pr_hash(other)


def test_compute_pr_hash_returns_64_lowercase_hex_chars():
    digest = compute_pr_hash(_fingerprint())

    assert len(digest) == 64
    assert all(c in "0123456789abcdef" for c in digest)


def test_compute_pr_hash_handles_lone_surrogate_in_body_without_raising():
    event = HumanEvent(id=1, body="\ud800")
    fp = _fingerprint(human_events=(event,))

    digest = compute_pr_hash(fp)

    assert len(digest) == 64
    assert compute_pr_hash(fp) == digest


def test_compute_pr_hash_golden_scheme_v5():
    """Golden digest pinning scheme v5 (SHA-256).

    Any change to the payload, its canonicalization, or the hash algorithm breaks
    this on purpose; regenerate the literal only alongside a HASH_SCHEME_VERSION bump.
    """
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        ),
        scheme_version=5,
    )

    assert compute_pr_hash(fp) == "f93158fd3d91a5458181ba78ff6f5d96abc6a00b0b668115ef113833d533b66c"


def test_compute_pr_hash_golden_pins_canonical_sort_key_scheme_v5():
    """Golden that pins the payload sort KEY (``key=_canonical``), not just the algorithm.

    The fixture is crafted so canonical (sorted-dict-key) ordering diverges from a
    naive ``key=str`` / field-order / insertion ordering: canonical weighs ``body``
    first (``body`` sorts before ``id``), while ``str`` weighs ``id`` first. Swapping
    ``key=_canonical`` for ``key=str`` (or dropping the sort) reorders the list and
    breaks this digest.
    """
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=1, body="z"),
            HumanEvent(id=2, body="a"),
        ),
        scheme_version=5,
    )

    assert compute_pr_hash(fp) == "1301c1364eff060bfb8b94f3252e8256637279b8c48be6638f502b06db24922d"


def test_compute_pr_hash_golden_scheme_v6():
    """Golden digest pinning scheme v6 (SHA-256).

    Any change to the payload, its canonicalization, or the hash algorithm breaks
    this on purpose; regenerate the literal only alongside a HASH_SCHEME_VERSION bump.
    """
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        ),
        scheme_version=6,
    )

    assert compute_pr_hash(fp) == "cb4e0c1926ec5d63d4ba09290d1ccdd46ba7cf2e0c2e2ece2a9fbfefc5fc3226"


def test_compute_pr_hash_golden_pins_canonical_sort_key_scheme_v6():
    """Golden that pins the payload sort KEY (``key=_canonical``) at scheme v6.

    The fixture is crafted so canonical (sorted-dict-key) ordering diverges from a
    naive ``key=str`` / field-order / insertion ordering: canonical weighs ``body``
    first (``body`` sorts before ``id``), while ``str`` weighs ``id`` first. Swapping
    ``key=_canonical`` for ``key=str`` (or dropping the sort) reorders the list and
    breaks this digest.
    """
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=1, body="z"),
            HumanEvent(id=2, body="a"),
        ),
        scheme_version=6,
    )

    assert compute_pr_hash(fp) == "a6178791d05cc91fe764b8cdfc5321ea871652aaaff608a02c5a20a71e8f20da"


@pytest.mark.parametrize(
    ("scheme_version", "expected"),
    [
        (5, "f93158fd3d91a5458181ba78ff6f5d96abc6a00b0b668115ef113833d533b66c"),
        (6, "cb4e0c1926ec5d63d4ba09290d1ccdd46ba7cf2e0c2e2ece2a9fbfefc5fc3226"),
    ],
)
def test_compute_pr_hash_ignores_body_before_scheme_v7(scheme_version: int, expected: str) -> None:
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        ),
        scheme_version=scheme_version,
        body="an author-written description",
    )

    assert compute_pr_hash(fp) == expected


def test_compute_pr_hash_golden_scheme_v7():
    """Golden digest pinning the current scheme (v7, SHA-256), which hashes the normalized body.

    Any change to the payload, its canonicalization, or the hash algorithm breaks
    this on purpose; regenerate the literal only alongside a HASH_SCHEME_VERSION bump.
    """
    fp = PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        ),
        scheme_version=7,
        body="Fix the thing.",
    )

    assert compute_pr_hash(fp) == "9a5f2c6bd451d8187a293d652a631ba6140b95be95c5a75372adc60608d53959"


def _golden_v7_fingerprint(base_ref: str | None) -> PRFingerprint:
    return PRFingerprint(
        head_sha="def456",
        human_events=(
            HumanEvent(id=2, body="lgtm"),
            HumanEvent(id=1, body="hi"),
        ),
        scheme_version=7,
        body="Fix the thing.",
        base_ref=base_ref,
    )


@pytest.mark.parametrize(
    ("base_ref", "expected"),
    [
        (None, "9a5f2c6bd451d8187a293d652a631ba6140b95be95c5a75372adc60608d53959"),
        ("main", "fed82cb90b74af016e7b4a88760345eaf115ff21b0d4bc071d5841b3807cb57b"),
        ("feature-1", "9d09429350d3d0811939ad706b1a189eea90b40cde508fbe1968018459ea95c2"),
    ],
)
def test_compute_pr_hash_golden_base_ref(base_ref: str | None, expected: str) -> None:
    """Golden digests for the optional base branch.

    ``None`` leaves ``base_ref`` out of the payload, so it pins the plain scheme-7 digest of
    ``test_compute_pr_hash_golden_scheme_v7``; a set ``base_ref`` adds it and pins its own digest.
    """
    assert compute_pr_hash(_golden_v7_fingerprint(base_ref)) == expected


def test_compute_pr_hash_empty_base_ref_differs_from_unset():
    assert compute_pr_hash(_golden_v7_fingerprint("")) != compute_pr_hash(_golden_v7_fingerprint(None))


def test_compute_pr_hash_changes_with_body_at_scheme_v7():
    fp = _fingerprint(scheme_version=7)

    assert compute_pr_hash(fp) != compute_pr_hash(replace(fp, body="Fix the thing."))
    assert compute_pr_hash(replace(fp, body="a")) != compute_pr_hash(replace(fp, body="b"))


def test_compute_pr_hash_ignores_tool_rewrites_of_body_at_scheme_v7():
    before = (
        "Stack from [ghstack](https://github.com/ezyang/ghstack/tree/0.15.0) (oldest at bottom):\n* __->__ #2\n\nBody"
    )
    after = (
        "Stack from [ghstack](https://github.com/ezyang/ghstack/tree/0.15.0) (oldest at bottom):\n"
        "* #3\n* __->__ #2\n\nBody\n\ncc @alice"
    )
    fp_before = _fingerprint(scheme_version=7, body=normalize_pr_body(before))
    fp_after = _fingerprint(scheme_version=7, body=normalize_pr_body(after))

    assert compute_pr_hash(fp_before) == compute_pr_hash(fp_after)


def test_hash_scheme_version_is_pinned():
    assert HASH_SCHEME_VERSION == 7


def test_pr_fingerprint_scheme_version_defaults_to_current_scheme():
    fp = PRFingerprint(head_sha="def", human_events=())

    assert fp.scheme_version == HASH_SCHEME_VERSION
    assert fp.body == ""
    assert fp.base_ref is None


_GHSTACK_HEADER = "Stack from [ghstack](https://github.com/ezyang/ghstack/tree/0.15.0) (oldest at bottom):"
_AUTHOR_TEXT = "## BC-breaking?\nNo.\n\n* a bullet the author wrote\n* another one"


def test_normalize_pr_body_none_is_empty():
    assert normalize_pr_body(None) == ""


def test_normalize_pr_body_plain_body_is_only_stripped():
    assert normalize_pr_body("\n  Fix the thing.\n\nDetails here.  \n\n") == "Fix the thing.\n\nDetails here."


def test_normalize_pr_body_unifies_line_endings():
    assert normalize_pr_body("a\r\nb\rc\nd") == "a\nb\nc\nd"


def test_normalize_pr_body_removes_leading_ghstack_stack_block():
    body = f"{_GHSTACK_HEADER}\n* __->__ #209226\n* #209225\n* #209224\n\n{_AUTHOR_TEXT}"

    assert normalize_pr_body(body) == _AUTHOR_TEXT


def test_normalize_pr_body_removes_ghstack_block_after_leading_blank_lines_and_crlf():
    body = f"\r\n  \r\n{_GHSTACK_HEADER}\r\n* (to be filled)\r\n\r\n{_AUTHOR_TEXT}"

    assert normalize_pr_body(body) == _AUTHOR_TEXT


def test_normalize_pr_body_removes_ghstack_header_of_any_version():
    body = "Stack from [ghstack](https://github.com/ezyang/ghstack) (oldest at bottom):\n* __->__ #1\n\nBody"

    assert normalize_pr_body(body) == "Body"


def test_normalize_pr_body_stack_rewrite_does_not_change_result():
    old = f"{_GHSTACK_HEADER}\n* __->__ #2\n* #1\n\n{_AUTHOR_TEXT}"
    new = f"{_GHSTACK_HEADER.replace('0.15.0', '0.16.0')}\n* #3\n* __->__ #2\n\n{_AUTHOR_TEXT}"

    assert normalize_pr_body(old) == normalize_pr_body(new)


def test_normalize_pr_body_keeps_ghstack_block_not_at_top():
    body = f"Intro.\n\n{_GHSTACK_HEADER}\n* __->__ #2"

    assert normalize_pr_body(body) == body


def test_normalize_pr_body_header_only_body_is_empty():
    assert normalize_pr_body(_GHSTACK_HEADER) == ""


def test_normalize_pr_body_removes_tool_trailer_lines():
    body = (
        "Fix the thing.\n\n"
        "ghstack-source-id: 0123456789abcdef\n"
        "Differential Revision: D138058249\n"
        "Differential Revision: [D138058249](https://our.internmc.facebook.com/intern/diff/D138058249)"
    )

    assert normalize_pr_body(body) == "Fix the thing."


@pytest.mark.parametrize("marker", ["@diff-train-skip-merge", "#diff-train-skip-merge", "diff-train-skip-merge"])
def test_normalize_pr_body_adding_the_skip_merge_marker_does_not_change_result(marker):
    body = "Fix the thing.\n\nMore detail."

    assert normalize_pr_body(f"{body}\n\n {marker} \n") == normalize_pr_body(body)
    assert normalize_pr_body(f"{marker}\n{body}") == normalize_pr_body(body)


def test_normalize_pr_body_keeps_the_skip_merge_marker_inside_a_sentence():
    body = "Do not add @diff-train-skip-merge here.\nnot #diff-train-skip-merge-ish"

    assert normalize_pr_body(body) == body


def test_normalize_pr_body_keeps_trailer_words_not_at_line_start():
    body = "See the Differential Revision: D1 note.\nnot ghstack-source-id: x"

    assert normalize_pr_body(body) == body


def test_normalize_pr_body_appended_cc_normalizes_to_body_without_it():
    body = "Fix the thing.\n\nMore detail."
    appended = f"{body}\n\ncc @alice @org/team @bob-smith"

    assert normalize_pr_body(appended) == normalize_pr_body(body) == body


def test_normalize_pr_body_cc_replaced_in_place_normalizes_like_before():
    before = "Fix the thing.\n\ncc @alice\n\nMore detail."
    after = "Fix the thing.\n\ncc @alice @bob\n\nMore detail."

    assert normalize_pr_body(before) == normalize_pr_body(after)
    assert "@alice" not in normalize_pr_body(after)


def test_normalize_pr_body_removes_every_whole_line_cc_list():
    body = "cc @alice\n\ntext\n\n  cc @bob @org/team \t"

    assert normalize_pr_body(body) == "text"


def test_normalize_pr_body_removes_appended_cc_footer_after_crlf_body():
    assert normalize_pr_body("Fix the thing.\r\n\r\ncc @alice @bob") == "Fix the thing."


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("Thanks, cc @alice for the idea.", id="mid-sentence"),
        pytest.param("cc @alice was right about this.", id="line-start-prose"),
        pytest.param("Ping: cc @alice", id="line-end-prose"),
        pytest.param("```\n$ notify cc @alice\n```", id="inline-code"),
    ],
)
def test_normalize_pr_body_keeps_inline_cc_mentions(body):
    assert normalize_pr_body(body) == body


def test_normalize_pr_body_edit_of_inline_cc_changes_result():
    body = "Thanks, cc @alice for the idea.\n\ncc @bob"
    edited = body.replace("cc @alice", "cc @carol")

    assert normalize_pr_body(body) == "Thanks, cc @alice for the idea."
    assert normalize_pr_body(body) != normalize_pr_body(edited)


def test_normalize_pr_body_cc_without_mention_is_kept():
    assert normalize_pr_body("cc nobody here") == "cc nobody here"


def test_normalize_pr_body_author_edit_changes_result():
    body = f"{_GHSTACK_HEADER}\n* __->__ #2\n\n{_AUTHOR_TEXT}\n\ncc @alice"
    edited = body.replace("No.", "Yes: the default changes.")

    assert normalize_pr_body(body) != normalize_pr_body(edited)


@pytest.mark.parametrize(
    ("login", "user_type", "expected"),
    [
        ("some-app", "Bot", True),
        ("some-app", "BOT", True),
        ("some-app", "bot", True),
        ("SomeApp[bot]", None, True),
        ("someapp[BOT]", None, True),
        ("Dependabot", None, True),
        ("DEPENDABOT", "User", True),
        ("pytorch-bot[bot]", None, True),
        ("pytorchbot", None, True),
        ("octocat", "User", False),
        ("octocat", None, False),
        ("octocat", "", False),
        (None, "Bot", True),
        ("", "Bot", True),
        (None, None, False),
        ("", None, False),
    ],
)
def test_is_bot_truth_table(login: str | None, user_type: str | None, expected: bool) -> None:
    assert is_bot(login, user_type) == expected


def test_is_bot_default_user_type_is_none():
    assert is_bot("octocat") is False


def test_bot_logins_are_lowercase_and_bracket_free():
    for login in BOT_LOGINS:
        assert login == login.lower()
        assert not login.endswith("[bot]")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("@pytorchbot merge", True),
        ("@pytorchmergebot rebase", True),
        ("@claude please review", True),
        ("@greenlight status", True),
        ("@meta-codesync sync", True),
        ("@PyTorchBot merge", True),
        ("@PYTORCHMERGEBOT REBASE", True),
        ("@Claude", True),
        ("@GreenLight recheck", True),
        ("@Meta-CodeSync sync", True),
        ("please run @pytorchbot merge -f now", True),
        ("lgtm, cc @claude", True),
        ("plain human comment", False),
        ("no handle at all", False),
        ("reach me at foo@bar.com", False),
        ("pytorchbot without the at-sign", False),
        ("", False),
        (None, False),
    ],
)
def test_is_bot_command_truth_table(body: str | None, expected: bool) -> None:
    assert is_bot_command(body) == expected


def test_is_bot_command_matches_both_pytorch_handles_independently():
    # '@pytorchbot' is not a substring of '@pytorchmergebot', so each must be listed to be caught.
    assert "@pytorchbot" not in "@pytorchmergebot"
    assert is_bot_command("@pytorchbot merge") is True
    assert is_bot_command("@pytorchmergebot rebase") is True


def test_is_bot_command_handles_lone_surrogate_without_raising():
    assert is_bot_command("\ud800 @pytorchbot merge") is True
    assert is_bot_command("\ud800 no handle here") is False


def test_bot_command_mentions_are_lowercase_and_at_prefixed():
    for mention in BOT_COMMAND_MENTIONS:
        assert mention == mention.lower()
        assert mention.startswith("@")
