import { sameReviewDiff } from "lib/prReview/sameReviewDiff";
import nock from "nock";
import { Octokit } from "octokit";

const reader = new Octokit({
  retry: { enabled: false },
  throttle: { enabled: false },
});
const reviewed = { base_sha: "aaaa", head_sha: "bbbb" };
const current = { base_sha: "cccc", head_sha: "dddd" };
const diff = `diff --git a/foo b/foo
index 1234567..abcdef0 100644
--- a/foo
+++ b/foo
@@ -8,2 +8,2 @@ function foo()
 context
-old
+new
`;
const mode = `diff --git a/run b/run
old mode 100644
new mode 100755
`;

beforeAll(() => nock.disableNetConnect());
afterAll(() => nock.enableNetConnect());
afterEach(() => {
  const pending = nock.pendingMocks();
  nock.cleanAll();
  expect(pending).toEqual([]);
});

function compare({ base_sha, head_sha } = reviewed) {
  return nock("https://api.github.com")
    .matchHeader("accept", "application/vnd.github.diff")
    .get(`/repos/pytorch/pytorch/compare/${base_sha}...${head_sha}`);
}

function same(next = current) {
  return sameReviewDiff(reader, "pytorch", "pytorch", reviewed, next);
}

test("a message-only push keeps the same patch", async () => {
  const amended = { ...reviewed, head_sha: current.head_sha };
  compare().reply(200, diff);
  compare(amended).reply(200, diff);
  expect(await same(amended)).toBe(true);
});

test("a clean rebase or lower ghstack update can change both blob IDs", async () => {
  const patch =
    diff + "@@ -20 +20 @@\n-a\n+b\n\\ No newline at end of file\n" + mode;
  compare().reply(200, patch);
  compare(current).reply(
    200,
    patch.replace("1234567..abcdef0", "deadbee..7654321"),
    {
      "Content-Type": "application/vnd.github.diff",
    }
  );
  expect(await same()).toBe(true);
});

test.each([
  ["conflict resolution", diff.replace("+new", "+resolved")],
  ["removed line", diff.replace("-old", "-other")],
  ["whitespace", diff.replace("+new", "+new ")],
  ["line ending", diff.replace("+new", "+new\r")],
  ["context", diff.replace(" context", " different")],
  ["moved hunk", diff.replace("-8,2 +8,2", "-9,2 +9,2")],
  ["path", diff.replace(/foo/g, "bar")],
  ["index mode", diff.replace("100644", "100755")],
  ["mode-only change", diff + mode],
  ["missing newline", diff + "\\ No newline at end of file\n"],
])("requires review for a changed %s", async (_, changed) => {
  compare().reply(200, diff);
  compare(current).reply(200, changed);
  expect(await same()).toBe(false);
});

test("a new text file has a zero-length old range", async () => {
  const added = `diff --git a/bar b/bar
new file mode 100644
index 0000000..1234567
--- /dev/null
+++ b/bar
@@ -0,0 +1 @@
+text
`;
  compare().reply(200, diff + added);
  compare(current).reply(200, diff + added);
  expect(await same()).toBe(true);
});

test("index-like text inside the patch is significant", async () => {
  const patch = diff.replace("+new", "+new\rindex 123..456");
  compare().reply(200, patch);
  compare(current).reply(200, patch.replace("123..456", "abc..def"));
  expect(await same()).toBe(false);
});

test.each([
  ["empty diff", ""],
  [
    "binary file",
    diff + "diff --git a/x b/x\nBinary files a/x and b/x differ\n",
  ],
  ["binary patch", "diff --git a/x b/x\nGIT binary patch\nliteral 3\nabc\n"],
  ["omitted file body", diff + "diff --git a/x b/x\nindex 123..456 100644\n"],
  ["partial line", diff.slice(0, -1)],
  ["partial hunk", diff.slice(0, -5)],
  ["truncation marker", diff + "... truncated ...\n"],
  ["lossy decoding", diff.replace("new", "\uFFFD")],
  ["file limit", diff.repeat(300)],
  ["size limit", diff.replace("new", "x".repeat(500_000))],
])("fails closed on %s", async (_, body) => {
  compare().reply(200, body);
  expect(await same()).toBe(false);
});

test("a partial response cannot establish equivalence even for valid hunks", async () => {
  compare().reply(200, diff);
  compare(current).reply(206, diff);
  expect(await same()).toBe(false);
});

test.each([
  ["content-range", "bytes 0-99/200"],
  ["link", '<https://api.github.com/next>; rel="next"'],
  ["x-github-truncated", "true"],
])("rejects a complete-looking prefix with %s", async (name, value) => {
  compare().reply(200, diff, { [name]: value });
  expect(await same()).toBe(false);
});

test.each([404, 406, 409, 413, 422])(
  "unavailable old diff (%i) requires review",
  async (status) => {
    compare().reply(status);
    expect(await same()).toBe(false);
  }
);

test.each([403, 429, 503])(
  "propagates API failures (%i) for retry",
  async (status) => {
    compare().reply(200, diff);
    compare(current).reply(status);
    await expect(same()).rejects.toMatchObject({ status });
  }
);
