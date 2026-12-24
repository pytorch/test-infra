#!/usr/bin/env python3

# mypy: disable-error-code="union-attr, call-arg, call-overload, var-annotated, return-value, import-untyped"

import enum
import json
import os
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, cast, Dict, Iterable, List, Optional, Tuple, Union
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


class IssueState(enum.Enum):
    OPEN = "open"
    CLOSED = "closed"
    ALL = "all"

    def __str__(self):
        return self.value


class GitCommit:
    commit_hash: str
    title: str
    body: str
    author: str
    author_date: datetime
    commit_date: Optional[datetime]
    pr_url: str

    def __init__(
        self,
        commit_hash: str,
        author: str,
        author_date: datetime,
        title: str,
        body: str,
        pr_url: str,
        commit_date: Optional[datetime] = None,
    ) -> None:
        self.commit_hash = commit_hash
        self.author = author
        self.author_date = author_date
        self.commit_date = commit_date
        self.title = title
        self.body = body
        self.pr_url = pr_url

    def __contains__(self, item: Any) -> bool:
        return item in self.body or item in self.title

    def is_issue_mentioned(self, issue_url: str) -> bool:
        if issue_url in self:
            return True
        if "/pull/" in issue_url:
            return False
        issue_hash = f"#{issue_url.split('issues/')[1]}"
        if "fixes" in self.title.lower() and issue_hash in self.title:
            return True
        return any(
            "fixes" in line.lower() and issue_hash in line
            for line in self.body.split("\n")
        )


def get_revert_revision(commit: GitCommit) -> Optional[str]:
    import re

    body_rc = re.search("Original Phabricator Diff: (D\\d+)", commit.body)

    if commit.title.startswith('Back out "') and body_rc is not None:
        return body_rc.group(1)

    rc = re.match("Revert (D\\d+):", commit.title)
    if rc is None:
        return None
    return rc.group(1)


def get_diff_revision(commit: GitCommit) -> Optional[str]:
    import re

    rc = re.search("\\s*Differential Revision: (D\\d+)", commit.body)
    if rc is None:
        return None
    return rc.group(1)


def get_ghf_revert_revision(commit: GitCommit) -> Optional[str]:
    import re

    rc = re.search("\\s*This reverts commit ([0-9a-f]+).", commit.body)
    if all(
        [
            commit.title.startswith("Revert"),
            commit.author
            == "PyTorch MergeBot <pytorchmergebot@users.noreply.github.com>",
            rc is not None,
        ]
    ):
        return rc.group(1)
    return None


def is_revert(commit: GitCommit) -> bool:
    return (
        get_revert_revision(commit) is not None
        or get_ghf_revert_revision(commit) is not None
    )


def parse_medium_format(lines: Union[str, List[str]]) -> GitCommit:
    """
    Expect commit message generated using `--format=medium --date=unix` format, i.e.:
        commit <sha1>
        Author: <author>
        Date:   <author date>

        <title line>

        <full commit message>

    """
    if isinstance(lines, str):
        lines = lines.split("\n")
    # TODO: Handle merge commits correctly
    if len(lines) > 1 and lines[1].startswith("Merge:"):
        del lines[1]
    assert len(lines) > 5
    assert lines[0].startswith("commit")
    assert lines[1].startswith("Author: ")
    assert lines[2].startswith("Date: ")
    assert len(lines[3]) == 0
    return GitCommit(
        commit_hash=lines[0].split()[1].strip(),
        author=lines[1].split(":", 1)[1].strip(),
        author_date=datetime.fromtimestamp(int(lines[2].split(":", 1)[1].strip())),
        title=lines[4].strip(),
        body="\n".join(lines[5:]),
    )


def parse_fuller_format(lines: Union[str, List[str]]) -> GitCommit:
    """
    Expect commit message generated using `--format=fuller --date=unix` format, i.e.:
        commit <sha1>
        Author:     <author>
        AuthorDate: <author date>
        Commit:     <committer>
        CommitDate: <committer date>

        <title line>

        <full commit message>

    """
    if isinstance(lines, str):
        lines = lines.split("\n")
    # TODO: Handle merge commits correctly
    if len(lines) > 1 and lines[1].startswith("Merge:"):
        del lines[1]
    assert len(lines) > 7
    assert lines[0].startswith("commit")
    assert lines[1].startswith("Author: ")
    assert lines[2].startswith("AuthorDate: ")
    assert lines[3].startswith("Commit: ")
    assert lines[4].startswith("CommitDate: ")
    assert len(lines[5]) == 0

    prUrl = ""
    for line in lines:
        if "Pull Request resolved:" in line:
            prUrl = line.split("Pull Request resolved:")[1].strip()
            break

    return GitCommit(
        commit_hash=lines[0].split()[1].strip(),
        author=lines[1].split(":", 1)[1].strip(),
        author_date=datetime.fromtimestamp(int(lines[2].split(":", 1)[1].strip())),
        commit_date=datetime.fromtimestamp(int(lines[4].split(":", 1)[1].strip())),
        title=lines[6].strip(),
        body="\n".join(lines[7:]),
        pr_url=prUrl,
    )


def _check_output(items: List[str], encoding="utf-8") -> str:
    from subprocess import check_output

    return check_output(items).decode(encoding)


def get_git_remotes(path: str) -> Dict[str, str]:
    keys = _check_output(["git", "-C", path, "remote"]).strip().split("\n")
    return {
        key: _check_output(["git", "-C", path, "remote", "get-url", key]).strip()
        for key in keys
    }


class GitRepo:
    def __init__(self, path, remote="upstream"):
        self.repo_dir = path
        self.remote = remote

    def _run_git_cmd(self, *args) -> str:
        return _check_output(["git", "-C", self.repo_dir] + list(args))

    def get_tags_for_commit(self, commit_hash: str) -> List[str]:
        """Get all tags that contain the given commit hash."""
        try:
            tags = self._run_git_cmd("tag", "--contains", commit_hash).strip()
            if tags:
                return [tag.strip() for tag in tags.split("\n")]
            return []
        except Exception:
            return []

    def _run_git_log(self, revision_range, additional_args=[]) -> List[GitCommit]:
        log = self._run_git_cmd(
            "log",
            "--format=fuller",
            "--date=unix",
            revision_range,
            *additional_args,
            "--",
            ".",
            *additional_args,
        )
        # An empty range has no commits: a release branch just cut from main has none
        # of its own, and splitting "" would hand parse_fuller_format an empty commit.
        if not log.strip():
            return []
        rc: List[GitCommit] = []
        cur_msg: List[str] = []
        for line in log.split("\n"):
            if line.startswith("commit"):
                if len(cur_msg) > 0:
                    rc.append(parse_fuller_format(cur_msg))
                    cur_msg = []
            cur_msg.append(line)
        if len(cur_msg) > 0:
            rc.append(parse_fuller_format(cur_msg))
        return rc

    def get_commit_list(self, from_ref, to_ref) -> List[GitCommit]:
        return self._run_git_log(f"{self.remote}/{from_ref}..{self.remote}/{to_ref}")

    def get_ghstack_orig_branches(self) -> List[str]:
        return [
            x.strip()
            for x in self._run_git_cmd(
                "branch", "--remotes", "--list", self.remote + "/gh/*/orig"
            )
            .strip()
            .split("\n")
        ]

    def ref_exists(self, ref: str) -> bool:
        """Whether the ref (a branch name, on this repo's remote) exists."""
        try:
            self._run_git_cmd(
                "rev-parse", "--verify", "--quiet", f"{self.remote}/{ref}"
            )
            return True
        except Exception:
            return False

    def tag_exists(self, tag: str) -> bool:
        """Whether the tag exists in this checkout."""
        try:
            self._run_git_cmd("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
            return True
        except Exception:
            return False

    def show_file(self, ref: str, path: str) -> Optional[str]:
        """The file at the ref (a branch name, on this repo's remote), or None."""
        try:
            return self._run_git_cmd("show", f"{self.remote}/{ref}:{path}")
        except Exception:
            return None

    def show_ref(self, ref) -> str:
        return self._run_git_cmd("show-ref", ref).split(" ")[0]

    def merge_base(self, ref1, ref2) -> str:
        return self._run_git_cmd("merge-base", ref1, ref2).strip()

    def rev_list(self, ref):
        return (
            self._run_git_cmd("rev-list", f"{self.remote}/main..{ref}").strip().split()
        )


def build_commit_dict(commits: List[GitCommit]) -> Dict[str, GitCommit]:
    rc = {}
    for commit in commits:
        assert commit.commit_hash not in rc
        rc[commit.commit_hash] = commit
    return rc


def fetch_json(
    url: str, params: Optional[Dict[str, Any]] = None
) -> List[Dict[str, Any]]:
    headers = {"Accept": "application/vnd.github.v3+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token is not None and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"token {token}"
    if params is not None and len(params) > 0:
        url += "?" + "&".join(f"{name}={val}" for name, val in params.items())
    try:
        with urlopen(Request(url, headers=headers)) as data:
            return json.load(data)
    except HTTPError as err:
        if err.code == 403 and all(
            key in err.headers for key in ["X-RateLimit-Limit", "X-RateLimit-Used"]
        ):
            print(
                f"Rate limit exceeded: {err.headers['X-RateLimit-Used']}/{err.headers['X-RateLimit-Limit']}"
            )
        raise


def fetch_multipage_json(
    url: str, params: Optional[Dict[str, Any]] = None
) -> List[Dict[str, Any]]:
    if params is None:
        params = {}
    assert "page" not in params
    page_idx, rc, prev_len, params = 1, [], -1, params.copy()
    while len(rc) > prev_len:
        prev_len = len(rc)
        params["page"] = page_idx
        page_idx += 1
        rc += fetch_json(url, params)
    return rc


def gh_get_milestones(
    org="pytorch", project="pytorch", state: IssueState = IssueState.OPEN
) -> List[Dict[str, Any]]:
    url = f"https://api.github.com/repos/{org}/{project}/milestones"
    return fetch_multipage_json(url, {"state": state})


def gh_get_milestone_issues(
    org: str, project: str, milestone_idx: int, state: IssueState = IssueState.OPEN
):
    url = f"https://api.github.com/repos/{org}/{project}/issues"
    return fetch_multipage_json(url, {"milestone": milestone_idx, "state": state})


# The merged pull requests that reference each issue of a milestone, as GitHub's
# cross-references record them: a PR whose title, body or a comment mentions the issue.
MILESTONE_ISSUE_PRS_QUERY = """
query($owner: String!, $name: String!, $milestone: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    milestone(number: $milestone) {
      issues(first: 50, after: $after, states: [OPEN, CLOSED]) {
        pageInfo { hasNextPage endCursor }
        nodes {
          number
          timelineItems(first: 100, itemTypes: [CROSS_REFERENCED_EVENT]) {
            nodes {
              ... on CrossReferencedEvent {
                source {
                  ... on PullRequest {
                    number merged baseRefName repository { nameWithOwner }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def gh_milestone_issue_prs_on_branch(
    org: str, project: str, milestone_idx: int, branch: str
) -> Dict[int, List[int]]:
    """
    For each issue of the milestone, the pull requests of the repo merged into the
    branch that reference it, for example {207185: [207578]}. A pick to the release branch often
    names the issue only in its PR body, which the squashed commit does not keep, so
    the commit messages alone miss it.

    GitHub's GraphQL API needs a token: without GITHUB_TOKEN, or if the query fails,
    this is {} and the milestone is scanned from the commit messages alone.
    """
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is not set: not looking for picks that reference issues")
        return {}
    prs: Dict[int, List[int]] = {}
    after = None
    try:
        while True:
            request = Request(
                "https://api.github.com/graphql",
                data=json.dumps(
                    {
                        "query": MILESTONE_ISSUE_PRS_QUERY,
                        "variables": {
                            "owner": org,
                            "name": project,
                            "milestone": milestone_idx,
                            "after": after,
                        },
                    }
                ).encode(),
                headers={"Authorization": f"bearer {token}"},
            )
            with urlopen(request) as data:
                response = json.load(data)
            if response.get("errors"):
                raise RuntimeError(response["errors"])
            issues = response["data"]["repository"]["milestone"]["issues"]
            for issue in issues["nodes"]:
                numbers = sorted(
                    {
                        source["number"]
                        for event in issue["timelineItems"]["nodes"]
                        if (source := event.get("source"))
                        and source.get("merged")
                        and source.get("baseRefName") == branch
                        # not a PR of another repo with a branch of the same name
                        and source.get("repository", {}).get("nameWithOwner")
                        == f"{org}/{project}"
                    }
                )
                if numbers:
                    prs[issue["number"]] = numbers
            if not issues["pageInfo"]["hasNextPage"]:
                return prs
            after = issues["pageInfo"]["endCursor"]
    except Exception as err:
        print(f"Could not look for picks that reference issues: {err}")
        return {}


def gh_get_ref_statuses(org: str, project: str, ref: str) -> Dict[str, Any]:
    url = f"https://api.github.com/repos/{org}/{project}/commits/{ref}/status"
    params = {"page": 1, "per_page": 100}
    nrc = rc = fetch_json(url, params)
    while "statuses" in nrc and len(nrc["statuses"]) == 100:
        params["page"] += 1
        nrc = fetch_json(url, params)
        if "statuses" in nrc:
            rc["statuses"] += nrc["statuses"]
    return rc


def get_issue_comments(org: str, project: str, issue_number: int):
    url = f"https://api.github.com/repos/{org}/{project}/issues/{issue_number}/comments"

    return fetch_multipage_json(url)


def extract_statuses_map(json: Dict[str, Any]):
    return {s["context"]: s["state"] for s in json["statuses"]}


class PeriodStats:
    commits: int
    reverts: int
    authors: int
    date: datetime

    def __init__(
        self, date: datetime, commits: int, reverts: int, authors: int
    ) -> None:
        self.date = date
        self.commits = commits
        self.reverts = reverts
        self.authors = authors


def get_monthly_stats(commits: List[GitCommit]) -> Iterable[PeriodStats]:
    y, m, total, reverts, authors = None, None, 0, 0, set()
    for commit in commits:
        commit_date = (
            commit.commit_date if commit.commit_date is not None else commit.author_date
        )
        if y != commit_date.year or m != commit_date.month:
            if y is not None:
                yield PeriodStats(datetime(y, m, 1), total, reverts, len(authors))
            y, m, total, reverts, authors = (
                commit_date.year,
                commit_date.month,
                0,
                0,
                set(),
            )
        if is_revert(commit):
            reverts += 1
        total += 1
        authors.add(commit.author)


def print_monthly_stats(commits: List[GitCommit]) -> None:
    stats = list(get_monthly_stats(commits))
    for idx, stat in enumerate(stats):
        y = stat.date.year
        m = stat.date.month
        total, reverts, authors = stat.commits, stat.reverts, stat.authors
        reverts_ratio = 100.0 * reverts / total
        if idx + 1 < len(stats):
            commits_growth = 100.0 * (stat.commits / stats[idx + 1].commits - 1)
        else:
            commits_growth = float("nan")
        print(
            f"{y}-{m:02d}: commits {total} ({commits_growth:+.1f}%)  reverts {reverts} ({reverts_ratio:.1f}%) authors {authors}"
        )


def print_reverts(commits: List[GitCommit]) -> None:
    for commit in commits:
        if not is_revert(commit):
            continue
        print(f"{commit.commit_date} {commit.title} {commit.commit_hash} {commit.body}")


def analyze_reverts(commits: List[GitCommit]):
    for idx, commit in enumerate(commits):
        revert_id = get_revert_revision(commit)
        if revert_id is None:
            continue
        orig_commit = None
        for i in range(1, 100):
            orig_commit = commits[idx + i]
            if get_diff_revision(orig_commit) == revert_id:
                break
        if orig_commit is None:
            print(f"Failed to find original commit for {commit.title}")
            continue
        print(
            f"{commit.commit_hash} is a revert of {orig_commit.commit_hash}: {orig_commit.title}"
        )
        revert_statuses = gh_get_ref_statuses("pytorch", "pytorch", commit.commit_hash)
        orig_statuses = gh_get_ref_statuses(
            "pytorch", "pytorch", orig_commit.commit_hash
        )
        orig_sm = extract_statuses_map(orig_statuses)
        revert_sm = extract_statuses_map(revert_statuses)
        for k in revert_sm.keys():
            if k not in orig_sm:
                continue
            if orig_sm[k] != revert_sm[k]:
                print(f"{k} {orig_sm[k]}->{revert_sm[k]}")


def print_contributor_stats(commits, delta: Optional[timedelta] = None) -> None:
    authors: Dict[str, int] = {}
    now = datetime.now()
    # Default delta is one non-leap year
    if delta is None:
        delta = timedelta(days=365)
    for commit in commits:
        date, author = commit.commit_date, commit.author
        if now - date > delta:
            break
        if author not in authors:
            authors[author] = 0
        authors[author] += 1

    print(
        f"{len(authors)} contributors made {sum(authors.values())} commits in last {delta.days} days"
    )
    for count, author in sorted(
        ((commit, author) for author, commit in authors.items()), reverse=True
    ):
        print(f"{author}: {count}")


# Issues of a milestone that are not work to land and are left open until the release is out:
# an [RFC], the release tracker ("[v.2.15.0] Release Tracker") and the validation issue
# ("Release 2.15 validations checklist and cherry-picks"). The milestone checks ignore them.
IGNORED_MILESTONE_ISSUE = re.compile(
    r"^\s*\[RFC\]|release tracker|^release \S+ validations", re.IGNORECASE
)


def milestone_issue_statuses(
    repo: GitRepo, branch: str, orig_branch: str, milestone_idx: int
) -> List[Dict[str, Any]]:
    """
    The status of every issue and PR in a milestone, as {"issue": <GitHub issue>,
    "outstanding": bool, "reason": str, "fixed_by": [PR numbers]}. The reasons:

    - feature_request: labelled release-feature-request, not counted
    - ignored_issue: an issue (not a PR) that is an [RFC], the release tracker or the
      validation issue (IGNORED_MILESTONE_ISSUE), open or not, not counted
    - open_fixed_on_release_branch: still open, but a PR merged into the release
      branch references it (fixed_by), so it is probably fixed and needs closing;
      still counted, since a PR can mention an issue without fixing it
    - open: still open
    - closed_before_cut: closed, and the release branch is not cut yet (so there is
      nothing to pick)
    - landed_before_cut: closed, and not mentioned by a commit on main after the cut
    - on_release_branch: closed, landed on main after the cut, and picked: a commit
      on the release branch mentions it, or a PR merged into the release branch
      references it (fixed_by)
    - not_on_release_branch: closed, landed on main after the cut, and not picked

    fixed_by is the PRs merged into the release branch that reference the issue
    (gh_milestone_issue_prs_on_branch), looked up once the branch is cut.
    """
    branch_cut = repo.ref_exists(branch)
    main_commits: Dict[str, GitCommit] = {}
    release_commits: Dict[str, GitCommit] = {}
    if branch_cut:

        def get_commits_dict(x, y):
            return build_commit_dict(repo.get_commit_list(x, y))

        main_commits = get_commits_dict(orig_branch, "main")
        release_commits = get_commits_dict(orig_branch, branch)
    print(f"len(main_commits)={len(main_commits)}")
    print(f"len(release_commits)={len(release_commits)}")
    prs_on_branch = (
        gh_milestone_issue_prs_on_branch("pytorch", "pytorch", milestone_idx, branch)
        if branch_cut
        else {}
    )
    statuses = []
    for issue in gh_get_milestone_issues(
        "pytorch", "pytorch", milestone_idx, IssueState.ALL
    ):
        labels = [label["name"] for label in issue.get("labels", [])]
        issue_url, state = issue["html_url"], issue["state"]
        fixed_by = prs_on_branch.get(issue["number"], [])
        if "release-feature-request" in labels:
            outstanding, reason = False, "feature_request"
        elif "pull_request" not in issue and IGNORED_MILESTONE_ISSUE.search(
            issue["title"]
        ):
            outstanding, reason = False, "ignored_issue"
        elif state != "closed" and fixed_by:
            outstanding, reason = True, "open_fixed_on_release_branch"
        elif state != "closed":
            outstanding, reason = True, "open"
        elif not branch_cut:
            outstanding, reason = False, "closed_before_cut"
        elif not any(
            commit.is_issue_mentioned(issue_url) for commit in main_commits.values()
        ):
            # not mentioned after the cut, so it must be present in the release branch
            outstanding, reason = False, "landed_before_cut"
        elif fixed_by or any(
            commit.is_issue_mentioned(issue_url) for commit in release_commits.values()
        ):
            # mentioned in the release branch, so it was picked already
            outstanding, reason = False, "on_release_branch"
        else:
            outstanding, reason = True, "not_on_release_branch"
        statuses.append(
            {
                "issue": issue,
                "outstanding": outstanding,
                "reason": reason,
                "fixed_by": fixed_by,
            }
        )
    return statuses


def commits_missing_in_branch(
    repo: GitRepo, branch: str, orig_branch: str, milestone_idx: int
) -> None:
    statuses = milestone_issue_statuses(repo, branch, orig_branch, milestone_idx)
    print("URL;Title;Status")
    for status in statuses:
        if status["outstanding"]:
            issue = status["issue"]
            print(f"{issue['html_url']} ;{issue['title']};{issue['state']}")


def milestone_step_rows(
    release: str,
    branch: str,
    milestone_idx: int,
    steps: List[Dict[str, Any]],
    statuses: List[Dict[str, Any]],
    branch_cut: bool,
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
    released: bool = False,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows for one scan of a release's milestone: one per release
    portal step that checks milestone_outstanding_items, done when the milestone has at
    most the step's max_outstanding outstanding items. The outstanding items, and the
    count of every issue by reason, are in `details`.

    Once the release is out (its v<version> tag exists) the steps are done whatever is left
    in the milestone: nothing outstanding can block a release that has shipped, and the
    milestone of a shipped release is often left open. The evidence still lists the items.
    """
    outstanding = [status for status in statuses if status["outstanding"]]
    by_reason: Dict[str, int] = {}
    for status in statuses:
        by_reason[status["reason"]] = by_reason.get(status["reason"], 0) + 1
    milestone_url = f"https://github.com/pytorch/pytorch/milestone/{milestone_idx}"
    if outstanding:
        numbers = ", ".join(f"#{status['issue']['number']}" for status in outstanding)
        evidence = f"{len(outstanding)} outstanding in milestone {release}: {numbers}"
        if released:
            evidence = f"Release tag v{release} exists, so the step is done; {evidence}"
    else:
        evidence = f"No outstanding items in milestone {release}"
    details = json.dumps(
        {
            "milestone": milestone_idx,
            "branch": branch,
            "branch_cut": branch_cut,
            "released": released,
            "issues": len(statuses),
            "by_reason": by_reason,
            "outstanding": [
                {
                    "number": status["issue"]["number"],
                    "kind": (
                        "pull_request" if "pull_request" in status["issue"] else "issue"
                    ),
                    "title": status["issue"]["title"],
                    "url": status["issue"]["html_url"],
                    "state": status["issue"]["state"],
                    "reason": status["reason"],
                    "fixed_by": status.get("fixed_by", []),
                }
                for status in outstanding
            ],
        }
    )
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": (
                "done"
                if released or len(outstanding) <= step["check"]["max_outstanding"]
                else "in_progress"
            ),
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": milestone_url,
            "check_type": "milestone_outstanding_items",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": details,
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


def milestone_pr_step_rows(
    release: str,
    branch: str,
    milestone_idx: int,
    steps: List[Dict[str, Any]],
    statuses: List[Dict[str, Any]],
    branch_cut: bool,
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
    released: bool = False,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows for one scan of the pull requests of a release's milestone:
    one per release portal step that checks milestone_prs_on_branch, done when every closed
    PR of the milestone that landed on main after the branch cut is on the release branch
    (milestone_issue_statuses: not_on_release_branch is the one that is missing).

    Only the PRs count. The open issues of the milestone (an [RFC], the release tracker, the
    validation issue) are not looked at: they are what milestone_outstanding_items is for, and
    they are listed in `details`. Before the cut there is nothing to pick, so the step is todo.
    Once the release is out (its v<version> tag exists) the step is done whatever is missing,
    and the evidence still lists the PRs.
    """
    prs = [status for status in statuses if "pull_request" in status["issue"]]
    missing = [status for status in prs if status["reason"] == "not_on_release_branch"]
    by_reason: Dict[str, int] = {}
    for status in prs:
        by_reason[status["reason"]] = by_reason.get(status["reason"], 0) + 1
    closed = sum(1 for status in prs if status["issue"]["state"] == "closed")
    if missing:
        numbers = ", ".join(f"#{status['issue']['number']}" for status in missing)
        evidence = f"{len(missing)} closed PR(s) of milestone {release} not on {branch}: {numbers}"
        if released:
            evidence = f"Release tag v{release} exists, so the step is done; {evidence}"
    elif not branch_cut and not released:
        evidence = (
            f"{branch} is not cut yet: no closed PR of milestone {release} to check"
        )
    else:
        evidence = f"All {closed} closed PR(s) of milestone {release} are on {branch}"
    if released or (branch_cut and not missing):
        status_value = "done"
    elif branch_cut:
        status_value = "in_progress"
    else:
        status_value = "todo"
    details = json.dumps(
        {
            "milestone": milestone_idx,
            "branch": branch,
            "branch_cut": branch_cut,
            "released": released,
            "pull_requests": len(prs),
            "closed_pull_requests": closed,
            "by_reason": by_reason,
            "missing": [
                {
                    "number": status["issue"]["number"],
                    "title": status["issue"]["title"],
                    "url": status["issue"]["html_url"],
                }
                for status in missing
            ],
            # not looked at: the open issues (an [RFC], the tracker, the validation issue)
            "open_issues_not_checked": [
                {
                    "number": status["issue"]["number"],
                    "title": status["issue"]["title"],
                    "url": status["issue"]["html_url"],
                }
                for status in statuses
                if "pull_request" not in status["issue"]
                and status["issue"]["state"] == "open"
            ],
        }
    )
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": status_value,
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": f"https://github.com/pytorch/pytorch/milestone/{milestone_idx}?closed=1",
            "check_type": "milestone_prs_on_branch",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": details,
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


def insert_clickhouse_rows(table: str, rows: List[Dict[str, Any]]) -> None:
    """Append rows to a ClickHouse table over its HTTP interface (JSONEachRow)."""
    from urllib.parse import quote

    endpoint = os.environ["CLICKHOUSE_ENDPOINT"].rstrip("/")
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    query = quote(f"INSERT INTO {table} FORMAT JSONEachRow")
    request = Request(
        f"{endpoint}/?query={query}",
        data="\n".join(json.dumps(row) for row in rows).encode(),
        headers={
            "X-ClickHouse-User": os.environ["CLICKHOUSE_USERNAME"],
            "X-ClickHouse-Key": os.environ["CLICKHOUSE_PASSWORD"],
        },
    )
    try:
        with urlopen(request):
            pass
    except HTTPError as err:
        print(f"ClickHouse insert into {table} failed: {err.read().decode()[:500]}")
        raise


RC_NAME = re.compile(r"rc(\d+)")


def release_step_events(release: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    The latest status, check type and details for each (step, rc) of a release.
    Read all three values from the same row of misc.release_event.
    """
    from urllib.parse import urlencode

    endpoint = os.environ["CLICKHOUSE_ENDPOINT"].rstrip("/")
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    query = """SELECT step_id, rc, latest.1 AS status, latest.2 AS check_type, latest.3 AS details
FROM (
    SELECT step_id, rc, argMax((toString(status), check_type, details), observed_at) AS latest
    FROM misc.release_event
    WHERE release = {release:String}
    GROUP BY step_id, rc
)
FORMAT JSONEachRow"""
    request = Request(
        f"{endpoint}/?{urlencode({'query': query, 'param_release': release})}",
        headers={
            "X-ClickHouse-User": os.environ["CLICKHOUSE_USERNAME"],
            "X-ClickHouse-Key": os.environ["CLICKHOUSE_PASSWORD"],
        },
    )
    with urlopen(request, timeout=30) as response:
        rows = [json.loads(line) for line in response if line.strip()]
    return {(row["step_id"], row["rc"]): row for row in rows}


def release_step_states(release: str) -> Dict[Tuple[str, str], str]:
    """The current portal status of each (step, rc) of a release."""
    return {key: event["status"] for key, event in release_step_events(release).items()}


def release_outcome(
    config: Dict[str, Any], states: Dict[Tuple[str, str], str]
) -> Optional[str]:
    """
    Whether the release portal shows the release as over, as torchci/lib/api/releases/
    board.ts decides it: "Cancelled" once a cancels_release step is done; "Released" once
    the step that checks the v{version} tag is done and so is every step of the release
    day and after (the tag step's phase and the later ones), except those whose window
    closes at GA; "Done" once every step is done. Steps that are informational do not
    count, and an rc_scoped step is checked at the newest RC. None while it is not over.
    """
    numbered = [
        (int(match[1]), rc) for (_, rc) in states if (match := RC_NAME.fullmatch(rc))
    ]
    newest_rc = max(numbered)[1] if numbered else ""

    def done(step: Dict[str, Any]) -> bool:
        rc = newest_rc if step.get("rc_scoped") else ""
        return states.get((step["id"], rc)) == "done"

    steps = config["steps"]
    if any(step.get("cancels_release") and done(step) for step in steps):
        return "Cancelled"
    counted = [step for step in steps if not step.get("informational")]
    tag_step = next(
        (
            step
            for step in counted
            if step["check"]["type"] == "github_ref_exists"
            and step["check"].get("kind") == "tag"
            and step["check"].get("ref") == "v{version}"
            and done(step)
        ),
        None,
    )
    if tag_step is not None:
        phases = [phase["id"] for phase in config.get("phases") or []]
        if tag_step.get("phase") in phases:
            release_day = set(phases[phases.index(tag_step["phase"]) :])
        else:  # no phase order: every step counts
            release_day = {step.get("phase") for step in counted}
        if all(
            done(step)
            for step in counted
            if step.get("phase") in release_day
            and (step.get("window") or {}).get("closes") != "ga"
        ):
            return "Released"
    if counted and all(done(step) for step in counted):
        return "Done"
    return None


def pending_post_tag_information_steps(
    config: Dict[str, Any], states: Dict[Tuple[str, str], str]
) -> List[str]:
    """Informational post-tag steps that still need an observation."""
    return [
        step["id"]
        for step in config["steps"]
        if step.get("informational")
        and step["check"].get("after_release_tag")
        and states.get((step["id"], "")) != "done"
    ]


def finished_releases(releases: Iterable[str]) -> Dict[str, str]:
    """
    The releases the release portal shows as over (release_outcome), which the daily
    collectors no longer scan. Without ClickHouse credentials (a local dry run) or when
    the state cannot be read, a release is not treated as over: it is scanned as before.
    """
    if not os.environ.get("CLICKHOUSE_ENDPOINT"):
        return {}
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from torchci.release_portal_config import load_resolved, RELEASES_DIR

    finished = {}
    for release in dict.fromkeys(releases):
        if not (RELEASES_DIR / f"{release}.yml").exists():
            continue
        try:
            config = load_resolved(release)
            states = release_step_states(release)
            outcome = release_outcome(config, states)
        except Exception as err:
            print(
                f"::warning::{release}: cannot read its release portal state "
                f"({err!r}), so it is scanned"
            )
            continue
        pending = pending_post_tag_information_steps(config, states)
        if outcome and outcome != "Cancelled" and pending:
            print(
                f"{release} is {outcome} on the release portal, but its post-tag "
                f"informational step(s) {', '.join(pending)} still need observation: scanned"
            )
            continue
        if outcome:
            print(f"{release} is {outcome} on the release portal: not scanned")
            finished[release] = outcome
    return finished


def workflow_run_info() -> Tuple[str, str]:
    """The id and URL of the GitHub Actions run this is part of ("" when it is not one)."""
    run_id = f"{os.environ.get('GITHUB_RUN_ID', '')}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
    run_url = ""
    if "GITHUB_RUN_ID" in os.environ:
        run_url = (
            f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
            f"{os.environ.get('GITHUB_REPOSITORY', 'pytorch/test-infra')}"
            f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        )
    return run_id, run_url


STATUS_LABELS = {"done": "✅ done", "in_progress": "🟡 in progress", "todo": "⚪ todo"}


def _markdown_cell(text: str) -> str:
    """Text for a table cell: one line, the pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def write_step_summary(
    title: str,
    rows: List[Dict[str, Any]],
    written: bool,
    extra: Optional[List[str]] = None,
) -> None:
    """
    Append the state of the portal steps of one scan to the job summary of the GitHub Actions
    run ($GITHUB_STEP_SUMMARY; nothing outside of one): a table with the release, the step,
    its status and its evidence (linked), then `extra` lines. `written` says whether the rows
    went to misc.release_event or the run only showed them (a pull request).
    """
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path or not rows:
        return
    lines = [
        f"## {title}",
        "",
        "| Release | Step | Status | Evidence |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        text = (
            _markdown_cell(row["evidence_text"]).replace("[", "\\[").replace("]", "\\]")
        )
        evidence = f"[{text}]({row['evidence_url']})" if row["evidence_url"] else text
        status = STATUS_LABELS.get(row["status"], row["status"])
        lines.append(f"| {row['release']} | {row['step_id']} | {status} | {evidence} |")
    lines += [
        "",
        (
            "Recorded in `misc.release_event`."
            if written
            else "Not recorded in `misc.release_event` (this run does not write)."
        ),
    ]
    if extra:
        lines += ["", *extra]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n\n")


def _fixed_by_note(status: Dict[str, Any]) -> str:
    """ "; fixed by #N" for an issue a PR merged into the release branch references."""
    prs = status.get("fixed_by") or []
    return f"; fixed by {', '.join(f'#{n}' for n in prs)}" if prs else ""


def record_milestone_steps(
    repo: GitRepo,
    release: str,
    config: Dict[str, Any],
    milestone_idx: int,
    write: bool,
) -> None:
    """
    Scan the release's milestone and print every issue with its reason and the state of
    each release portal step that checks the milestone. With write, record those rows in
    misc.release_event.
    """
    branch = config["branch"]
    milestone_steps = [
        step
        for step in config["steps"]
        if step["check"]["type"] == "milestone_outstanding_items"
    ]
    pr_steps = [
        step
        for step in config["steps"]
        if step["check"]["type"] == "milestone_prs_on_branch"
    ]
    statuses = milestone_issue_statuses(repo, branch, f"orig/{branch}", milestone_idx)
    run_id, run_url = workflow_run_info()
    branch_cut, released = repo.ref_exists(branch), repo.tag_exists(f"v{release}")
    # both kinds of step read the same scan of the milestone
    rows = [
        row
        for make_rows, kind_steps in (
            (milestone_step_rows, milestone_steps),
            (milestone_pr_step_rows, pr_steps),
        )
        for row in make_rows(
            release,
            branch,
            milestone_idx,
            kind_steps,
            statuses,
            branch_cut,
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            datetime.now(timezone.utc),
            released,
        )
    ]
    outstanding = [status for status in statuses if status["outstanding"]]
    print(
        f"{release}: milestone {milestone_idx}, {len(statuses)} issues, "
        f"{len(outstanding)} outstanding"
    )
    for status in statuses:
        issue = status["issue"]
        print(
            f"{issue['html_url']} ;{issue['title']};{issue['state']};{status['reason']}"
            f"{_fixed_by_note(status)}"
        )
    for row in rows:
        print(f"step {row['step_id']}: {row['status']}: {row['evidence_text']}")
    if write:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    write_step_summary(
        f"{release}: milestone steps",
        rows,
        write,
        [
            f"- [#{status['issue']['number']}]({status['issue']['html_url']}) "
            f"{_markdown_cell(status['issue']['title'])} ({status['reason']})"
            f"{_fixed_by_note(status)}"
            for status in outstanding
        ],
    )


def release_in_preparation(repo: GitRepo, ref: str) -> Optional[str]:
    """
    The release the branch is preparing, from its version.txt: main is 2.16.0a0, so 2.16.0.
    A release branch keeps its a0 version after the release (release/2.15 is 2.15.0a0), so
    the version is bumped past every patch that is already tagged: release/2.15 is 2.15.1
    once v2.15.0 exists, and 2.15.2 once v2.15.1 does.
    """
    text = repo.show_file(ref, "version.txt")
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", text.strip()) if text else None
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    while repo.tag_exists(f"v{major}.{minor}.{patch}"):
        patch += 1
    return f"{major}.{minor}.{patch}"


def releases_in_flight(
    repo: GitRepo, open_milestones: Iterable[str], release_lines: int = 3
) -> List[str]:
    """
    The releases in flight, newest first: for main and each of the latest release
    branches, the release it is preparing (release_in_preparation) when its milestone is
    still open. 2.16.0 before its branch is cut and 2.15.1 once 2.15.0 has shipped are
    both in flight, and so is a release that is being prepared on its branch.
    """
    text = repo.show_file("main", "version.txt")
    match = re.match(r"(\d+)\.(\d+)\.", text.strip()) if text else None
    if not match:
        return []
    major, minor = int(match.group(1)), int(match.group(2))
    open_titles = set(open_milestones)
    releases: List[str] = []
    for back in range(release_lines):
        if minor - back < 0:
            break
        ref = "main" if back == 0 else f"release/{major}.{minor - back}"
        release = release_in_preparation(repo, ref)
        if release and release in open_titles and release not in releases:
            releases.append(release)
    return releases


def releases_just_shipped(
    repo: GitRepo, open_milestones: Iterable[str], release_lines: int = 3
) -> List[str]:
    """
    The releases of the latest release lines that have shipped (their v<version> tag
    exists) but whose milestone is still open, newest first. They are scanned once more so
    that their milestone steps are recorded as done (milestone_step_rows, released) instead
    of staying at what the last scan before the release found; closing the milestone ends it.
    """
    text = repo.show_file("main", "version.txt")
    match = re.match(r"(\d+)\.(\d+)\.", text.strip()) if text else None
    if not match:
        return []
    major, minor = int(match.group(1)), int(match.group(2))
    open_titles = set(open_milestones)
    releases: List[str] = []
    for back in range(release_lines):
        if minor - back < 0:
            break
        ref = "main" if back == 0 else f"release/{major}.{minor - back}"
        prepared = release_in_preparation(repo, ref)
        if not prepared:
            continue
        line, next_patch = prepared.rsplit(".", 1)
        for patch in range(int(next_patch) - 1, -1, -1):
            release = f"{line}.{patch}"
            if release in open_titles and release not in releases:
                releases.append(release)
    return releases


def recently_shipped_releases(repo: GitRepo, release_lines: int = 3) -> List[str]:
    """The latest tagged release on each of the newest release branches."""
    text = repo.show_file("main", "version.txt")
    match = re.match(r"(\d+)\.(\d+)\.", text.strip()) if text else None
    if not match:
        return []
    major, minor = (int(part) for part in match.groups())
    releases = []
    for back in range(1, release_lines + 1):
        if minor - back < 0:
            break
        release = release_in_preparation(repo, f"release/{major}.{minor - back}")
        if not release:
            continue
        line, next_patch = release.rsplit(".", 1)
        patch = int(next_patch) - 1
        latest = f"{line}.{patch}"
        if patch >= 0 and repo.tag_exists(f"v{latest}"):
            releases.append(latest)
    return releases


def analyze_releases_in_flight(repo: GitRepo, write: bool) -> bool:
    """
    For each release in flight that has a release portal config file: list the reverts
    missing from its release branch (from the branch cut until the release) and scan its
    milestone, recording the state of the steps that check them. One scan failing does not
    hide another, nor another release's. Returns whether every scan succeeded.
    """
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from torchci.release_portal_config import load_resolved, RELEASES_DIR

    milestones = gh_get_milestones()
    open_milestones = [m.get("title", "") for m in milestones]
    releases = releases_in_flight(repo, open_milestones)
    print(f"Releases in flight: {', '.join(releases) if releases else 'none'}")
    shipped = releases_just_shipped(repo, open_milestones)
    print(f"Shipped, milestone still open: {', '.join(shipped) if shipped else 'none'}")
    releases += [release for release in shipped if release not in releases]
    recently_shipped = recently_shipped_releases(repo)
    print(
        "Latest shipped releases: "
        f"{', '.join(recently_shipped) if recently_shipped else 'none'}"
    )
    finished = finished_releases(releases + recently_shipped)
    releases = [release for release in releases if release not in finished]
    recently_shipped = [
        release for release in recently_shipped if release not in finished
    ]
    ok = True
    for release in releases:
        print(f"::group::{release}")
        try:
            if not (RELEASES_DIR / f"{release}.yml").exists():
                print(
                    f"::warning::{release} is in flight but has no "
                    f"release/portal/config/releases/{release}.yml: skipped"
                )
                continue
            config = load_resolved(release)
            milestone_idx = next(
                int(m["number"]) for m in milestones if m.get("title") == release
            )
            scans = []
            # The reverts matter from the branch cut until the release: the release's step
            # has the same window (opens: branch_cut, closes: ga).
            if repo.ref_exists(config["branch"]) and not repo.tag_exists(f"v{release}"):
                scans.append(lambda: record_revert_steps(repo, release, config, write))
            # The release-only changes PR is opened right after the cut. A release that has
            # shipped is scanned too (its milestone is open): the step is done once the PR
            # is merged, and a release that skipped the scans before is filled in.
            if repo.ref_exists(config["branch"]):
                scans.append(
                    lambda: record_release_only_changes_steps(release, config, write)
                )
                # The PRs that test the RC elsewhere (the tutorials PR, opened at the
                # cut) and that move it to the release (the tutorials stable binaries
                # PR, after it ships); each step is done once its PR is merged, or with
                # done_when green, once the PR is ready to land.
                scans.append(
                    lambda: record_release_test_pr_steps(release, config, write)
                )
            scans.append(
                lambda: record_milestone_steps(
                    repo, release, config, milestone_idx, write
                )
            )
            scans.append(lambda: record_github_steps(release, config, write))
            for scan in scans:
                try:
                    scan()
                except Exception as err:
                    print(f"::error::{release}: {err!r}")
                    traceback.print_exc(file=sys.stdout)
                    ok = False
        except Exception as err:
            print(f"::error::{release}: {err!r}")
            traceback.print_exc(file=sys.stdout)
            ok = False
        finally:
            print("::endgroup::")
    for release in recently_shipped:
        if release in releases:
            continue
        print(f"::group::{release}: GitHub steps")
        try:
            if not (RELEASES_DIR / f"{release}.yml").exists():
                print(
                    f"::warning::{release} has no "
                    f"release/portal/config/releases/{release}.yml: skipped"
                )
                continue
            record_github_steps(
                release, load_resolved(release), write, SHIPPED_GITHUB_STEP_CHECK_TYPES
            )
        except Exception as err:
            print(f"::error::{release}: {err!r}")
            traceback.print_exc(file=sys.stdout)
            ok = False
        finally:
            print("::endgroup::")
    return ok


def commits_missing_in_release(
    repo: GitRepo,
    branch: str,
    orig_branch: str,
    minor_release: str,
    milestone_idx: int,
    cut_off_date: datetime,
    issue_num: int,
) -> None:
    def get_commits_dict(x, y):
        return build_commit_dict(repo.get_commit_list(x, y))

    main_commits = get_commits_dict(minor_release, "main")
    prev_release_commits = get_commits_dict(orig_branch, branch)
    current_issue_comments = get_issue_comments(
        "pytorch", "pytorch", issue_num
    )  # issue comments for the release tracker as cherry picks
    print(f"len(main_commits)={len(main_commits)}")
    print(f"len(prev_release_commits)={len(prev_release_commits)}")
    print(f"len(current_issue_comments)={len(current_issue_comments)}")
    print(f"issue_num: {issue_num}, len(issue_comments)={len(current_issue_comments)}")
    print("URL;Title;Status")

    # Iterate over the previous release branch to find potentially missing cherry picks in the current issue.
    for commit in prev_release_commits.values():
        not_cherry_picked_in_current_issue = any(
            commit.pr_url not in issue_comment["body"]
            for issue_comment in current_issue_comments
        )
        for main_commit in main_commits.values():
            if main_commit.pr_url == commit.pr_url:
                mentioned_after_cut_off_date = cut_off_date < main_commit.commit_date
                if not_cherry_picked_in_current_issue and mentioned_after_cut_off_date:
                    # Commits that are release only, which exist in previous release branch and not in main.
                    print(f"{commit.pr_url};{commit.title};{commit.commit_date}")
                break


def analyze_stacks(repo: GitRepo) -> None:
    from tqdm.contrib.concurrent import thread_map

    branches = repo.get_ghstack_orig_branches()
    stacks_by_author: Dict[str, List[int]] = {}
    for branch, rv_commits in thread_map(
        lambda x: (x, repo.rev_list(x)), branches, max_workers=10
    ):
        author = branch.split("/")[2]
        if author not in stacks_by_author:
            stacks_by_author[author] = []
        stacks_by_author[author].append(len(rv_commits))
    for author, slen in sorted(
        stacks_by_author.items(), key=lambda x: len(x[1]), reverse=True
    ):
        if len(slen) == 1:
            print(f"{author} has 1 stack of depth {slen[0]}")
            continue
        print(
            f"{author} has {len(slen)} stacks max depth is {max(slen)} avg depth is {sum(slen) / len(slen):.2f} mean is {slen[len(slen) // 2]}"
        )


def extract_commit_hash_from_revert(text):
    """
    Extract commit hash from a revert commit message.

    Args:
        text (str): The revert commit message

    Returns:
        str or None: The extracted commit hash, or None if not found
    """
    # Pattern to match "This reverts commit <hash>."
    pattern = r"This reverts commit ([0-9a-f]+)\."

    match = re.search(pattern, text)
    if match:
        return match.group(1)
    return None


RC_TAG_PATTERN = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+-rc[0-9]+$")


def find_missing_reverts(repo: GitRepo, branch: str) -> Dict[str, Any]:
    """
    The reverts applied to main but not to the branch: these may need to be cherry-picked
    to the release branch. {"main_only": commits on main not on the branch, "branch_only":
    commits on the branch not on main, "reverts": [...]}, each revert with its `status`:

    - cherry_picked: the reverted commit was cherry-picked to the branch
    - in_release_candidate: the reverted commit is in a release candidate, so it may be
      on the branch and the revert is needed (the ones to act on)
    - not_needed: the reverted commit does not appear to be on the branch
    """
    # Get commits from main that are not in the specified branch
    main_only_commits = build_commit_dict(repo.get_commit_list(branch, "main"))

    # Get commits from the specified branch that are not in main
    branch_only_commits = build_commit_dict(repo.get_commit_list("main", branch))
    branch_only_reverts = set()
    for commit_hash, commit in branch_only_commits.items():
        revert_hash = extract_commit_hash_from_revert(commit.body)
        if revert_hash != None:
            branch_only_reverts.add(revert_hash)
        if is_revert(commit):
            branch_only_reverts.add(commit_hash)

    reverts = []
    for commit in main_only_commits.values():
        if not is_revert(commit):
            continue
        # Try to identify what was reverted
        revert_revision = get_revert_revision(commit)
        ghf_revert_revision = get_ghf_revert_revision(commit)
        rc_tags: List[str] = []
        if ghf_revert_revision:
            # Tags matching v[0-9]+.[0-9]+.[0-9]+-rc[0-9]+ for the reverted commit
            rc_tags = [
                tag
                for tag in repo.get_tags_for_commit(ghf_revert_revision)
                if RC_TAG_PATTERN.match(tag)
            ]
        if ghf_revert_revision and ghf_revert_revision in branch_only_reverts:
            status = "cherry_picked"
        elif rc_tags:
            status = "in_release_candidate"
        else:
            status = "not_needed"
        reverts.append(
            {
                "commit": commit,
                "phabricator_revision": revert_revision,
                "reverted_commit": ghf_revert_revision,
                "rc_tags": rc_tags,
                "status": status,
            }
        )
    return {
        "main_only": len(main_only_commits),
        "branch_only": len(branch_only_commits),
        "reverts": reverts,
    }


def print_missing_reverts(branch: str, found: Dict[str, Any]) -> None:
    print(f"Analyzing reverts in main branch not present in {branch} branch")
    print(f"Total commits in main but not in {branch}: {found['main_only']}")
    print(f"Total commits in {branch} but not in main: {found['branch_only']}")
    print()

    reverts = found["reverts"]
    if not reverts:
        print(f"No reverts found in main branch that are missing from {branch} branch.")
        return

    print(
        f"Found {len(reverts)} revert(s) in main branch not present in {branch} branch:"
    )
    print("=" * 80)

    for revert in reverts:
        commit = revert["commit"]
        if revert["phabricator_revision"]:
            print(f"Reverted Phabricator Diff: {revert['phabricator_revision']}")
        elif revert["reverted_commit"]:
            print(f"Reverted GitHub Commit: {revert['reverted_commit']}")

        if revert["rc_tags"]:
            print(
                f"🏷️  Tags matching v[0-9]+.[0-9]+.[0-9]+-rc[0-9]+ for commit {revert['reverted_commit']}:"
            )
            for tag in revert["rc_tags"]:
                print(f"   - {tag}")

        if revert["status"] == "cherry_picked":
            print(
                f"✅  DETECTED: The reverted commit {revert['reverted_commit']} was cherry-picked to {branch}"
            )

        print(f"Commit Hash: {commit.commit_hash}")
        print(f"Author: {commit.author}")
        print(f"Date: {commit.commit_date or commit.author_date}")
        print(f"Title: {commit.title}")
        if commit.pr_url:
            print(f"PR URL: {commit.pr_url}")

        if revert["status"] == "cherry_picked":
            pass  # Already printed the detected message
        elif revert["status"] == "in_release_candidate":
            print(
                f"🔴  WARNING: This is possibly a revert of a commit that was included in a release candidate. The reverted commit may be present in {branch}."
            )
        else:
            print(
                f"🟢  STATUS: The reverted commit does not appear to be in {branch}, so this revert may not be needed."
            )

        print(
            f"Body Preview: {commit.body[:200]}{'...' if len(commit.body) > 200 else ''}"
        )
        print("-" * 80)


def analyze_reverts_missing_from_branch(repo: GitRepo, branch: str) -> None:
    """
    Analyze reverts applied to main branch but not applied to specified branch.
    This identifies potential missing revert commits that may need to be cherry-picked
    to the release branch. Also detects if reverted commits from main were cherry-picked
    to the branch.
    """
    print_missing_reverts(branch, find_missing_reverts(repo, branch))


# pytorchmergebot's revert message: "Reverted https://github.com/pytorch/pytorch/pull/N on
# behalf of ...". git log --format=fuller indents each body line, hence the \s*. A revert
# made by hand only has the title: Revert "<title> (#N)".
REVERTED_PR_IN_BODY = re.compile(
    r"^\s*Reverted https://github\.com/pytorch/pytorch/pull/(\d+) ", re.MULTILINE
)
REVERTED_PR_IN_TITLE = re.compile(r'^Revert "(?:.*) \(#(\d+)\)"$')


def reverted_pr_number(commit: GitCommit) -> Optional[int]:
    """
    The number of the pull request a revert commit reverts, from the body mergebot
    writes or else the title; None when neither names it.
    """
    match = REVERTED_PR_IN_BODY.search(commit.body)
    if match is None:
        match = REVERTED_PR_IN_TITLE.match(commit.title)
    return int(match.group(1)) if match else None


def revert_step_rows(
    release: str,
    branch: str,
    steps: List[Dict[str, Any]],
    found: Dict[str, Any],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows for one scan of the reverts missing from a release
    branch: one per release portal step that checks reverts_missing_from_branch, done
    when no revert is in_release_candidate (find_missing_reverts): a revert on main of a
    commit that was in a release candidate, which the branch may still carry. Only the
    reverts that need action are listed in `details`; the others (already cherry-picked, or
    of a commit the branch never had) are only counted, by status.
    """
    reverts = found["reverts"]
    by_status: Dict[str, int] = {}
    for revert in reverts:
        by_status[revert["status"]] = by_status.get(revert["status"], 0) + 1
    needed = [
        revert for revert in reverts if revert["status"] == "in_release_candidate"
    ]

    def short(revert: Dict[str, Any]) -> str:
        commit = revert["commit"]
        number = reverted_pr_number(commit)
        if number is not None:
            return f"revert of #{number}"
        match = re.search(r"/pull/(\d+)$", commit.pr_url or "")
        return f"#{match.group(1)}" if match else commit.commit_hash[:9]

    if needed:
        evidence = (
            f"{len(needed)} revert(s) on main of release candidate commits may need to be "
            f"cherry-picked to {branch}: " + ", ".join(short(r) for r in needed)
        )
    else:
        evidence = f"No revert of a release candidate commit is missing from {branch}"
    details = json.dumps(
        {
            "branch": branch,
            "reverts_on_main_not_on_branch": len(reverts),
            "by_status": by_status,
            # the reverts to cherry-pick; the others are counted in by_status
            "reverts": [
                {
                    "commit": revert["commit"].commit_hash,
                    "title": revert["commit"].title,
                    "url": revert["commit"].pr_url,
                    "status": revert["status"],
                    "reverted_commit": revert["reverted_commit"],
                    "reverted_pr": reverted_pr_number(revert["commit"]),
                    "rc_tags": revert["rc_tags"],
                }
                for revert in needed
            ],
        }
    )
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": "in_progress" if needed else "done",
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": run_url
            or f"https://github.com/pytorch/pytorch/compare/{branch}...main",
            "check_type": "reverts_missing_from_branch",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": details,
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


def record_revert_steps(
    repo: GitRepo, release: str, config: Dict[str, Any], write: bool
) -> None:
    """
    Print the reverts on main that are missing from the release's branch, and the state of
    each release portal step that checks them. With write, record those rows in
    misc.release_event.
    """
    branch = config["branch"]
    steps = [
        step
        for step in config["steps"]
        if step["check"]["type"] == "reverts_missing_from_branch"
    ]
    found = find_missing_reverts(repo, branch)
    print_missing_reverts(branch, found)
    run_id, run_url = workflow_run_info()
    rows = revert_step_rows(
        release,
        branch,
        steps,
        found,
        os.environ.get("GITHUB_SHA", "0" * 40),
        run_id,
        run_url,
        datetime.now(timezone.utc),
    )
    for row in rows:
        print(f"step {row['step_id']}: {row['status']}: {row['evidence_text']}")
    if write and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    write_step_summary(
        f"{release}: reverts missing from {branch}", rows, write and bool(rows)
    )


def find_release_only_changes_prs(
    repo_name: str, branch: str, title_regex: str
) -> List[Dict[str, Any]]:
    """
    The pull requests whose base is the release branch and whose title matches title_regex
    (the release-only changes PR: it changes the workflows from main to the release branch),
    oldest first. It is opened right after the branch cut, so it is at the start of the list.
    """
    pattern = re.compile(title_regex)
    pulls = fetch_multipage_json(
        f"https://api.github.com/repos/{repo_name}/pulls",
        {
            "base": branch,
            "state": "all",
            "sort": "created",
            "direction": "asc",
            "per_page": 100,
        },
    )
    return [pull for pull in pulls if pattern.search(pull["title"])]


def release_only_changes_step_rows(
    release: str,
    branch: str,
    repo_name: str,
    steps: List[Dict[str, Any]],
    prs: List[Dict[str, Any]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows for one scan of the release-only changes PR of a release
    branch: one per release portal step that checks release_only_changes, done when such a
    PR is merged into the branch (the newest one, if there are several), and in progress
    until then (its evidence says whether the PR is open, closed unmerged or not there yet).
    """
    merged = sorted(
        (pr for pr in prs if pr.get("merged_at")), key=lambda pr: pr["merged_at"]
    )
    open_prs = [pr for pr in prs if pr["state"] == "open"]
    if merged:
        pr = merged[-1]
        status = "done"
        evidence = f"#{pr['number']} {pr['title']} merged into {branch} on {pr['merged_at'][:10]}"
    elif open_prs:
        pr = open_prs[-1]
        status = "in_progress"
        evidence = (
            f"#{pr['number']} {pr['title']} is open, not merged into {branch} yet"
        )
    elif prs:
        pr = prs[-1]
        status = "in_progress"
        evidence = (
            f"#{pr['number']} {pr['title']} was closed without merging into {branch}"
        )
    else:
        pr = None
        status = "in_progress"
        evidence = f"no release-only changes PR into {branch} yet"
    details = json.dumps(
        {
            "branch": branch,
            "pull_requests": [
                {
                    "number": candidate["number"],
                    "title": candidate["title"],
                    "url": candidate["html_url"],
                    "state": candidate["state"],
                    "merged_at": candidate.get("merged_at"),
                }
                for candidate in prs
            ],
        }
    )
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": status,
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": (
                pr["html_url"]
                if pr
                else f"https://github.com/{repo_name}/pulls?q=is%3Apr+base%3A{branch}"
            ),
            "check_type": "release_only_changes",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": details,
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


def record_release_only_changes_steps(
    release: str, config: Dict[str, Any], write: bool
) -> None:
    """
    Look for the release-only changes PR of the release's branch (config["branch"]) and
    print the state of each release portal step that checks it. With write, record those
    rows in misc.release_event.
    """
    branch = config["branch"]
    steps = [
        step
        for step in config["steps"]
        if step["check"]["type"] == "release_only_changes"
    ]
    if not steps:
        print(f"{release} has no release_only_changes step")
        return
    run_id, run_url = workflow_run_info()
    # one search per distinct check; the steps that share it share its result
    by_check: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for step in steps:
        check = step["check"]
        by_check.setdefault((check["repo"], check["title_regex"]), []).append(step)
    rows: List[Dict[str, Any]] = []
    for (repo_name, title_regex), check_steps in by_check.items():
        prs = find_release_only_changes_prs(repo_name, branch, title_regex)
        for pr in prs:
            print(
                f"{pr['html_url']} ;{pr['title']};{pr['state']};merged_at={pr.get('merged_at')}"
            )
        rows += release_only_changes_step_rows(
            release,
            branch,
            repo_name,
            check_steps,
            prs,
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            datetime.now(timezone.utc),
        )
    for row in rows:
        print(f"step {row['step_id']}: {row['status']}: {row['evidence_text']}")
    if write and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    write_step_summary(f"{release}: release-only changes", rows, write and bool(rows))


# ---------------------------------------------------------------- release test PRs
# The PR that points another repo's CI at the release candidate, like
# pytorch/tutorials#4008 ("Enable nightly build to test 2.16"), which carries a label
# (release-test), or at the released binaries, like pytorch/tutorials#3959 ("Move to
# stable binaries 2.14"), which has none; both name the release in their title.


def find_release_test_prs(
    repo_name: str, label: Optional[str], title_regex: str, release: str
) -> List[Dict[str, Any]]:
    """
    The pull requests of repo_name whose title matches title_regex, with {version} and
    {minor} filled in (escaped), oldest first: the ones labelled `label`, or without a
    label, the ones a title search for the release's minor version finds.
    """
    pattern = re.compile(fill_step_template(title_regex, release, "", escape=True))
    if label:
        issues = fetch_multipage_json(
            f"https://api.github.com/repos/{repo_name}/issues",
            {
                "labels": label,
                "state": "all",
                "sort": "created",
                "direction": "asc",
                "per_page": 100,
            },
        )
    else:
        minor = fill_step_template("{minor}", release, "")
        query = f"repo:{repo_name} is:pr in:title {minor}"
        params = {"q": quote(query), "sort": "created", "order": "asc", "per_page": 100}
        found = fetch_json("https://api.github.com/search/issues", params)
        issues = cast(Dict[str, Any], found)["items"]
    return [
        {
            "number": issue["number"],
            "title": issue["title"],
            "state": issue["state"],
            "draft": issue.get("draft", False),
            "merged_at": issue["pull_request"].get("merged_at"),
            "html_url": issue["html_url"],
        }
        for issue in issues
        if issue.get("pull_request") and pattern.search(issue["title"])
    ]


def gh_pr_signal(repo_name: str, number: int) -> Dict[str, Any]:
    """The CI signal of a pull request's head commit: its latest check runs and statuses."""
    api = f"https://api.github.com/repos/{repo_name}"
    pull = cast(Dict[str, Any], fetch_json(f"{api}/pulls/{number}"))
    sha = pull["head"]["sha"]
    runs: List[Dict[str, Any]] = []
    page = 1
    while True:
        params = {"per_page": 100, "page": page}
        found = cast(
            Dict[str, Any], fetch_json(f"{api}/commits/{sha}/check-runs", params)
        )
        runs.extend(found["check_runs"])
        if len(found["check_runs"]) < 100:
            break
        page += 1
    status = cast(Dict[str, Any], fetch_json(f"{api}/commits/{sha}/status"))
    return {"sha": sha, "check_runs": runs, "statuses": status["statuses"]}


def pr_signal_result(signal: Dict[str, Any]) -> Tuple[str, str]:
    """
    green when every check run and status of the head commit passed (success, neutral or
    skipped), failing when one failed, pending while one runs or there are none yet; and a
    summary of the counts that names the failing or pending checks.
    """
    passed = 0
    pending: List[str] = []
    failed: List[str] = []
    for run in signal["check_runs"]:
        if run.get("status") != "completed":
            pending.append(run["name"])
        elif run.get("conclusion") in ("success", "neutral", "skipped"):
            passed += 1
        else:
            failed.append(run["name"])
    for status in signal["statuses"]:
        if status["state"] == "success":
            passed += 1
        elif status["state"] == "pending":
            pending.append(status["context"])
        else:
            failed.append(status["context"])
    if failed:
        return "failing", f"{len(failed)} failing checks: {', '.join(failed[:5])}"
    if pending:
        return "pending", f"{len(pending)} checks running: {', '.join(pending[:5])}"
    if not passed:
        return "pending", "no checks have run yet"
    return "green", f"all {passed} checks passed"


def release_test_pr_status(
    release: str,
    repo_name: str,
    label: Optional[str],
    done_when: str,
    prs: List[Dict[str, Any]],
    signals: Dict[int, Dict[str, Any]],
) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    """
    The status, evidence and PR of a release_test_pr step. Done once such a PR is merged
    (the newest one, if there are several); with done_when green, also once the newest
    open PR is not a draft and every check of its head commit passed, so it is ready to
    land (blocked while a check fails). In progress otherwise, with evidence that says
    whether the PR is open, closed unmerged or not there yet.
    """

    def named(pr: Dict[str, Any]) -> str:
        return f"{repo_name}#{pr['number']} {pr['title']}"

    merged = sorted(
        (pr for pr in prs if pr.get("merged_at")), key=lambda pr: pr["merged_at"]
    )
    open_prs = [pr for pr in prs if pr["state"] == "open"]
    if merged:
        pr = merged[-1]
        return "done", f"{named(pr)} merged on {pr['merged_at'][:10]}", pr
    if open_prs:
        pr = open_prs[-1]
        name = named(pr)
        if done_when != "green":
            return "in_progress", f"{name} is open, not merged yet", pr
        if pr.get("draft"):
            return "in_progress", f"{name} is a draft", pr
        if pr["number"] not in signals:
            return "in_progress", f"{name} is open; its checks were not read", pr
        signal, summary = pr_signal_result(signals[pr["number"]])
        if signal == "green":
            return "done", f"{name} is open and ready to land: {summary}", pr
        if signal == "failing":
            return "blocked", f"{name} is open with {summary}", pr
        return "in_progress", f"{name} is open, {summary}", pr
    if prs:
        pr = prs[-1]
        return "in_progress", f"{named(pr)} was closed without merging", pr
    which = f"labelled {label}" if label else "with the release in its title"
    return "in_progress", f"no {repo_name} PR {which} for {release} yet", None


def release_test_pr_step_rows(
    release: str,
    repo_name: str,
    label: Optional[str],
    steps: List[Dict[str, Any]],
    prs: List[Dict[str, Any]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
    signals: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows for one scan of the release test PRs of a repo: one per
    release portal step that checks release_test_pr (release_test_pr_status), given the
    CI signal of the open PRs whose checks were read.
    """
    minor = fill_step_template("{minor}", release, "")
    search = f"label%3A{label}" if label else f"in%3Atitle+{minor}"
    details = json.dumps(
        {
            "repo": repo_name,
            "label": label,
            "pull_requests": [
                {
                    "number": candidate["number"],
                    "title": candidate["title"],
                    "url": candidate["html_url"],
                    "state": candidate["state"],
                    "merged_at": candidate.get("merged_at"),
                }
                for candidate in prs
            ],
        }
    )
    rows = []
    for step in steps:
        done_when = step.get("check", {}).get("done_when", "merged")
        status, evidence, pr = release_test_pr_status(
            release, repo_name, label, done_when, prs, signals or {}
        )
        rows.append(
            {
                "release": release,
                "step_id": step["id"],
                "rc": "",
                "status": status,
                "blocking": 0,
                "evidence_text": evidence,
                "evidence_url": (
                    pr["html_url"]
                    if pr
                    else f"https://github.com/{repo_name}/pulls?q=is%3Apr+{search}"
                ),
                "check_type": "release_test_pr",
                "source": "collector",
                "run_id": run_id,
                "run_url": run_url,
                "config_sha": config_sha,
                "details": details,
                "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        )
    return rows


def record_release_test_pr_steps(
    release: str, config: Dict[str, Any], write: bool
) -> None:
    """
    Look for the release test PRs of the release (e.g. the tutorials PR that tests the
    RC) and print the state of each release portal step that checks one. With write,
    record those rows in misc.release_event.
    """
    steps = [
        step for step in config["steps"] if step["check"]["type"] == "release_test_pr"
    ]
    if not steps:
        print(f"{release} has no release_test_pr step")
        return
    run_id, run_url = workflow_run_info()
    # one search per distinct check; the steps that share it share its result
    by_check: Dict[Tuple[str, Optional[str], str], List[Dict[str, Any]]] = {}
    for step in steps:
        check = step["check"]
        key = (check["repo"], check.get("label"), check["title_regex"])
        by_check.setdefault(key, []).append(step)
    rows: List[Dict[str, Any]] = []
    for (repo_name, label, title_regex), check_steps in by_check.items():
        prs = find_release_test_prs(repo_name, label, title_regex, release)
        for pr in prs:
            print(
                f"{pr['html_url']} ;{pr['title']};{pr['state']};merged_at={pr.get('merged_at')}"
            )
        # Only a step done when its PR is green needs the CI of the newest open PR.
        open_prs = [pr["number"] for pr in prs if pr["state"] == "open"]
        wants_signal = any(s["check"].get("done_when") == "green" for s in check_steps)
        signals = {}
        if wants_signal and open_prs:
            signals[open_prs[-1]] = gh_pr_signal(repo_name, open_prs[-1])
        rows += release_test_pr_step_rows(
            release,
            repo_name,
            label,
            check_steps,
            prs,
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            datetime.now(timezone.utc),
            signals,
        )
    for row in rows:
        print(f"step {row['step_id']}: {row['status']}: {row['evidence_text']}")
    if write and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    write_step_summary(f"{release}: release test PRs", rows, write and bool(rows))


# ---------------------------------------------------------------- GitHub refs, issues, versions
# The release portal steps whose check is one of these are recorded by
# record_github_steps: a branch or tag exists (github_ref_exists), a public GitHub release
# exists (github_release_exists), the tracker or validation issue is open or closed
# (github_issue_state), the version on the default branch is past the release
# (version_bumped), the tracker has no outstanding cherry-pick pull requests
# (release_tracker_cherry_picks), an issue has no unchecked checkboxes
# (issue_checklist), or a workflow succeeded on a tag (tag_workflow_run).
GITHUB_STEP_CHECK_TYPES = (
    "github_ref_exists",
    "github_release_exists",
    "github_issue_state",
    "version_bumped",
    "release_tracker_cherry_picks",
    "issue_checklist",
    "tag_workflow_run",
)
# The steps scanned for a release after it shipped: the release tag, the GitHub release
# and its assets, the workflows that run on the tag, and the issues closed on release day.
SHIPPED_GITHUB_STEP_CHECK_TYPES = (
    "github_ref_exists",
    "github_release_exists",
    "github_issue_state",
    "tag_workflow_run",
)
SIMPLE_GITHUB_STEP_CHECK_TYPES = (
    "github_ref_exists",
    "github_release_exists",
    "github_issue_state",
    "version_bumped",
)


def _tracker_field_value(body: str, field: str) -> Optional[str]:
    """The value in one standard release-tracker field, with its list marker removed."""
    match = re.search(
        rf"(?im)^{re.escape(field)}:[ \t]*(?:\r?\n[ \t]*(?:[-*][ \t]*)?)?(.+?)[ \t]*$",
        body,
    )
    return match.group(1).strip() if match else None


def _tracker_linked_pr_number(body: str, field: str, repo_name: str) -> Optional[int]:
    """The same-repository PR number on one standard release-tracker field."""
    value = _tracker_field_value(body, field)
    if value is None:
        return None
    match = re.fullmatch(
        rf"<?(?:https://github\.com/{re.escape(repo_name)}/pull/(\d+)"
        rf"(?:[/?#][^\s>]*)?|#(\d+))>?",
        value,
    )
    return int(match.group(1) or match.group(2)) if match else None


def tracker_cherry_pick_requests(
    comments: Iterable[Dict[str, Any]],
    repo_name: str,
    branch: str,
    pr_for: Callable[[int], Optional[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Outstanding release-branch PRs declared with the tracker's standard field."""
    requests: Dict[int, Dict[str, Any]] = {}
    for comment in comments:
        body = str(comment.get("body") or "")
        release_pr = _tracker_linked_pr_number(
            body, "Link to release branch PR", repo_name
        )
        if release_pr is None:
            continue
        trunk_pr = _tracker_linked_pr_number(
            body, "Link to landed trunk PR (if applicable)", repo_name
        )
        pr = pr_for(release_pr)
        request = {
            "release_pr": release_pr,
            "release_pr_url": f"https://github.com/{repo_name}/pull/{release_pr}",
            "comment_url": comment.get("html_url"),
            "author": (comment.get("user") or {}).get("login"),
            "category": _tracker_field_value(body, "Criteria Category"),
            "trunk_pr": trunk_pr,
            "trunk_pr_url": (
                f"https://github.com/{repo_name}/pull/{trunk_pr}"
                if trunk_pr is not None
                else None
            ),
        }
        if pr is None:
            requests[release_pr] = {
                **request,
                "title": "Release PR was not found",
                "target_branch": None,
                "status": "unresolved",
            }
            continue
        if pr.get("state") != "open":
            continue
        base = pr.get("base") or {}
        target_branch = base.get("ref") if isinstance(base, dict) else None
        requests[release_pr] = {
            **request,
            "release_pr_url": pr.get("html_url", request["release_pr_url"]),
            "title": pr.get("title", ""),
            "target_branch": target_branch,
            "status": "open" if target_branch == branch else "wrong_branch",
        }
    return [requests[number] for number in sorted(requests)]


def tracker_cherry_pick_step_rows(
    release: str,
    branch: str,
    steps: List[Dict[str, Any]],
    tracker: Optional[Dict[str, Any]],
    comments: Iterable[Dict[str, Any]],
    pr_for: Callable[[int], Optional[Dict[str, Any]]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """Rows for tracker comments whose release-branch PR is still open."""
    if tracker is None:
        details: Dict[str, Any] = {"tracker": None, "branch": branch, "open": []}
        status, evidence, url = "todo", "no release tracker found yet", ""
    else:
        check = steps[0]["check"]
        open_requests = tracker_cherry_pick_requests(
            comments, check["repo"], branch, pr_for
        )
        details = {
            "tracker": tracker,
            "branch": branch,
            "open": open_requests,
        }
        if open_requests:
            numbers = ", ".join(
                f"#{request['release_pr']}"
                + (" (unresolved)" if request["status"] == "unresolved" else "")
                for request in open_requests
            )
            evidence = (
                f"{len(open_requests)} outstanding cherry-pick request"
                f"{'s' if len(open_requests) != 1 else ''} in #{tracker['number']}: {numbers}"
            )
        else:
            evidence = f"No outstanding cherry-pick requests in #{tracker['number']}"
        url = tracker["url"]
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": (
                status
                if tracker is None
                else (
                    "done"
                    if len(details["open"]) <= step["check"]["max_outstanding"]
                    else "in_progress"
                )
            ),
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": url,
            "check_type": "release_tracker_cherry_picks",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": json.dumps(details),
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


CHECKBOX = re.compile(r"^[ \t]*[-*+][ \t]+\[([ xX])\][ \t]+(.*?)[ \t]*$", re.MULTILINE)


def issue_checklist_step_rows(
    release: str,
    steps: List[Dict[str, Any]],
    issue: Optional[Dict[str, Any]],
    body: str,
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """Rows for the task-list checkboxes of an issue that are still unchecked."""
    if issue is None:
        details: Dict[str, Any] = {"issue": None, "unchecked": [], "total": 0}
        evidence, url = "no issue found yet", ""
    else:
        boxes = CHECKBOX.findall(body)
        unchecked = [text for mark, text in boxes if mark == " "]
        details = {"issue": issue, "unchecked": unchecked, "total": len(boxes)}
        counts = f"{len(unchecked)} of {len(boxes)} items unchecked"
        evidence = f"#{issue['number']} is {issue['state']}: {counts}"
        url = issue["url"]
    return [
        {
            "release": release,
            "step_id": step["id"],
            "rc": "",
            "status": (
                "todo"
                if issue is None
                else (
                    "done"
                    if len(details["unchecked"]) <= step["check"]["max_unchecked"]
                    else "in_progress"
                )
            ),
            "blocking": 0,
            "evidence_text": evidence,
            "evidence_url": url,
            "check_type": "issue_checklist",
            "source": "collector",
            "run_id": run_id,
            "run_url": run_url,
            "config_sha": config_sha,
            "details": json.dumps(details),
            "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        }
        for step in steps
    ]


def fill_step_template(
    template: str,
    release: str,
    branch: str,
    rc: Optional[str] = None,
    escape: bool = False,
) -> str:
    """{version}, {minor}, {branch} and {rc} of a check parameter filled in; with escape,
    as regex literals (for a parameter that is a pattern)."""
    values = {
        "version": release,
        "minor": ".".join(release.split(".")[:2]),
        "branch": branch,
        "rc": rc or "",
    }
    if escape:
        values = {key: re.escape(value) for key, value in values.items()}
    return re.sub(r"\{(version|minor|branch|rc)\}", lambda m: values[m[1]], template)


def _minor_tuple(version: str) -> Optional[Tuple[int, int]]:
    match = re.match(r"^(\d+)\.(\d+)", version.strip())
    return (int(match[1]), int(match[2])) if match else None


def release_assets_result(
    check: Dict[str, Any],
    release: str,
    branch: str,
    tag: str,
    published: Dict[str, Any],
) -> Tuple[str, str, List[str]]:
    """
    Whether a published GitHub release lists every file of the check's `assets` as an
    uploaded asset, and the Source code (zip) and (tar.gz) archives GitHub generates
    from the tag. Returns the status, the evidence and the missing files.
    """
    assets = published.get("assets", [])
    uploaded = {a.get("name") for a in assets if a.get("state") == "uploaded"}
    expected = [fill_step_template(a, release, branch) for a in check["assets"]]
    missing = [name for name in expected if name not in uploaded]
    for label, key in (("zip", "zipball_url"), ("tar.gz", "tarball_url")):
        if not published.get(key):
            missing.append(f"Source code ({label})")
    if missing:
        return "in_progress", f"release {tag} is missing {', '.join(missing)}", missing
    names = ", ".join(expected)
    evidence = f"release {tag} has {names} and the Source code (zip, tar.gz) archives"
    return "done", evidence, missing


def gh_tag_workflow_runs(
    repo_name: str, workflow: str, tag: str
) -> List[Dict[str, Any]]:
    """Every run of a workflow whose ref is the tag."""
    url = (
        f"https://api.github.com/repos/{repo_name}/actions/workflows/"
        f"{quote(workflow, safe='')}/runs"
    )
    runs: List[Dict[str, Any]] = []
    page = 1
    while True:
        params = {"branch": quote(tag, safe=""), "per_page": 100, "page": page}
        found = cast(Dict[str, Any], fetch_json(url, params))["workflow_runs"]
        runs.extend(found)
        if len(found) < 100:
            return [run for run in runs if run.get("head_branch") == tag]
        page += 1


def tag_workflow_result(
    check: Dict[str, Any], tag: str, runs: List[Dict[str, Any]]
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    The state of a workflow on a tag: the newest run of each event that started it (or of
    each of the check's `events`), ignoring cancelled and skipped runs. Done when each of
    them succeeded, blocked when one failed, in progress while one is running, todo while
    there is none (or none yet for one of the events).
    """
    newest: Dict[str, Dict[str, Any]] = {}
    for run in runs:
        if run.get("conclusion") in ("cancelled", "skipped"):
            continue
        current = newest.get(run["event"])
        if current is None or run["created_at"] > current["created_at"]:
            newest[run["event"]] = run
    events = check.get("events") or sorted(newest)
    workflow = check["workflow"]
    url = (
        f"https://github.com/{check['repo']}/actions/workflows/{workflow}"
        f"?query=branch%3A{quote(tag, safe='')}"
    )
    found = [newest[e] for e in events if e in newest]
    details: Dict[str, Any] = {
        "tag": tag,
        "runs": [
            {
                "id": run["id"],
                "event": run["event"],
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "url": run.get("html_url"),
            }
            for run in found
        ],
    }
    waiting = [e for e in events if e not in newest]
    if not events or waiting:
        what = f" ({', '.join(waiting)})" if waiting else ""
        return "todo", f"no {workflow} run on {tag} yet{what}", url, details
    running = [r for r in found if r.get("status") != "completed"]
    failed = [r for r in found if r not in running and r.get("conclusion") != "success"]
    summary = ", ".join(
        f"{r['event']} run {r['id']} {r.get('conclusion') or r.get('status')}"
        for r in found
    )
    evidence = f"{workflow} on {tag}: {summary}"
    if failed:
        return "blocked", evidence, failed[0].get("html_url") or url, details
    if running:
        return "in_progress", evidence, running[0].get("html_url") or url, details
    return "done", evidence, found[-1].get("html_url") or url, details


def tag_workflow_step_rows(
    release: str,
    config: Dict[str, Any],
    runs_for: Callable[[str, str, str], List[Dict[str, Any]]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """The misc.release_event rows of the release's tag_workflow_run steps."""
    rows = []
    for step in config["steps"]:
        check = step["check"]
        if check["type"] != "tag_workflow_run":
            continue
        tag = fill_step_template(check["tag"], release, config["branch"])
        status, evidence, url, details = tag_workflow_result(
            check, tag, runs_for(check["repo"], check["workflow"], tag)
        )
        rows.append(
            {
                "release": release,
                "step_id": step["id"],
                "rc": "",
                "status": status,
                "blocking": 0,
                "evidence_text": evidence,
                "evidence_url": url,
                "check_type": "tag_workflow_run",
                "source": "collector",
                "run_id": run_id,
                "run_url": run_url,
                "config_sha": config_sha,
                "details": json.dumps(details),
                "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        )
    return rows


def github_step_rows(
    release: str,
    config: Dict[str, Any],
    ref_exists: Callable[[str, str, str], bool],
    release_for: Callable[[str, str], Optional[Dict[str, Any]]],
    issue_for: Callable[[str, str], Optional[Dict[str, Any]]],
    version_on: Callable[[str, str, str], Optional[str]],
    rcs: List[str],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows of one scan of the release's GitHub-backed simple steps.
    The GitHub lookups are parameters: ref_exists(repo, ref, kind),
    release_for(repo, tag) -> release or None, issue_for(placeholder or number, repo) ->
    {number, title, url, state} or None, version_on(repo, branch, path) -> the file's first
    line or None. rcs are the release candidates observed for the release, in numeric order.
    """
    branch = config["branch"]
    rows: List[Dict[str, Any]] = []
    for step in config["steps"]:
        check = step["check"]
        ctype = check["type"]
        if ctype not in SIMPLE_GITHUB_STEP_CHECK_TYPES:
            continue
        if check.get("after_release_tag") and not ref_exists(
            "pytorch/pytorch", f"v{release}", "tag"
        ):
            continue
        step_rcs: List[Optional[str]] = []
        if step.get("rc_scoped") and rcs:
            step_rcs.extend(rcs)
        else:
            step_rcs.append(None)
        for step_rc in step_rcs:
            details: Dict[str, Any] = {}
            if ctype == "github_ref_exists":
                kind = check["kind"]
                if "{rc}" in check["ref"] and step_rc is None:
                    status, evidence = "todo", "no release candidate tag yet"
                    url = f"https://github.com/{check['repos'][0]}/tags"
                else:
                    ref = fill_step_template(check["ref"], release, branch, step_rc)
                    missing = [
                        r for r in check["repos"] if not ref_exists(r, ref, kind)
                    ]
                    details = {"ref": ref, "kind": kind, "missing": missing}
                    if not missing:
                        status = "done"
                        evidence = f"{kind} {ref} exists in {', '.join(check['repos'])}"
                        url = f"https://github.com/{check['repos'][0]}/tree/{ref}"
                    else:
                        status = (
                            "todo"
                            if len(missing) == len(check["repos"])
                            else "in_progress"
                        )
                        evidence = f"{kind} {ref} is not in {', '.join(missing)} yet"
                        page = "branches/all" if kind == "branch" else "tags"
                        url = f"https://github.com/{missing[0]}/{page}"
            elif ctype == "github_release_exists":
                tag = fill_step_template(check["tag"], release, branch, step_rc)
                published = release_for(check["repo"], tag)
                details = {"tag": tag}
                if published is None:
                    status = "todo"
                    evidence = (
                        f"release {tag} has not been published in {check['repo']} yet"
                    )
                    url = f"https://github.com/{check['repo']}/releases"
                else:
                    status = "done"
                    evidence = f"release {tag} is published in {check['repo']}"
                    url = published["html_url"]
                    details["published_at"] = published.get("published_at")
                if published is not None and "assets" in check:
                    status, evidence, details["missing"] = release_assets_result(
                        check, release, branch, tag, published
                    )
            elif ctype == "github_issue_state":
                issue = issue_for(str(check["issue"]), check["repo"])
                expect = check["expect"]
                if issue is None:
                    status = "todo"
                    what = str(check["issue"]).strip("{}").replace("_", " ")
                    evidence = f"no {what} found yet"
                    url = f"https://github.com/{check['repo']}/issues"
                else:
                    details = {"issue": issue["number"], "state": issue["state"]}
                    met = expect == "exists" or issue["state"] == expect
                    status = "done" if met else "in_progress"
                    evidence = (
                        f"#{issue['number']} {issue['title']} is {issue['state']}"
                    )
                    if status != "done":
                        evidence += f", not {expect} yet"
                    url = issue["url"]
            else:  # version_bumped
                repo_name, ref, path = check["repo"], check["branch"], check["path"]
                found = version_on(repo_name, ref, path)
                url = f"https://github.com/{repo_name}/blob/{ref}/{path}"
                release_minor = _minor_tuple(release) or (0, 0)
                found_minor = _minor_tuple(found) if found is not None else None
                if found is None or found_minor is None:
                    status = "todo"
                    evidence = f"cannot read a version from {path} on {repo_name}@{ref}"
                else:
                    details = {"version": found.strip()}
                    bumped = found_minor > release_minor
                    status = "done" if bumped else "in_progress"
                    evidence = f"{path} on {ref} is {found.strip()}" + (
                        "" if bumped else f", not past {release} yet"
                    )
            rows.append(
                {
                    "release": release,
                    "step_id": step["id"],
                    "rc": step_rc or "",
                    "status": status,
                    "blocking": 0,
                    "evidence_text": evidence,
                    "evidence_url": url,
                    "check_type": ctype,
                    "source": "collector",
                    "run_id": run_id,
                    "run_url": run_url,
                    "config_sha": config_sha,
                    "details": json.dumps(details),
                    "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                }
            )
    return rows


def _fetch_or_none(url: str) -> Optional[Any]:
    try:
        return fetch_json(url)
    except HTTPError as err:
        if err.code == 404:
            return None
        raise


def gh_ref_exists(repo_name: str, ref: str, kind: str) -> bool:
    """Whether the branch or tag (an exact name) exists in the GitHub repo."""
    prefix = "heads" if kind == "branch" else "tags"
    found = _fetch_or_none(
        f"https://api.github.com/repos/{repo_name}/git/ref/{prefix}/{quote(ref, safe='/')}"
    )
    return isinstance(found, dict) and found.get("ref") == f"refs/{prefix}/{ref}"


def gh_release_for(repo_name: str, tag: str) -> Optional[Dict[str, Any]]:
    """The public GitHub release for an exact tag, if one exists."""
    found = _fetch_or_none(
        f"https://api.github.com/repos/{repo_name}/releases/tags/{quote(tag, safe='')}"
    )
    if (
        not isinstance(found, dict)
        or found.get("tag_name") != tag
        or found.get("draft")
    ):
        return None
    return found


def gh_file_first_line(repo_name: str, ref: str, path: str) -> Optional[str]:
    """The first line of a file at a ref of a GitHub repo, or None if it is not there."""
    import base64

    found = _fetch_or_none(
        f"https://api.github.com/repos/{repo_name}/contents/{quote(path)}"
        f"?ref={quote(ref, safe='')}"
    )
    if not isinstance(found, dict) or "content" not in found:
        return None
    text = base64.b64decode(found["content"]).decode("utf-8")
    return text.splitlines()[0] if text else None


def _issue_number(link: Any) -> Optional[int]:
    if isinstance(link, dict) and isinstance(link.get("number"), int):
        return link["number"]
    if isinstance(link, int):
        return link
    if isinstance(link, str):
        match = re.fullmatch(
            r"(?:https://github\.com/[^/]+/[^/]+/issues/)?(\d+)/?", link
        )
        if match:
            return int(match.group(1))
    return None


def gh_release_candidates(repo_name: str, release: str) -> List[str]:
    """The release candidates of the release, in numeric order."""
    refs = _fetch_or_none(
        f"https://api.github.com/repos/{repo_name}/git/matching-refs/tags/v{release}-rc"
    )
    pattern = re.compile(rf"refs/tags/v{re.escape(release)}-rc(\d+)")
    numbers = [
        int(m[1]) for m in (pattern.fullmatch(r["ref"]) for r in refs or []) if m
    ]
    return [f"rc{number}" for number in sorted(numbers)]


def record_github_steps(
    release: str,
    config: Dict[str, Any],
    write: bool,
    check_types: Optional[Iterable[str]] = None,
) -> None:
    """
    Check the release's GitHub-backed portal steps and print the state of each. With
    write, record those rows in misc.release_event.
    """
    from torchci.release_portal_config import discover_issue_links

    check_types = set(check_types or GITHUB_STEP_CHECK_TYPES)
    steps = [s for s in config["steps"] if s["check"]["type"] in check_types]
    if not steps:
        print(f"{release} has no GitHub-backed release portal step")
        return
    simple_steps = [
        step
        for step in steps
        if step["check"]["type"] in SIMPLE_GITHUB_STEP_CHECK_TYPES
    ]
    tracker_steps = [
        step
        for step in steps
        if step["check"]["type"] == "release_tracker_cherry_picks"
    ]
    checklist_steps = [
        step for step in steps if step["check"]["type"] == "issue_checklist"
    ]
    tag_workflow_steps = [
        step for step in steps if step["check"]["type"] == "tag_workflow_run"
    ]
    links: Dict[str, Any] = {}
    issue_repo = config["discovery"]["tracker_issue"]["repo"]

    def issue_data(
        issue: str, repo_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        nonlocal links
        number: Optional[int] = int(issue) if issue.isdigit() else None
        if number is None:
            kind = issue.strip("{}")
            if kind not in links:
                links.update(discover_issue_links(config, kinds=(kind,)))
            number = _issue_number(links.get(kind))
            if number is None:
                return None
        return fetch_json(
            f"https://api.github.com/repos/{repo_name or issue_repo}/issues/{number}"
        )

    def issue_for(
        issue: str, repo_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        data = issue_data(issue, repo_name)
        if data is None:
            return None
        return {
            "number": data["number"],
            "title": data["title"],
            "url": data["html_url"],
            "state": data["state"],
        }

    rcs = (
        gh_release_candidates("pytorch/pytorch", release)
        if any(s.get("rc_scoped") for s in simple_steps)
        else []
    )
    run_id, run_url = workflow_run_info()
    observed_at = datetime.now(timezone.utc)
    rows = (
        github_step_rows(
            release,
            {**config, "steps": simple_steps},
            gh_ref_exists,
            gh_release_for,
            issue_for,
            gh_file_first_line,
            rcs,
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            observed_at,
        )
        if simple_steps
        else []
    )
    tracker_groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for step in tracker_steps:
        check = step["check"]
        branch = fill_step_template(check["branch"], release, config["branch"])
        tracker_groups.setdefault(
            (check["repo"], str(check["issue"]), branch), []
        ).append(step)
    for (repo_name, issue, branch), grouped_steps in tracker_groups.items():
        tracker = issue_for(issue, repo_name)
        comments: Iterable[Dict[str, Any]] = []
        if tracker is not None:
            owner, project = repo_name.split("/", 1)
            comments = get_issue_comments(owner, project, tracker["number"])
        prs: Dict[int, Optional[Dict[str, Any]]] = {}

        def pr_for(number: int) -> Optional[Dict[str, Any]]:
            if number not in prs:
                prs[number] = cast(
                    Optional[Dict[str, Any]],
                    _fetch_or_none(
                        f"https://api.github.com/repos/{repo_name}/pulls/{number}"
                    ),
                )
            return prs[number]

        rows += tracker_cherry_pick_step_rows(
            release,
            branch,
            grouped_steps,
            tracker,
            comments,
            pr_for,
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            observed_at,
        )
    checklist_groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for step in checklist_steps:
        check = step["check"]
        checklist_groups.setdefault((check["repo"], str(check["issue"])), []).append(
            step
        )
    for (repo_name, issue), grouped_steps in checklist_groups.items():
        data = issue_data(issue, repo_name)
        found = data and {
            "number": data["number"],
            "url": data["html_url"],
            "state": data["state"],
        }
        rows += issue_checklist_step_rows(
            release,
            grouped_steps,
            found,
            str((data or {}).get("body") or ""),
            os.environ.get("GITHUB_SHA", "0" * 40),
            run_id,
            run_url,
            observed_at,
        )
    rows += tag_workflow_step_rows(
        release,
        {**config, "steps": tag_workflow_steps},
        gh_tag_workflow_runs,
        os.environ.get("GITHUB_SHA", "0" * 40),
        run_id,
        run_url,
        observed_at,
    )
    for row in rows:
        suffix = f" {row['rc']}" if row["rc"] else ""
        print(f"step {row['step_id']}{suffix}: {row['status']}: {row['evidence_text']}")
    if write and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    write_step_summary(
        f"{release}: branches, tags, releases, issues and versions",
        rows,
        write and bool(rows),
    )


def parse_arguments():
    from argparse import ArgumentParser

    parser = ArgumentParser(description="Print GitHub repo stats")
    parser.add_argument(
        "--repo-path",
        type=str,
        help="Path to PyTorch git checkout",
        default=os.path.expanduser("~/git/pytorch/pytorch"),
    )
    parser.add_argument("--milestone-id", type=str)
    parser.add_argument("--branch", type=str)
    parser.add_argument("--minor-release", type=str)
    parser.add_argument("--remote", type=str, help="Remote to base off of", default="")
    parser.add_argument("--analyze-reverts", action="store_true")
    parser.add_argument("--print-reverts", action="store_true")
    parser.add_argument("--contributor-stats", action="store_true")
    parser.add_argument("--missing-in-branch", action="store_true")
    parser.add_argument("--missing-in-release", action="store_true")
    parser.add_argument("--analyze-stacks", action="store_true")
    parser.add_argument(
        "--analyze-missing-reverts-from-branch",
        action="store_true",
        help="Analyze reverts applied to main branch but not applied to specified branch",
    )
    parser.add_argument(
        "--release",
        type=str,
        help="The release whose milestone to scan (e.g. 2.16.0): --branch and "
        "--milestone-id default to its release branch and its title",
    )
    parser.add_argument(
        "--in-flight",
        action="store_true",
        help="Scan every release in flight (releases_in_flight): the reverts missing "
        "from its release branch and its milestone. --write-to-clickhouse records the "
        "milestone steps",
    )
    parser.add_argument(
        "--write-to-clickhouse",
        action="store_true",
        help="With --in-flight, or --missing-in-branch and --release, record the state of the release "
        "portal steps that check the milestone in misc.release_event (CLICKHOUSE_ENDPOINT, "
        "CLICKHOUSE_USERNAME and CLICKHOUSE_PASSWORD)",
    )
    parser.add_argument(
        "--release-only-changes",
        action="store_true",
        help="With --release, look for the release-only changes PR of its release branch "
        "and print the state of the portal steps that check it. --write-to-clickhouse "
        "records them in misc.release_event",
    )
    parser.add_argument(
        "--release-test-pr",
        action="store_true",
        help="With --release, look for the PRs that test its release candidate in another "
        "repo (e.g. pytorch/tutorials, labelled release-test) and print the state of the "
        "portal steps that check them. --write-to-clickhouse records them in "
        "misc.release_event",
    )
    parser.add_argument(
        "--github-issue-state",
        action="store_true",
        help="With --release, print the tracker and validation issue step states, "
        "including the validation issue's unchecked checkboxes. "
        "--write-to-clickhouse records them in misc.release_event",
    )
    parser.add_argument("--date", type=lambda d: datetime.strptime(d, "%Y-%m-%d"))
    parser.add_argument("--issue-num", type=int)
    return parser.parse_args()


def github_repo(repo_path: str, remote: Optional[str]) -> Tuple[GitRepo, str]:
    if remote:
        return GitRepo(repo_path, remote), remote
    remotes = get_git_remotes(repo_path)
    selected_remote = next(iter(remotes.keys()))
    for name, url in remotes.items():
        if url.endswith("github.com/pytorch/pytorch"):
            selected_remote = name
    return GitRepo(repo_path, selected_remote), selected_remote


def main():
    import time

    args = parse_arguments()
    if args.github_issue_state:
        if not args.release:
            print("Error: --release is required with --github-issue-state")
            sys.exit(1)
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from torchci.release_portal_config import load_resolved

        config = load_resolved(args.release)
        issue_steps = [
            step
            for step in config["steps"]
            if step["check"]["type"] in ("github_issue_state", "issue_checklist")
        ]
        record_github_steps(
            args.release,
            {**config, "steps": issue_steps},
            args.write_to_clickhouse,
        )
        return

    if args.in_flight:
        repo, _ = github_repo(args.repo_path, args.remote)
        sys.exit(0 if analyze_releases_in_flight(repo, args.write_to_clickhouse) else 1)

    if args.analyze_stacks:
        repo, _ = github_repo(args.repo_path, args.remote)
        analyze_stacks(repo)
        return

    if args.analyze_missing_reverts_from_branch:
        if not args.branch:
            print(
                "Error: --branch argument is required for --analyze-missing-reverts-from-branch"
            )
            return
        repo, _ = github_repo(args.repo_path, args.remote)
        analyze_reverts_missing_from_branch(repo, args.branch)
        return

    if args.write_to_clickhouse and not args.release:
        print("Error: --release is required with --write-to-clickhouse")
        sys.exit(1)
    if args.release_only_changes and not args.release:
        print("Error: --release is required with --release-only-changes")
        sys.exit(1)
    if args.release_test_pr and not args.release:
        print("Error: --release is required with --release-test-pr")
        sys.exit(1)
    if args.release:
        # The release portal config says which steps check the milestone, the release
        # branch to check it against and, by default, the milestone's title.
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from torchci.release_portal_config import load_resolved

        config = load_resolved(args.release)
        if args.release_only_changes:
            record_release_only_changes_steps(
                args.release, config, args.write_to_clickhouse
            )
            return
        if args.release_test_pr:
            record_release_test_pr_steps(args.release, config, args.write_to_clickhouse)
            return
        if not args.missing_in_branch and not args.missing_in_release:
            record_github_steps(args.release, config, args.write_to_clickhouse)
            return
        args.branch = args.branch or config["branch"]
        args.milestone_id = args.milestone_id or args.release

    repo, remote = github_repo(args.repo_path, args.remote)

    # Use milestone idx or search it along milestone titles
    try:
        milestone_idx = int(args.milestone_id)
    except ValueError:
        milestone_idx = -1
        milestones = gh_get_milestones()
        for milestone in milestones:
            if milestone.get("title", "") == args.milestone_id:
                milestone_idx = int(milestone.get("number", "-2"))
        if milestone_idx < 0:
            print(f"Could not find milestone {args.milestone_id}")
            if args.write_to_clickhouse:
                sys.exit(1)  # a scheduled run must not silently record nothing
            return

    if args.missing_in_branch:
        if not args.write_to_clickhouse:
            commits_missing_in_branch(
                repo, args.branch, f"orig/{args.branch}", milestone_idx
            )
            return
        record_milestone_steps(repo, args.release, config, milestone_idx, True)
        return

    if args.missing_in_release:
        commits_missing_in_release(
            repo,
            args.branch,
            f"orig/{args.branch}",
            args.minor_release,
            milestone_idx,
            args.date,
            args.issue_num,
        )
        return

    print(f"Parsing git history with remote {remote}...", end="", flush=True)
    start_time = time.time()
    x = repo._run_git_log(f"{remote}/main")
    print(f"done in {time.time() - start_time:.1f} sec")
    if args.analyze_reverts:
        analyze_reverts(x)
    elif args.contributor_stats:
        print_contributor_stats(x)
    elif args.print_reverts:
        print_reverts(x[: 2**9])
    else:
        print_monthly_stats(x)


if __name__ == "__main__":
    main()
