# Stack context

A policy whose workflow runs the "Collect stack context" step shows the reviewer
the open pull requests among the five directly above the reviewed one in its
ghstack or GitHub stack, each with its diff. The replay rebuilds that as of the
replayed verdict's `decision_version`, the cutoff the comment filter uses, rather
than as of today: by replay time the pull requests above a landed one have
usually closed, and ghstack has rewritten the listing in the body. A GitHub
stack's is rebuilt best effort, from its membership today, by `stack_native.py`.

**The step is pinned.** `stack_step.py` and `stack.py` reproduce its ghstack
branch line by line, bar its check of a sibling's base name, which the rebuild,
diffing from the base's SHA, never reads. Loading a policy refuses a step
digesting to no pin in `stack_step.STACK_CONTEXT_BY_PIN`: `STEP_SHA256`, the
step reading the reviewed repo from the `target` outputs, or its earlier versions,
`PYTORCH_ONLY_STEP_SHA256` and the ghstack-only `GHSTACK_ONLY_STEP_SHA256`, each
replaying as CI ran it. Every key but `name`
counts: an edited `run:`, `env` or `shell`, or an added `if:`, is refused. The
gate finds it by a `run:` naming `/tmp/greenlight-stack` and refuses a second
one; neither its order nor its job is checked. A policy without the step replays
with no stack context, as CI ran it, and so does one with the step moved into a
script, a known limit. Changing the step means porting it and re-pinning.

**The body is read back under every policy.** For every ghstack pull request
whose diff no gate declines, the metadata document's body is the body at
the cutoff: the newest revision edited at or before it. That holds whether or not
the policy has the step, so a control arm and the stack arm show one body. Other
pull requests keep today's body, a deviation apart from the stack context.

Per ghstack pull request that costs one GraphQL query for its edit history, plus
one per further 100 revisions; per other pull request, when the step covers GitHub
stacks, one for its stack. In a stack the step covers, it also costs:

- one aliased GraphQL query for the up to five pull requests above it: when each
  opened and closed, its last 100 commits, and a count of force-pushes of its
  head, and in a ghstack of its base and of retargets, after the cutoff;
- one REST compare per pull request kept, from its final `baseRefOid`, or in a
  GitHub stack the head then of the entry below, to its newest commit dated at or
  before the cutoff, capped at 2000 lines like the step.

Telling a pull request is not ghstack costs nothing more: the `gh pr view` the
metadata already makes reports its head branch. If that call fails under a policy
with the step, one GraphQL query finds out instead. One whose diff a gate declines
costs nothing: its canned verdict reads no context.

**Where CI degrades, the replay fails the row.** The step is `continue-on-error`,
and any fault in it quietly drops the whole context. Here only the step's own
exits write nothing and carry on: a pull request in no stack the step covers, or
not named in its own listing. Anything else removes whatever was written and
fails the row into the error count, where a rerun retries it: a GitHub error, a
head or base rewritten after the cutoff, more than 100 commits, or a body or head
that cannot be pinned to one revision then. A GitHub stack skips such an entry,
and the one above.
