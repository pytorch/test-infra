"""Contract tests for the GreenLight policy replay workflows and their shell scripts.

The workflows are parsed as YAML and their structure is pinned. The scripts (and the dispatch
workflow's run bodies) run under bash with stub ``gh``, ``curl`` and ``python3`` executables on
PATH, so nothing reaches the network.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SCRIPTS = REPO_ROOT / ".github" / "scripts"
REPLAY_WORKFLOW = WORKFLOWS / "greenlight-policy-replay.yml"
DISPATCH_WORKFLOW = WORKFLOWS / "_greenlight-policy-replay-dispatch.yml"
CONFIG_CHECK_WORKFLOW = WORKFLOWS / "greenlight-config-check.yml"
REQUEST_WORKFLOW = WORKFLOWS / "greenlight-policy-replay-request.yml"

R = "pytorch/pytorch"
TI = "pytorch/test-infra"
TEST_INFRA_SHA = "a" * 40
MAIN_SHA = "b" * 40
MERGE_BASE = "c" * 40
PR_HEAD = "d" * 40
RUN_ID = "1000"

# Answers each `gh api <endpoint>` from responses.json ({endpoint: {stdout, stderr, rc}}), applying --jq
# with the real jq, and logs every call to calls.jsonl. A PATCH or POST logs the body file's content.
GH_STUB = """#!{python}
import json, os, subprocess, sys
d = os.environ["STUB_DIR"]
args = sys.argv[1:]
endpoint, method, jq, body, fields, i = None, "GET", None, None, [], 1
while i < len(args):
    a = args[i]
    if a in ("-X", "--method"):
        method = args[i + 1]; i += 2; continue
    if a == "--jq":
        jq = args[i + 1]; i += 2; continue
    if a in ("-f", "-F"):
        fields.append(args[i + 1])
        if args[i + 1].startswith("body=@"):
            body = open(args[i + 1][6:]).read()
            if method == "GET":
                method = "POST"
        i += 2; continue
    if a == "--paginate":
        i += 1; continue
    if endpoint is None:
        endpoint = a
    i += 1
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({{"endpoint": endpoint, "method": method, "body": body, "fields": fields}}) + "\\n")
answer = json.load(open(os.path.join(d, "responses.json"))).get(endpoint)
if answer is None:
    if method != "GET":
        sys.exit(0)
    sys.stderr.write("gh: Not Found (HTTP 404)\\n"); sys.exit(1)
out = answer.get("stdout", "")
if not isinstance(out, str):
    out = json.dumps(out)
if jq is not None and answer.get("rc", 0) == 0:
    out = subprocess.run(["jq", "-r", jq], input=out, capture_output=True, text=True, check=True).stdout
sys.stdout.write(out)
sys.stderr.write(answer.get("stderr", ""))
sys.exit(answer.get("rc", 0))
"""

# Logs its argv; exits with the code python3_rc.json maps the module (-m) to. On success it writes
# --output, and --summary from compare_summary ({{"comparable": 1}} without that file).
PYTHON_STUB = """#!{python}
import json, os, sys
d = os.environ["STUB_DIR"]
with open(os.path.join(d, "python3.jsonl"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
module = sys.argv[sys.argv.index("-m") + 1]
codes = json.load(open(os.path.join(d, "python3_rc.json"))) if os.path.exists(os.path.join(d, "python3_rc.json")) else {{}}
if "--output" in sys.argv and codes.get(module, 0) == 0:
    path = sys.argv[sys.argv.index("--output") + 1]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    open(path, "w").write("rendered comparison\\n")
if "--summary" in sys.argv and codes.get(module, 0) == 0:
    summary = os.path.join(d, "compare_summary")
    text = open(summary).read() if os.path.exists(summary) else '{{"comparable": 1}}'
    open(sys.argv[sys.argv.index("--summary") + 1], "w").write(text)
sys.exit(codes.get(module, 0))
"""

# The OIDC request prints a token; the POST records its headers and body, writes the response body to -o
# and prints the status from curl.json.
CURL_STUB = """#!{python}
import json, os, sys
d = os.environ["STUB_DIR"]
args = sys.argv[1:]
cfg = json.load(open(os.path.join(d, "curl.json")))
url = args[-1]
if url.startswith(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "-")):
    print(json.dumps({{"value": cfg["token"]}})); sys.exit(0)
out = args[args.index("-o") + 1]
headers = open(args[args.index("-H") + 1][1:]).read()
body = args[args.index("--data-binary") + 1]
with open(os.path.join(d, "post.json"), "w") as f:
    json.dump({{"url": url, "headers": headers, "body": body}}, f)
open(out, "w").write(json.dumps(cfg["response"]))
sys.stdout.write(str(cfg["status"]))
"""


def blob_sha(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


class Sandbox:
    def __init__(self, test: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        for name, source in (
            ("gh", GH_STUB),
            ("python3", PYTHON_STUB),
            ("curl", CURL_STUB),
        ):
            path = self.bin / name
            path.write_text(source.format(python=sys.executable))
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.output = self.dir / "github_output"
        self.output.touch()
        self.responses: dict = {}

    def run(self, script: str, env: dict, *args: str, cwd: Path | None = None):
        (self.dir / "responses.json").write_text(json.dumps(self.responses))
        full_env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.dir),
            "STUB_DIR": str(self.dir),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_STEP_SUMMARY": str(self.dir / "summary"),
            "GITHUB_REPOSITORY": "pytorch/test-infra",
            "GITHUB_REPOSITORY_OWNER": "pytorch",
            "GITHUB_RUN_ID": RUN_ID,
            "RUNNER_TEMP": str(self.dir / "temp"),
            "RUN_URL": "https://example.invalid/run",
            "GREENLIGHT_REPLAY_REPLICATES": "[1, 2, 3]",
            **env,
        }
        Path(full_env["RUNNER_TEMP"]).mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", "-c", script, "script", *args],
            env=full_env,
            cwd=cwd or self.dir,
            capture_output=True,
            text=True,
        )

    def outputs(self) -> dict:
        return dict(
            line.split("=", 1) for line in self.output.read_text().splitlines() if line
        )

    def calls(self) -> list:
        path = self.dir / "calls.jsonl"
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def python_calls(self) -> list:
        path = self.dir / "python3.jsonl"
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )


def script(name: str) -> str:
    return f'exec bash "{SCRIPTS / name}" "$@"'


class WorkflowContractTest(unittest.TestCase):
    def test_dispatch_workflow_is_a_checkout_free_oidc_caller(self):
        workflow = load(DISPATCH_WORKFLOW)
        inputs = triggers(workflow)["workflow_call"]["inputs"]
        self.assertTrue(inputs["head_sha"]["required"])
        self.assertEqual(
            set(inputs), {"head_sha", "pr_number", "head_owner", "head_branch"}
        )
        (job,) = workflow["jobs"].values()
        self.assertEqual(
            job["permissions"],
            {"contents": "read", "id-token": "write", "pull-requests": "read"},
        )
        self.assertNotIn("actions/checkout", DISPATCH_WORKFLOW.read_text())
        self.assertTrue(all("uses" not in step for step in job["steps"]))

    def test_this_repos_replay_request_follows_its_config_check(self):
        check, request = load(CONFIG_CHECK_WORKFLOW), load(REQUEST_WORKFLOW)
        check_path = CONFIG_CHECK_WORKFLOW.relative_to(REPO_ROOT).as_posix()
        for event in ("pull_request", "push"):
            self.assertEqual(
                triggers(check)[event]["paths"], [".github/greenlight/**", check_path]
            )
        self.assertEqual(triggers(check)["push"]["branches"], ["main"])
        self.assertEqual(check["permissions"], {"contents": "read"})
        (check_job,) = check["jobs"].values()
        self.assertNotIn("permissions", check_job)
        self.assertIn("timeout-minutes", check_job)
        checkout, config_check = check_job["steps"]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertIs(checkout["with"]["persist-credentials"], False)
        self.assertEqual(
            config_check["uses"], "./.github/actions/greenlight-config-check"
        )

        self.assertEqual(
            triggers(request),
            {"workflow_run": {"workflows": [check["name"]], "types": ["completed"]}},
        )
        self.assertEqual(request["permissions"], {})
        (job,) = request["jobs"].values()
        self.assertEqual(
            job["if"].split(" && "),
            [
                "github.repository_owner == 'pytorch'",
                "github.event.workflow_run.event == 'pull_request'",
                "github.event.workflow_run.conclusion == 'success'",
                f"github.event.workflow.path == '{check_path}'",
            ],
        )
        self.assertEqual(
            job["permissions"],
            {"id-token": "write", "contents": "read", "pull-requests": "read"},
        )
        dispatch_path = DISPATCH_WORKFLOW.relative_to(REPO_ROOT).as_posix()
        self.assertEqual(job["uses"], f"pytorch/test-infra/{dispatch_path}@main")
        self.assertEqual(
            job["with"],
            {
                "head_sha": "${{ github.event.workflow_run.head_sha }}",
                "head_owner": "${{ github.event.workflow_run.head_repository.owner.login }}",
                "head_branch": "${{ github.event.workflow_run.head_branch }}",
            },
        )

    def test_replay_workflow_external_jobs(self):
        jobs = load(REPLAY_WORKFLOW)["jobs"]
        verify, post = jobs["verify-installation"], jobs["post-external-comment"]
        self.assertEqual(verify["environment"], "greenlight-record")
        self.assertEqual(verify["needs"], ["plan", "gate"])
        self.assertIn("needs.plan.outputs.mode == 'external'", verify["if"])
        self.assertEqual(post["environment"], "greenlight-record")
        self.assertEqual(
            set(post["needs"]),
            {"plan", "gate", "verify-installation", "collect", "replay", "report"},
        )
        self.assertIn("!cancelled()", post["if"])
        self.assertIn("needs.verify-installation.result == 'success'", post["if"])
        self.assertIn("verify-installation", jobs["collect"]["needs"])
        self.assertIn(
            "needs.plan.outputs.mode != 'external'", jobs["report-unstarted"]["if"]
        )
        for name in ("replay", "report"):
            self.assertIn("needs.collect.outputs.no_corpus != 'true'", jobs[name]["if"])
        for token_step in (verify["steps"][0], post["steps"][1]):
            self.assertEqual(token_step["with"]["owner"], "pytorch")
            self.assertEqual(
                token_step["with"]["repositories"],
                "${{ needs.plan.outputs.target_name }}",
            )

    def test_replay_workflow_triggers_and_concurrency(self):
        workflow = load(REPLAY_WORKFLOW)
        on = triggers(workflow)
        self.assertIn("push", on)
        inputs = on["workflow_dispatch"]["inputs"]
        self.assertEqual(
            {k: v["type"] for k, v in inputs.items()},
            dict.fromkeys(("repo", "pr_number", "head_sha"), "string"),
        )
        group = workflow["concurrency"]["group"]
        self.assertIn("format('greenlight-policy-replay-{0}', github.ref)", group)
        self.assertIn(
            "format('greenlight-policy-replay-{0}-{1}', inputs.repo, inputs.pr_number)",
            group,
        )
        self.assertNotIn("head_sha", group)
        self.assertIs(workflow["concurrency"]["cancel-in-progress"], True)

    def test_run_name_plan_permissions_and_post_env(self):
        workflow = load(REPLAY_WORKFLOW)
        self.assertIn(
            "format('GreenLight policy replay for {0}#{1}', inputs.repo, inputs.pr_number)",
            workflow["run-name"],
        )
        self.assertEqual(
            workflow["jobs"]["plan"]["permissions"],
            {"contents": "read", "pull-requests": "read"},
        )
        post_env = workflow["jobs"]["post-external-comment"]["steps"][-1]["env"]
        self.assertEqual(post_env["REPLAY_RESULT"], "${{ needs.replay.result }}")
        self.assertEqual(
            post_env["COMPARABLE"], "${{ needs.report.outputs.comparable }}"
        )
        report = workflow["jobs"]["report"]
        self.assertEqual(
            report["outputs"], {"comparable": "${{ steps.compare.outputs.comparable }}"}
        )
        (compare,) = [step for step in report["steps"] if step.get("id") == "compare"]
        self.assertIn("greenlight_policy_replay_report.sh", compare["run"])
        self.assertEqual(
            post_env["EXPECTED_PAIR"], "${{ needs.plan.outputs.skill_blobs }}"
        )

    def test_jobs_are_bounded_pinned_and_never_interpolate_into_run(self):
        self.assertLessEqual(len(REPLAY_WORKFLOW.read_text().splitlines()), 400)
        for path in (REPLAY_WORKFLOW, DISPATCH_WORKFLOW):
            for name, job in load(path)["jobs"].items():
                self.assertIn("timeout-minutes", job, f"{path.name}:{name}")
                self.assertIn("permissions", job, f"{path.name}:{name}")
                for step in job["steps"]:
                    self.assertNotIn("${{", step.get("run", ""), f"{path.name}:{name}")
                    uses = step.get("uses", "")
                    self.assertTrue(
                        not uses
                        or uses.startswith("./")
                        or re.search(r"@[0-9a-f]{40}$", uses),
                        uses,
                    )


class PlanScriptTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(self)
        self.policy_dir = self.box.dir / "ws" / ".github" / "greenlight"
        self.config, self.base_skill, self.head_skill = (
            b"mode: active\n",
            b"old policy\n",
            b"new policy\n",
        )
        self.blobs = f"{blob_sha(self.base_skill)}..{blob_sha(self.head_skill)}"
        self.serve(R)

    def serve(self, repo):
        listing = lambda *entries: [
            {"name": n, "type": "file", "sha": blob_sha(c)} for n, c in entries
        ]
        self.box.responses = {
            f"repos/{repo}": {
                "stdout": {
                    "full_name": repo,
                    "private": False,
                    "archived": False,
                    "default_branch": "main",
                }
            },
            f"repos/{repo}/git/ref/heads/main": {
                "stdout": {"object": {"sha": MAIN_SHA}}
            },
            f"repos/{repo}/pulls/42": {
                "stdout": {
                    "state": "open",
                    "head": {"sha": PR_HEAD},
                    "base": {"ref": "main"},
                }
            },
            f"repos/{repo}/compare/main...{PR_HEAD}": {
                "stdout": {"merge_base_commit": {"sha": MERGE_BASE}}
            },
            f"repos/{repo}/contents/.github/greenlight?ref={MAIN_SHA}": {
                "stdout": listing(("config.yml", self.config))
            },
            f"repos/{repo}/contents/.github/greenlight?ref={MERGE_BASE}": {
                "stdout": listing(("SKILL.md", self.base_skill))
            },
            f"repos/{repo}/contents/.github/greenlight?ref={PR_HEAD}": {
                "stdout": listing(
                    ("config.yml", self.config), ("SKILL.md", self.head_skill)
                )
            },
            f"repos/{repo}/issues/42/comments": {"stdout": []},
        }
        for content in (self.config, self.head_skill):
            self.box.responses[f"repos/{repo}/git/blobs/{blob_sha(content)}"] = {
                "stdout": {
                    "encoding": "base64",
                    "size": len(content),
                    "content": __import__("base64").b64encode(content).decode(),
                }
            }

    def external(self, command=None, cwd=None, **env):
        base = {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": TEST_INFRA_SHA,
            "IN_REPO": R,
            "IN_PR_NUMBER": "42",
            "IN_HEAD_SHA": PR_HEAD,
            "POLICY_DIR": str(self.policy_dir),
        }
        command = command or script("greenlight_policy_replay_plan.sh")
        return self.box.run(command, {**base, **env}, cwd=cwd)

    def test_external_happy_path(self):
        for repo in (R, TI):
            with self.subTest(repo):
                self.serve(repo)
                self.box.output.write_text("")
                shutil.rmtree(self.policy_dir, ignore_errors=True)
                result = self.external(IN_REPO=repo)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.box.outputs(),
                    {
                        "mode": "external",
                        "target_repo": repo,
                        "target_name": repo.split("/")[1],
                        "pr_number": "42",
                        "base_sha": MERGE_BASE,
                        "head_sha": PR_HEAD,
                        "skill_base_sha": MERGE_BASE,
                        "skill_head_sha": PR_HEAD,
                        "trusted_skills_sha": MAIN_SHA,
                        "skill_blobs": self.blobs,
                        "base_policy_sha": TEST_INFRA_SHA,
                        "head_policy_sha": TEST_INFRA_SHA,
                        "replicates": "[1,2,3]",
                    },
                )
                self.assertEqual(
                    (self.policy_dir / "config.yml").read_bytes(), self.config
                )
                self.assertEqual(
                    (self.policy_dir / "SKILL.md").read_bytes(), self.head_skill
                )

    def test_external_refusals_fail_before_any_output(self):
        cases = {
            "not main": {"GITHUB_REF": "refs/heads/feature"},
            "other org": {"IN_REPO": "evil/pytorch"},
            "dot name": {"IN_REPO": "pytorch/.."},
            "bad pr": {"IN_PR_NUMBER": "0"},
            "bad sha": {"IN_HEAD_SHA": "main"},
        }
        for label, env in cases.items():
            with self.subTest(label):
                self.box.output.write_text("")
                result = self.external(**env)
                self.assertEqual(result.returncode, 1, label)
                self.assertNotIn("pr_number", self.box.outputs())

    def test_plan_job_stages_the_pr_pair_beside_test_infras_own_policy(self):
        for repo in (R, TI):
            with self.subTest(repo):
                self.serve(repo)
                self.box.output.write_text("")
                self.stage_beside_test_infras_own_policy(repo)

    def stage_beside_test_infras_own_policy(self, repo):
        checkout, resolve, check = load(REPLAY_WORKFLOW)["jobs"]["plan"]["steps"]
        workspace = self.box.dir / f"workspace-{repo.split('/')[1]}"
        checkout_dir = workspace / checkout["with"]["path"]
        self.assertNotEqual(checkout_dir, workspace)
        shutil.copytree(SCRIPTS, checkout_dir / ".github" / "scripts")
        own = {"config.yml": b"mode: shadow\n", "SKILL.md": b"test-infra policy\n"}
        for name, content in own.items():
            path = checkout_dir / ".github" / "greenlight" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        policy_dir = resolve["env"]["POLICY_DIR"]
        self.assertEqual(policy_dir, "${{ github.workspace }}/.github/greenlight")
        policy_dir = Path(policy_dir.replace("${{ github.workspace }}", str(workspace)))
        self.assertFalse(policy_dir.exists())
        result = self.external(
            resolve["run"], cwd=workspace, IN_REPO=repo, POLICY_DIR=str(policy_dir)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.box.outputs()["pr_number"], "42")
        self.assertEqual(self.box.outputs()["target_repo"], repo)
        self.assertEqual((policy_dir / "config.yml").read_bytes(), self.config)
        self.assertEqual((policy_dir / "SKILL.md").read_bytes(), self.head_skill)
        for name, content in own.items():
            path = checkout_dir / ".github" / "greenlight" / name
            self.assertEqual(path.read_bytes(), content)
        # The config check reads the staged pair from the workspace and runs GreenLight from three
        # levels above its action directory, which must be the checkout.
        action = workspace / check["uses"]
        self.assertEqual(
            action, checkout_dir / ".github/actions/greenlight-config-check"
        )
        self.assertEqual((action / "../../..").resolve(), checkout_dir.resolve())
        body = (REPO_ROOT / action.relative_to(checkout_dir) / "action.yml").read_text()
        self.assertIn('workspace="$(realpath "$GITHUB_WORKSPACE")"', body)
        self.assertIn('TEST_INFRA="$GITHUB_ACTION_PATH/../../.."', body)

    def test_external_refuses_an_occupied_staging_directory(self):
        self.policy_dir.mkdir(parents=True)
        (self.policy_dir / "SKILL.md").write_bytes(b"left behind\n")
        result = self.external()
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists in the workspace", result.stderr)
        self.assertNotIn("pr_number", self.box.outputs())
        self.assertEqual((self.policy_dir / "SKILL.md").read_bytes(), b"left behind\n")
        self.assertFalse((self.policy_dir / "config.yml").exists())

    def test_external_private_repo_fails(self):
        self.box.responses[f"repos/{R}"]["stdout"]["private"] = True
        self.assertEqual(self.external().returncode, 1)
        self.assertNotIn("pr_number", self.box.outputs())

    def test_external_skips_quietly(self):
        cases = {
            "moved head": lambda r: r[f"repos/{R}/pulls/42"]["stdout"]["head"].update(
                sha="e" * 40
            ),
            "closed": lambda r: r[f"repos/{R}/pulls/42"]["stdout"].update(
                state="closed"
            ),
            "skill unchanged": lambda r: r[
                f"repos/{R}/contents/.github/greenlight?ref={PR_HEAD}"
            ]["stdout"][1].update(sha=blob_sha(self.base_skill)),
            "no skill at base": lambda r: r.pop(
                f"repos/{R}/contents/.github/greenlight?ref={MERGE_BASE}"
            ),
            "retargeted": lambda r: r[f"repos/{R}/pulls/42"]["stdout"]["base"].update(
                ref="release/2.9"
            ),
        }
        pristine = json.dumps(self.box.responses)
        for label, mutate in cases.items():
            with self.subTest(label):
                self.box.responses = json.loads(pristine)
                mutate(self.box.responses)
                self.box.output.write_text("")
                result = self.external()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("::notice::", result.stdout)
                self.assertNotIn("pr_number", self.box.outputs())
                self.assertFalse(self.policy_dir.exists())

    def replay_comment(self, login, blobs):
        meta = f"head={'e' * 40} run=7 policy={blobs}"
        return {
            "id": 3,
            "user": {"login": login},
            "body": f"<!-- greenlight-policy-replay -->\n"
            f"<!-- greenlight-policy-replay-meta {meta} -->\nthe comparison",
        }

    def test_external_skips_a_policy_pair_the_app_already_compared(self):
        self.box.responses[f"repos/{R}/issues/42/comments"] = {
            "stdout": [self.replay_comment("pytorchgreenlight[bot]", self.blobs)]
        }
        result = self.external()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already has the comparison", result.stdout)
        self.assertNotIn("pr_number", self.box.outputs())
        self.assertFalse(self.policy_dir.exists())

    def test_external_replays_a_new_pair_or_one_only_others_claim(self):
        other = f"{blob_sha(self.base_skill)}..{'a' * 40}"
        cases = {
            "new pair": [self.replay_comment("pytorchgreenlight[bot]", other)],
            "copied marker": [self.replay_comment("someone", self.blobs)],
            "comment without pair": [
                {
                    "id": 3,
                    "user": {"login": "pytorchgreenlight[bot]"},
                    "body": "<!-- greenlight-policy-replay -->\nfailed",
                }
            ],
        }
        for label, comments in cases.items():
            with self.subTest(label):
                self.box.responses[f"repos/{R}/issues/42/comments"] = {
                    "stdout": comments
                }
                self.box.output.write_text("")
                if self.policy_dir.exists():
                    for f in self.policy_dir.iterdir():
                        f.unlink()
                    self.policy_dir.rmdir()
                result = self.external()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.box.outputs()["pr_number"], "42")

    def test_pair_mode_prints_the_skill_pair_of_a_head(self):
        env = {"IN_REPO": R}
        result = self.box.run(
            script("greenlight_policy_replay_plan.sh"), env, "pair", PR_HEAD
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{self.blobs}\n")
        self.assertEqual(self.box.output.read_text(), "")
        self.box.responses[f"repos/{R}/compare/main...{MAIN_SHA}"] = {
            "stdout": {"merge_base_commit": {"sha": MERGE_BASE}}
        }
        missing = self.box.run(
            script("greenlight_policy_replay_plan.sh"), env, "pair", MAIN_SHA
        )
        self.assertEqual((missing.returncode, missing.stdout), (0, ""))
        unreadable = self.box.run(
            script("greenlight_policy_replay_plan.sh"), env, "pair", "e" * 40
        )
        self.assertEqual(unreadable.returncode, 1)
        bad = self.box.run(script("greenlight_policy_replay_plan.sh"), env, "pair", "x")
        self.assertEqual(bad.returncode, 1)

    def test_test_infra_mode_compares_the_branch_pr(self):
        self.box.responses = {
            "repos/pytorch/test-infra/pulls": {
                "stdout": [
                    {
                        "number": 7,
                        "head": {
                            "ref": "nm/1/1",
                            "repo": {"full_name": "pytorch/test-infra"},
                        },
                        "base": {"ref": "main"},
                    }
                ]
            },
            f"repos/pytorch/test-infra/compare/main...{TEST_INFRA_SHA}": {
                "stdout": {
                    "files": [{"filename": ".claude/hooks/greenlight/x.py"}],
                    "merge_base_commit": {"sha": MERGE_BASE},
                }
            },
        }
        env = {
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF_NAME": "nm/1/1",
            "HEAD_SHA": TEST_INFRA_SHA,
        }
        result = self.box.run(script("greenlight_policy_replay_plan.sh"), env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.box.outputs(),
            {
                "mode": "test-infra",
                "pr_number": "7",
                "head_sha": TEST_INFRA_SHA,
                "replicates": "[1,2,3]",
                "base_sha": MERGE_BASE,
                "base_policy_sha": MERGE_BASE,
                "head_policy_sha": TEST_INFRA_SHA,
            },
        )


class CommentScriptTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(self)
        self.body = self.box.dir / "body.md"
        self.body.write_text("the comparison\n")
        self.env = {
            "PR_NUMBER": "42",
            "HEAD_SHA": PR_HEAD,
            "TARGET_REPO": R,
            "BOT_LOGIN": "greenlight[bot]",
        }

    def comments(self, *comments):
        self.box.responses[f"repos/{R}/issues/42/comments"] = {"stdout": list(comments)}

    def marked(self, cid, login="greenlight[bot]", run=None):
        meta = (
            f"\n<!-- greenlight-policy-replay-meta head={'f' * 40} run={run} -->"
            if run
            else ""
        )
        return {
            "id": cid,
            "user": {"login": login},
            "body": f"<!-- greenlight-policy-replay -->{meta}\nold",
        }

    def writes(self):
        return [c for c in self.box.calls() if c["method"] != "GET"]

    def test_creates_with_marker_and_meta(self):
        self.comments(self.marked(5, login="someone"))
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), self.env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertEqual(
            (write["method"], write["endpoint"]),
            ("POST", f"repos/{R}/issues/42/comments"),
        )
        self.assertEqual(
            write["body"],
            f"<!-- greenlight-policy-replay -->\n<!-- greenlight-policy-replay-meta head={PR_HEAD} run={RUN_ID} -->\nthe comparison\n",
        )

    def test_records_the_policy_pair_of_a_finished_comparison(self):
        self.comments()
        blobs = f"{'1' * 40}..{'2' * 40}"
        env = {**self.env, "POLICY_BLOBS": blobs}
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertIn(
            f"<!-- greenlight-policy-replay-meta head={PR_HEAD} run={RUN_ID} policy={blobs} -->",
            write["body"],
        )
        bad = self.box.run(
            script("greenlight_policy_replay_comment.sh"),
            {**self.env, "POLICY_BLOBS": "x"},
            str(self.body),
        )
        self.assertEqual(bad.returncode, 1)

    def test_leaves_a_newer_runs_comment_that_records_a_pair(self):
        comment = self.marked(6, run="1001")
        comment["body"] = comment["body"].replace(
            "run=1001 -->", f"run=1001 policy={'1' * 40}..{'2' * 40} -->"
        )
        self.comments(comment)
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), self.env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [])

    def test_updates_an_older_runs_comment(self):
        self.comments(self.marked(5), self.marked(6, run="999"))
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), self.env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertEqual(
            (write["method"], write["endpoint"]),
            ("PATCH", f"repos/{R}/issues/comments/6"),
        )

    def test_leaves_a_newer_runs_comment(self):
        self.comments(self.marked(6, run="1001"))
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), self.env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [])

    def require_current_head(self, head, base, **env):
        self.box.responses.setdefault(f"repos/{R}/issues/42/comments", {"stdout": []})
        self.box.responses[f"repos/{R}/pulls/42"] = {
            "stdout": {"state": "open", "head": {"sha": head}, "base": {"ref": base}}
        }
        env = {**self.env, "REQUIRE_CURRENT_HEAD": "true", **env}
        return self.box.run(
            script("greenlight_policy_replay_comment.sh"), env, str(self.body)
        )

    def skill_pair(self, head, base_skill, head_skill):
        self.box.responses[f"repos/{R}/compare/main...{head}"] = {
            "stdout": {"merge_base_commit": {"sha": MERGE_BASE}}
        }
        self.box.responses[
            f"repos/{R}/contents/.github/greenlight?ref={MERGE_BASE}"
        ] = {"stdout": [{"name": "SKILL.md", "type": "file", "sha": base_skill}]}
        self.box.responses[f"repos/{R}/contents/.github/greenlight?ref={head}"] = {
            "stdout": [{"name": "SKILL.md", "type": "file", "sha": head_skill}]
        }

    def pair_reads(self):
        return [
            c
            for c in self.box.calls()
            if c["endpoint"].startswith(f"repos/{R}/compare/")
        ]

    def test_skips_a_pr_that_moved_or_was_retargeted(self):
        for label, head, base in (
            ("moved", "e" * 40, "main"),
            ("retargeted", PR_HEAD, "release/2.9"),
        ):
            with self.subTest(label):
                (self.box.dir / "calls.jsonl").unlink(missing_ok=True)
                result = self.require_current_head(head, base)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("not commenting", result.stdout)
                self.assertEqual(
                    [c["endpoint"] for c in self.box.calls()],
                    [f"repos/{R}/issues/42/comments", f"repos/{R}/pulls/42"],
                )

    def test_comments_on_a_pr_still_open_at_its_head_against_main(self):
        result = self.require_current_head(PR_HEAD, "main")
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertEqual(
            (write["method"], write["endpoint"]),
            ("POST", f"repos/{R}/issues/42/comments"),
        )
        self.assertEqual(self.pair_reads(), [])

    def test_rechecks_a_pair_to_record_at_an_unchanged_head(self):
        blobs = f"{'1' * 40}..{'2' * 40}"
        for label, base_skill, posts in (
            ("merge base moved", "4" * 40, False),
            ("same pair", "1" * 40, True),
        ):
            with self.subTest(label):
                (self.box.dir / "calls.jsonl").unlink(missing_ok=True)
                self.skill_pair(PR_HEAD, base_skill, "2" * 40)
                result = self.require_current_head(
                    PR_HEAD, "main", POLICY_BLOBS=blobs, EXPECTED_PAIR=blobs
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(self.pair_reads()), 1)
                if not posts:
                    self.assertIn("not commenting", result.stdout)
                    self.assertEqual(self.writes(), [])
                    continue
                (write,) = self.writes()
                self.assertEqual(write["method"], "POST")
                self.assertIn(f"run={RUN_ID} policy={blobs} -->", write["body"])

    def test_rechecks_an_expected_pair_at_an_unchanged_head(self):
        expected = f"{'1' * 40}..{'2' * 40}"
        for label, base_skill, posts in (
            ("merge base moved", "4" * 40, False),
            ("same pair", "1" * 40, True),
        ):
            with self.subTest(label):
                (self.box.dir / "calls.jsonl").unlink(missing_ok=True)
                self.skill_pair(PR_HEAD, base_skill, "2" * 40)
                result = self.require_current_head(
                    PR_HEAD, "main", EXPECTED_PAIR=expected
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(self.pair_reads()), 1)
                if not posts:
                    self.assertIn("not commenting", result.stdout)
                    self.assertEqual(self.writes(), [])
                    continue
                (write,) = self.writes()
                self.assertEqual(write["method"], "POST")
                self.assertIn(f"head={PR_HEAD} run={RUN_ID} -->", write["body"])

    def test_reads_the_comments_before_checking_the_pr(self):
        self.skill_pair(PR_HEAD, "1" * 40, "2" * 40)
        result = self.require_current_head(
            PR_HEAD, "main", EXPECTED_PAIR=f"{'1' * 40}..{'2' * 40}"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        reads = [c["endpoint"] for c in self.box.calls() if c["method"] == "GET"]
        self.assertEqual(
            reads[:2], [f"repos/{R}/issues/42/comments", f"repos/{R}/pulls/42"]
        )
        self.assertNotIn(f"repos/{R}/issues/42/comments", reads[1:])

    def test_a_checked_pair_replaces_a_newer_comment_that_records_none(self):
        blobs = f"{'1' * 40}..{'2' * 40}"
        self.comments(self.marked(6, run="1001"))
        for label, head_skill, env, writes in (
            ("pair matches", "2" * 40, {"POLICY_BLOBS": blobs}, 1),
            ("pair changed", "3" * 40, {"POLICY_BLOBS": blobs}, 0),
            ("nothing to record", "2" * 40, {"EXPECTED_PAIR": blobs}, 0),
        ):
            with self.subTest(label):
                (self.box.dir / "calls.jsonl").unlink(missing_ok=True)
                self.skill_pair(PR_HEAD, "1" * 40, head_skill)
                result = self.require_current_head(PR_HEAD, "main", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    [(w["method"], w["endpoint"]) for w in self.writes()],
                    [("PATCH", f"repos/{R}/issues/comments/6")] * writes,
                )

    def test_a_checked_pair_replaces_a_newer_comment_that_records_another(self):
        blobs = f"{'1' * 40}..{'2' * 40}"
        comment = self.marked(6, run="1001")
        comment["body"] = comment["body"].replace(
            "run=1001 -->", f"run=1001 policy={'1' * 40}..{'5' * 40} -->"
        )
        self.comments(comment)
        self.skill_pair(PR_HEAD, "1" * 40, "2" * 40)
        result = self.require_current_head(PR_HEAD, "main", POLICY_BLOBS=blobs)
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertEqual(
            (write["method"], write["endpoint"]),
            ("PATCH", f"repos/{R}/issues/comments/6"),
        )
        self.assertIn(f"run={RUN_ID} policy={blobs} -->", write["body"])

    def test_a_newer_comment_with_the_same_pair_wins_over_a_checked_pair(self):
        blobs = f"{'1' * 40}..{'2' * 40}"
        comment = self.marked(6, run="1001")
        comment["body"] = comment["body"].replace(
            "run=1001 -->", f"run=1001 policy={blobs} -->"
        )
        self.comments(comment)
        self.skill_pair(PR_HEAD, "1" * 40, "2" * 40)
        result = self.require_current_head(PR_HEAD, "main", POLICY_BLOBS=blobs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.pair_reads()), 1)
        self.assertIn("leaving its comment", result.stdout)
        self.assertEqual(self.writes(), [])

    def test_push_mode_never_replaces_a_newer_comment_nor_reads_the_pair(self):
        self.comments(self.marked(6, run="1001"))
        env = {**self.env, "POLICY_BLOBS": f"{'1' * 40}..{'2' * 40}"}
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [])
        self.assertEqual(
            [c["endpoint"] for c in self.box.calls()], [f"repos/{R}/issues/42/comments"]
        )

    def moved_head(self, skill):
        moved = "e" * 40
        self.skill_pair(moved, "1" * 40, skill)
        self.env["EXPECTED_PAIR"] = f"{'1' * 40}..{'2' * 40}"
        return self.require_current_head(moved, "main")

    def test_comments_after_a_move_that_keeps_the_skill_pair(self):
        result = self.moved_head("2" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.pair_reads()), 1)
        (write,) = self.writes()
        self.assertEqual(
            (write["method"], write["endpoint"]),
            ("POST", f"repos/{R}/issues/42/comments"),
        )
        self.assertIn(f"head={PR_HEAD} run={RUN_ID} -->", write["body"])

    def test_skips_a_move_that_changes_the_skill_pair(self):
        result = self.moved_head("3" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not commenting", result.stdout)
        self.assertEqual(self.writes(), [])

    def meta(self):
        return self.box.run(
            script("greenlight_policy_replay_comment.sh"), self.env, "--meta"
        )

    def test_meta_reads_the_bots_last_marked_comment(self):
        pair = f"{'1' * 40}..{'2' * 40}"
        with_pair = self.marked(6, run="1001")
        with_pair["body"] = with_pair["body"].replace(
            "run=1001 -->", f"run=1001 policy={pair} -->"
        )
        cases = (
            ((with_pair, self.marked(7, login="someone", run="9")), f"6 1001 {pair}\n"),
            ((self.marked(5, run="999"),), "5 999 \n"),
            ((self.marked(4),), "4 0 \n"),
            ((self.marked(3, login="someone", run="9"),), ""),
            ((), ""),
        )
        for comments, expected in cases:
            with self.subTest(expected):
                self.comments(*comments)
                result = self.meta()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
        self.assertEqual(self.writes(), [])

    def test_defaults_to_this_repo_and_actions_bot(self):
        self.box.responses["repos/pytorch/test-infra/issues/42/comments"] = {
            "stdout": [self.marked(8, login="github-actions[bot]")]
        }
        env = {"PR_NUMBER": "42", "HEAD_SHA": PR_HEAD}
        result = self.box.run(
            script("greenlight_policy_replay_comment.sh"), env, str(self.body)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = self.writes()
        self.assertEqual(
            write["endpoint"], "repos/pytorch/test-infra/issues/comments/8"
        )


class PostExternalCommentStepTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(self)
        self.step = load(REPLAY_WORKFLOW)["jobs"]["post-external-comment"]["steps"][-1]
        self.box.responses = {
            f"repos/{R}/issues/42/comments": {"stdout": []},
            f"repos/{R}/pulls/42": {
                "stdout": {
                    "state": "open",
                    "head": {"sha": PR_HEAD},
                    "base": {"ref": "main"},
                }
            },
            f"repos/{R}/compare/main...{PR_HEAD}": {
                "stdout": {"merge_base_commit": {"sha": MERGE_BASE}}
            },
            f"repos/{R}/contents/.github/greenlight?ref={MERGE_BASE}": {
                "stdout": [{"name": "SKILL.md", "type": "file", "sha": "1" * 40}]
            },
            f"repos/{R}/contents/.github/greenlight?ref={PR_HEAD}": {
                "stdout": [{"name": "SKILL.md", "type": "file", "sha": "2" * 40}]
            },
        }
        self.pair = f"{'1' * 40}..{'2' * 40}"

    def post(self, report, replay, comparable="1"):
        temp = self.box.dir / "temp"
        (temp / "greenlight-report").mkdir(parents=True, exist_ok=True)
        (temp / "greenlight-report" / "comment.md").write_text("the comparison\n")
        env = {
            "BOT_LOGIN": "pytorchgreenlight[bot]",
            "TARGET_REPO": R,
            "PR_NUMBER": "42",
            "HEAD_SHA": PR_HEAD,
            "REQUIRE_CURRENT_HEAD": "true",
            "COLLECT_RESULT": "success",
            "NO_CORPUS": "false",
            "REPORT_RESULT": report,
            "REPLAY_RESULT": replay,
            "COMPARABLE": comparable,
            "EXPECTED_PAIR": self.pair,
        }
        self.assertEqual(set(env), set(self.step["env"]) - {"GH_TOKEN"})
        result = self.box.run(self.step["run"], env, cwd=REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        (write,) = [c for c in self.box.calls() if c["method"] != "GET"]
        return write["body"]

    def test_records_the_pair_only_for_a_report_of_successful_replays(self):
        self.assertIn(f"policy={self.pair} -->", self.post("success", "success"))
        (self.box.dir / "calls.jsonl").unlink()
        body = self.post("success", "failure")
        self.assertNotIn("policy=", body)
        self.assertIn("the comparison", body)
        (self.box.dir / "calls.jsonl").unlink()
        body = self.post("failure", "failure", comparable="")
        self.assertNotIn("policy=", body)
        self.assertIn("replaying or comparing failed", body)

    def test_records_the_pair_only_when_some_pr_is_comparable(self):
        self.assertIn(f"policy={self.pair} -->", self.post("success", "success", "12"))
        for comparable in ("0", "", "01", "1x"):
            with self.subTest(comparable=comparable):
                (self.box.dir / "calls.jsonl").unlink()
                body = self.post("success", "success", comparable)
                self.assertNotIn("policy=", body)
                self.assertIn("the comparison", body)


class CollectAndReportScriptTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(self)
        self.env = {
            "BASE_SHA": TEST_INFRA_SHA,
            "HEAD_SHA": TEST_INFRA_SHA,
            "GREENLIGHT_REPLAY_SAMPLE_FRACTION": "0.2",
            "GREENLIGHT_REPLAY_SAMPLE_CAP": "10",
            "GREENLIGHT_REPLAY_SEED": "0",
            "GREENLIGHT_REPLAY_PARALLELISM": "1",
        }

    def collect(self, codes, **env):
        (self.box.dir / "python3_rc.json").write_text(json.dumps(codes))
        return self.box.run(
            script("greenlight_policy_replay_collect.sh"), {**self.env, **env}
        )

    def test_external_empty_corpus_sets_no_corpus(self):
        for module in (
            "torchci.greenlight_decisions",
            "torchci.greenlight_replay.collect",
        ):
            with self.subTest(module):
                self.box.output.write_text("")
                result = self.collect({module: 4}, TARGET_REPO=R)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.box.outputs(), {"no_corpus": "true"})

    def test_external_collects_once_for_the_repo(self):
        result = self.collect({}, TARGET_REPO=R)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.box.outputs(), {"no_corpus": "false"})
        calls = self.box.python_calls()
        self.assertEqual(len(calls), 2)
        for argv in calls:
            self.assertIn("--allow-empty-corpus", argv)
            self.assertEqual(argv[argv.index("--repo") + 1], R)

    def test_test_infra_mode_is_unchanged(self):
        result = self.collect({"torchci.greenlight_decisions": 4})
        self.assertEqual(result.returncode, 4)
        self.assertNotIn("no_corpus", self.box.outputs())
        self.box.output.write_text("")
        result = self.collect({})
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.box.python_calls()[1:]
        self.assertEqual(len(calls), 3)
        self.assertTrue(all("--repo" not in argv for argv in calls))

    def report(self):
        env = {
            "PR_NUMBER": "42",
            "BASE_SHA": MERGE_BASE,
            "HEAD_SHA": PR_HEAD,
            "REPLICATES": "[1]",
            "TARGET_REPO": R,
            "HARNESS_SHA": TEST_INFRA_SHA,
            "REPORT_DIR": str(self.box.dir / "report"),
        }
        return self.box.run(script("greenlight_policy_replay_report.sh"), env)

    def test_external_report_leaves_the_comment_for_the_app(self):
        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        (argv,) = self.box.python_calls()
        self.assertEqual(argv[argv.index("--policy-repo") + 1], R)
        self.assertEqual(argv[argv.index("--harness-sha") + 1], TEST_INFRA_SHA)
        self.assertIn("--summary", argv)
        self.assertEqual(self.box.outputs(), {"comparable": "1"})
        self.assertEqual(
            (self.box.dir / "report" / "comment.md").read_text(),
            "rendered comparison\n",
        )
        self.assertEqual(self.box.calls(), [])

    def test_external_report_outputs_the_comparable_count(self):
        for summary, expected in (
            ('{"comparable": 0}', "0"),
            ('{"comparable": 37}', "37"),
            ('{"comparable": -1}', None),
            ('{"comparable": 1.5}', None),
            ('{"comparable": "2"}', None),
            ("{}", None),
            ("not json", None),
        ):
            with self.subTest(summary=summary):
                self.box.output.write_text("")
                (self.box.dir / "compare_summary").write_text(summary)
                result = self.report()
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.box.outputs(), {})
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.box.outputs(), {"comparable": expected})


class DispatchWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(self)
        self.steps = load(DISPATCH_WORKFLOW)["jobs"]["dispatch"]["steps"]
        self.env = {
            "GITHUB_REPOSITORY": R,
            "IN_HEAD_SHA": PR_HEAD,
            "IN_PR_NUMBER": "",
            "IN_HEAD_OWNER": "",
            "IN_HEAD_BRANCH": "",
        }

    def find(self, **env):
        return self.box.run(self.steps[0]["run"], {**self.env, **env})

    def test_passes_a_numbered_pr_through_without_reading_it(self):
        result = self.find(IN_PR_NUMBER="42")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.box.outputs(), {"pr_number": "42"})
        self.assertEqual(self.box.calls(), [])

    def test_refuses_malformed_inputs(self):
        for env in (
            {"IN_HEAD_SHA": "main", "IN_PR_NUMBER": "42"},
            {"IN_PR_NUMBER": "042"},
            {"IN_PR_NUMBER": "42; x"},
        ):
            with self.subTest(env):
                result = self.find(**env)
                self.assertEqual(result.returncode, 1)
                self.assertIn("::error::", result.stdout)
                self.assertEqual(self.box.outputs(), {})
                self.assertEqual(self.box.calls(), [])

    def test_finds_a_fork_pr_by_its_head(self):
        self.box.responses[f"repos/{R}/pulls"] = {
            "stdout": [
                {"number": 41, "head": {"sha": "e" * 40}},
                {"number": 42, "head": {"sha": PR_HEAD}},
            ]
        }
        for branch in ("fix/policy", "greenlight/policy=v2", "a#b&c?d+e,f", "x" * 255):
            with self.subTest(branch):
                self.box.output.write_text("")
                (self.box.dir / "calls.jsonl").unlink(missing_ok=True)
                result = self.find(IN_HEAD_OWNER="someone", IN_HEAD_BRANCH=branch)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.box.outputs(), {"pr_number": "42"})
                (call,) = self.box.calls()
                self.assertEqual(
                    call["fields"],
                    [
                        "state=open",
                        "base=main",
                        f"head=someone:{branch}",
                        "per_page=100",
                    ],
                )

    def test_skips_an_unusable_head_or_an_ambiguous_match(self):
        self.box.responses[f"repos/{R}/pulls"] = {
            "stdout": [
                {"number": 41, "head": {"sha": PR_HEAD}},
                {"number": 42, "head": {"sha": PR_HEAD}},
            ]
        }
        cases = {
            "no owner": {"IN_HEAD_BRANCH": "fix"},
            "bad owner": {"IN_HEAD_OWNER": "some one", "IN_HEAD_BRANCH": "fix"},
            "empty branch": {"IN_HEAD_OWNER": "someone"},
            "blank branch": {"IN_HEAD_OWNER": "someone", "IN_HEAD_BRANCH": "   "},
            "control character": {
                "IN_HEAD_OWNER": "someone",
                "IN_HEAD_BRANCH": "fix\n::error::x",
            },
            "too long": {"IN_HEAD_OWNER": "someone", "IN_HEAD_BRANCH": "x" * 256},
            "two matches": {"IN_HEAD_OWNER": "someone", "IN_HEAD_BRANCH": "fix"},
        }
        for label, env in cases.items():
            with self.subTest(label):
                self.box.output.write_text("")
                result = self.find(**env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("::notice::", result.stdout)
                self.assertEqual(self.box.outputs(), {})

    def post(self, status, response):
        token = "header.payload.signature"
        (self.box.dir / "curl.json").write_text(
            json.dumps({"token": token, "status": status, "response": response})
        )
        env = {
            "PR_NUMBER": "42",
            "HEAD_SHA": PR_HEAD,
            "ENDPOINT": self.steps[1]["env"]["ENDPOINT"],
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.invalid/?x=1",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token",
        }
        result = self.box.run(self.steps[1]["run"], env)
        self.assertNotIn(token, result.stdout.replace(f"::add-mask::{token}", ""))
        return result

    def test_posts_the_contract_body(self):
        result = self.post(202, {"dispatched": True})
        self.assertEqual(result.returncode, 0, result.stderr)
        post = json.loads((self.box.dir / "post.json").read_text())
        self.assertEqual(
            post["url"], "https://hud.pytorch.org/api/greenlight/policy-replay"
        )
        self.assertEqual(
            json.loads(post["body"]), {"pr_number": 42, "head_sha": PR_HEAD}
        )
        self.assertIn("Content-Type: application/json", post["headers"])
        self.assertIn("Authorization: Bearer header.payload.signature", post["headers"])

    def test_skip_is_a_notice_and_errors_fail(self):
        result = self.post(
            200, {"dispatched": False, "skipped": True, "reason": "pr_not_found"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "::notice::HUD did not start a policy replay for #42: pr_not_found",
            result.stdout,
        )
        result = self.post(403, {"error": "forbidden"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::HUD answered HTTP 403", result.stdout)

    def test_refuses_without_id_token_permission(self):
        result = self.box.run(
            self.steps[1]["run"],
            {"PR_NUMBER": "42", "HEAD_SHA": PR_HEAD, "ENDPOINT": "https://x.invalid"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("id-token: write", result.stdout)


if __name__ == "__main__":
    unittest.main()
