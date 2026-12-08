import { getFailureMessage, getMessage } from "lib/GeneralUtils";
import nock from "nock";
import * as probot from "probot";
import pytorchBot from "../lib/bot/pytorchBot";
import PytorchBotHandler, {
  PytorchbotParams,
  SHIPIT_MERGE_LOGIN,
} from "../lib/bot/pytorchBotHandler";
import * as clickhouse from "../lib/clickhouse";
import { handleScope, requireDeepCopy } from "./common";
import * as utils from "./utils";

nock.disableNetConnect();

describe("merge-bot", () => {
  let probot: probot.Probot;

  beforeEach(() => {
    probot = utils.testProbot();
    probot.load(pytorchBot);
    utils.mockConfig("pytorch-probot.yml", "mergebot: True");
    jest
      .spyOn(clickhouse, "queryClickhouseSaved")
      .mockImplementation(() => Promise.resolve([{ workflow_name: "pull" }]));
  });

  afterEach(() => {
    nock.cleanAll();
    jest.restoreAllMocks();
  });

  test("random pr comment no reaction", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    const scope = nock("https://api.github.com");
    await probot.receive(event);
    handleScope(scope);
  });

  test("random issue comment no event", async () => {
    const event = requireDeepCopy("./fixtures/issue_comment.json");
    const scope = nock("https://api.github.com");
    await probot.receive(event);
    handleScope(scope);
  });

  test("random pull request review no event", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_review.json");
    const scope = nock("https://api.github.com");
    await probot.receive(event);
    handleScope(scope);
  });

  test("quoted merge/revert command no event", async () => {
    const merge_event = requireDeepCopy("./fixtures/issue_comment.json");
    merge_event.payload.comment.body = "> @pytorchbot merge";
    const revert_event = requireDeepCopy("./fixtures/issue_comment.json");
    revert_event.payload.comment.body = "> @pytorchbot revert";
    const rebase_event = requireDeepCopy("./fixtures/issue_comment.json");
    rebase_event.payload.comment.body = "> @pytorchbot rebase";
    const scope = nock("https://api.github.com");
    await probot.receive(merge_event);
    await probot.receive(revert_event);
    await probot.receive(rebase_event);
    handleScope(scope);
  });

  test("no space no event", async () => {
    const merge_event = requireDeepCopy("./fixtures/issue_comment.json");
    merge_event.payload.comment.body = "> @pytorchbotmerge";
    const revert_event = requireDeepCopy("./fixtures/issue_comment.json");
    revert_event.payload.comment.body = "> @pytorchmergebotrevert";
    const rebase_event = requireDeepCopy("./fixtures/issue_comment.json");
    rebase_event.payload.comment.body = "> @pytorchbotrebase";
    const scope = nock("https://api.github.com");
    await probot.receive(merge_event);
    await probot.receive(revert_event);
    await probot.receive(rebase_event);
    handleScope(scope);
  });

  test("merge command on issue triggers confused reaction", async () => {
    const event = requireDeepCopy("./fixtures/issue_comment.json");
    event.payload.comment.body = "@pytorchbot merge";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {});
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge command on pytorch/pytorch pull request triggers label, dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/labels`, (body) => {
        expect(JSON.stringify(body)).toContain(`"labels":["ciflow/trunk"]`);
        return true;
      })
      .reply(200, {})
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {})
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, requireDeepCopy("./fixtures/pull_request_reviews.json"));

    const additionalScopes = [
      utils.mockPermissions(
        `${owner}/${repo}`,
        event.payload.issue.user.login,
        "write"
      ),
    ];

    await probot.receive(event);
    handleScope(scope);
    handleScope(additionalScopes);
  });

  test("merge command with multiple spaces on pytorch/pytorch pull request triggers", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot                    merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/labels`, (body) => {
        expect(JSON.stringify(body)).toContain(`"labels":["ciflow/trunk"]`);
        return true;
      })
      .reply(200, {})
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {})
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, requireDeepCopy("./fixtures/pull_request_reviews.json"));

    const additionalScopes = [
      utils.mockPermissions(
        `${owner}/${repo}`,
        event.payload.issue.user.login,
        "write"
      ),
    ];

    await probot.receive(event);
    handleScope(scope);
    handleScope(additionalScopes);
  });

  test("merge command on pytorch/pytorch pull request does not trigger dispatch if no write permissions for label", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, requireDeepCopy("./fixtures/pull_request_reviews.json"))
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `author doesn't have permissions to run those`
        );
        return true;
      })
      .reply(200, {});
    const additionalScopes = [
      utils.mockGetPR(`${owner}/${repo}`, pr_number, {
        head: { sha: "randomsha" },
      }),
      utils.mockApprovedWorkflowRuns(`${owner}/${repo}`, "randomsha", false),
      utils.mockPermissions(
        `${owner}/${repo}`,
        event.payload.issue.user.login,
        "read"
      ),
    ];

    await probot.receive(event);
    handleScope(scope);
    handleScope(additionalScopes);
  });

  test("merge command on pull request triggers dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge -f on pull request triggers permission checks, dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f '[MINOR] Fix lint'";
    event.payload.repository.owner.login = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"force":true}}`
        );
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge -f with a minimal acceptable message (2 words)", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f 'Fix lint'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"force":true}}`
        );
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("reject merge -f without a reason", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "@pytorchbot merge: error: argument -f/--force: expected one argument"
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("reject merge -f without write access", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f 'cuz I want to'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("You are not authorized");
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("reject merge -f with an empty reason", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f ''";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "You need to provide a reason for using force merge"
        );
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("reject merge -f with a too short reason (< 2 words)", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f 'YOLO'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "You need to provide a reason for using force merge"
        );
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge -i command on pull request triggers dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -i";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"ignore_current":true}}`
        );
        return true;
      })
      .reply(200, {});
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge -i command on pull request triggers error without write permissions", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -i";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const default_branch = event.payload.repository.default_branch;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "only allowed for users with write permissions"
        );
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge -ic command on pull request returns deprecation message and fails", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -ic";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("deprecated");
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge this command raises an error", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge this";
    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("error: unrecognized arguments");
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("revert command w/o explanation on pull request triggers comment only", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot revert";
    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "the following arguments are required"
        );
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("revert command on HUD", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    const msg = getMessage(
      "this is breaking stuff on trunk",
      "nosignal",
      getFailureMessage(
        {
          sha: "sha",
          time: "",
          commitUrl: "",
          commitTitle: "",
          commitMessageBody: "",
          author: "randomPerson",
          authorUrl: "",
          prNum: 5,
          diffNum: null,
        },
        []
      )
    );
    event.payload.comment.body = msg;

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-revert","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });
  test("revert command w/ explanation on pull request triggers dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    const reason =
      "--breaks master: " +
      "https://hud.pytorch.org/pytorch/pytorch/main/1?name_filter=trunk%20/%20ios-12-5-1-x86-64-coreml%20/%20build";

    event.payload.comment.body = `@pytorchbot revert -m='${reason}' -c landrace`;

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-revert","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"reason":"${reason.replace(
            /\n/g,
            "\\n"
          )}"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase command on pull request triggers dispatch and like", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase";
    event.payload.comment.user.login = "clee2000";
    event.payload.issue.user.login = "random";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain(`{"content":"+1"}`);
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-rebase","client_payload":{"pr_num":${pr_number}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase to viable/strict", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase -s";
    event.payload.comment.user.login = "random1";
    event.payload.issue.user.login = "random2";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain(`{"content":"+1"}`);
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-rebase","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"branch":"viable/strict"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase to any branch", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase -b randombranch";
    event.payload.comment.user.login = "random1";
    event.payload.issue.user.login = "random2";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain(`{"content":"+1"}`);
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-rebase","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"branch":"randombranch"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("merge fail because mutually exclusive options", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -i -f '[MINOR] Fix lint'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "@pytorchbot merge: error: argument -f/--force: not allowed with argument -i/--ignore-current"
        );
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("merge fail because mutually exclusive options without force merge reason", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -i -f";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "@pytorchbot merge: error: argument -f/--force: expected one argument"
        );
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase fail because -b and -s", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase -b randombranch -s";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "@pytorchbot rebase: error: argument -s/--stable: not allowed with argument -b/--branch"
        );
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase does not have permissions", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase";
    event.payload.comment.user.login = "random1";
    event.payload.issue.user.login = "random2";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const default_branch = event.payload.repository.default_branch;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" })
      .get(
        `/repos/${owner}/${repo}/commits?author=${event.payload.comment.user.login}&sha=${default_branch}&per_page=1`
      )
      .reply(200, [])
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "You don't have permissions to rebase this PR"
        );
        return true;
      })
      .reply(200);

    await probot.receive(event);

    handleScope(scope);
  });

  test("rebase no write permissions but has committed before", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot rebase";
    event.payload.comment.user.login = "random1";
    event.payload.issue.user.login = "random2";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const default_branch = event.payload.repository.default_branch;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" })
      .get(
        `/repos/${owner}/${repo}/commits?author=${event.payload.comment.user.login}&sha=${default_branch}&per_page=1`
      )
      .reply(200, [{}])
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain(`{"content":"+1"}`);
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-rebase","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"branch":"viable/strict"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("merge this pull request review triggers dispatch and +1 comment in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_review.json");
    event.payload.pull_request.user.login = "randomuser";
    event.payload.review.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.pull_request.number;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain('{"body":"+1"}');
        return true;
      })
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":`
        );
        return true;
      })
      .reply(200, {})
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, requireDeepCopy("./fixtures/pull_request_reviews.json"));

    await probot.receive(event);

    handleScope(scope);
  });

  test("Revert pull request review triggers dispatch and +1 comment", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_review.json");
    event.payload.pull_request.user.login = "randomuser";
    event.payload.review.body =
      "@pytorchbot revert -m 'this is a bad pr' -c 'nosignal'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.pull_request.number;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain('{"body":"+1"}');
        return true;
      })
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-revert","client_payload":{"pr_num":${pr_number},"comment_id":`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("merge with ignore current flag using CLI", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchmergebot merge -i";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"ignore_current":true}}`
        );
        return true;
      })
      .reply(200, {});
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge with land checks using CLI in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchmergebot merge";
    event.payload.repository.owner.login = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {})
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, requireDeepCopy("./fixtures/pull_request_reviews.json"));
    await probot.receive(event);

    handleScope(scope);
  });

  test("merge using CLI + other content in comment", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = `esome text
@pytorchbot merge

some other text lol
`;

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {});
    await probot.receive(event);
    handleScope(scope);
  });

  test("force merge using CLI", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -f '[MINOR] Fix lint'";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"force":true}}`
        );
        return true;
      })
      .reply(200, {})
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" });

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge rebase default", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -r";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"rebase":"viable/strict"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge rebase main", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -r main";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "write" })
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"rebase":"main"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge rebase no permissions", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -r";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const default_branch = event.payload.repository.default_branch;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" })
      .get(
        `/repos/${owner}/${repo}/commits?author=${event.payload.comment.user.login}&sha=${default_branch}&per_page=1`
      )
      .reply(200, [])
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "You don't have permissions to rebase this PR since"
        );
        return true;
      })
      .reply(200)
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge rebase no write permissions but has committed before", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -r";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const default_branch = event.payload.repository.default_branch;

    const scope = nock("https://api.github.com")
      .get(
        `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
      )
      .reply(200, { permission: "read" })
      .get(
        `/repos/${owner}/${repo}/commits?author=${event.payload.comment.user.login}&sha=${default_branch}&per_page=1`
      )
      .reply(200, [{}])
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"rebase":"viable/strict"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("merge rebase invalid branch", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge -r something";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "@pytorchbot merge: error: argument -r/--rebase: invalid choice: 'something' (choose from 'viable/strict', 'main')"
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  });

  test("help using CLI", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = `@pytorchbot --help`;
    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;

    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("# PyTorchBot Help");
        return true;
      })
      .reply(200);

    await probot.receive(event);
    handleScope(scope);
  });

  async function handleRevertTest(commentBody: string, reason: string) {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = commentBody;

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-revert","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"reason":"${reason}"}}`
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);
    handleScope(scope);
  }
  test("revert using @pytorchmergebot CLI", async () => {
    const reason = "this is breaking test_meta";
    await handleRevertTest(
      '@pytorchmergebot revert -m="' + reason + '" -c="ghfirst"',
      reason
    );
  });

  test("revert using CLI", async () => {
    const reason = "this is breaking test_meta";
    await handleRevertTest(
      '@pytorchbot revert -m="' + reason + '" -c="ghfirst"',
      reason
    );
  });

  test("Random commands won't trigger CLI", async () => {
    const eventCantMerge = requireDeepCopy(
      "./fixtures/pull_request_comment.json"
    );
    const eventWithQuotes = requireDeepCopy(
      "./fixtures/pull_request_comment.json"
    );
    const eventQuoted = requireDeepCopy("./fixtures/pull_request_comment.json");
    const testCommand = requireDeepCopy("./fixtures/pull_request_comment.json");

    eventCantMerge.payload.comment.body = "Can't merge closed PR #77376";
    eventWithQuotes.payload.comment.body = `"@pytorchbot merge" use this command`;
    eventQuoted.payload.comment.body = `> @pytorchbot merge -f`;

    const scope = nock("https://api.github.com");
    await probot.receive(eventCantMerge);
    await probot.receive(eventWithQuotes);
    await probot.receive(eventQuoted);

    handleScope(scope);
  });

  test("A PR with only requested changes doesn't trigger the merge workflow in PyTorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests = requireDeepCopy(
      "./fixtures/pull_request_reviews.json"
    );
    pull_requests[0].state = "CHANGES_REQUESTED";
    pull_requests[2].state = "CHANGES_REQUESTED";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "This PR has pending changes requested"
        );
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("An approval with changes requested doesn't trigger the merge workflow in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests = requireDeepCopy(
      "./fixtures/pull_request_reviews.json"
    );
    pull_requests[0].state = "CHANGES_REQUESTED";
    pull_requests[1].state = "APPROVED";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "This PR has pending changes requested"
        );
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("A PR with an approval and a dismissed changes requested does trigger the merge workflow in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests = requireDeepCopy(
      "./fixtures/pull_request_reviews.json"
    );
    // First review requests changes
    pull_requests[0].state = "CHANGES_REQUESTED";
    pull_requests[0].submitted_at = "2024-01-01T00:00:00Z";
    // Later review approves
    pull_requests[1].state = "APPROVED";
    pull_requests[1].submitted_at = "2024-01-02T00:00:00Z";
    // First review is dismissed
    pull_requests[0].state = "DISMISSED";
    pull_requests[0].submitted_at = "2024-01-03T00:00:00Z";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"+1"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
        expect(JSON.stringify(body)).toContain(
          `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
        );
        return true;
      })
      .reply(200, {});
    await probot.receive(event);

    handleScope(scope);
  });

  describe("merge -i from ShipIt and the automated review", () => {
    // A human approval followed by the automated review requesting changes,
    // the state of a co-dev PR whose Phabricator diff landed past that review.
    function reviewsWithAutomatedChangesRequested() {
      const reviews = requireDeepCopy("./fixtures/pull_request_reviews.json");
      reviews[0].state = "APPROVED";
      reviews[0].submitted_at = "2024-01-01T00:00:00Z";
      reviews[1].user.login = "github-actions[bot]";
      reviews[1].state = "CHANGES_REQUESTED";
      reviews[1].submitted_at = "2024-01-02T00:00:00Z";
      return [reviews[0], reviews[1]];
    }

    function mergeEvent(body: string, commenter: string) {
      const event = requireDeepCopy("./fixtures/pull_request_comment.json");
      event.payload.comment.body = body;
      event.payload.comment.user.login = commenter;
      event.payload.repository.owner.login = "pytorch";
      return event;
    }

    async function expectRefused(
      event: any,
      reviews: any[],
      perm?: string,
      reason = "This PR has pending changes requested"
    ) {
      const owner = event.payload.repository.owner.login;
      const repo = event.payload.repository.name;
      const pr_number = event.payload.issue.number;
      const comment_number = event.payload.comment.id;
      const scope = nock("https://api.github.com")
        .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
        .reply(200, reviews);
      if (perm) {
        scope
          .get(
            `/repos/${owner}/${repo}/collaborators/${event.payload.comment.user.login}/permission`
          )
          .reply(200, { permission: perm });
      }
      scope
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"confused"}');
            return true;
          }
        )
        .reply(200, {})
        .post(
          `/repos/${owner}/${repo}/issues/${pr_number}/comments`,
          (body) => {
            expect(JSON.stringify(body)).toContain(reason);
            return true;
          }
        )
        .reply(200);
      await probot.receive(event);
      handleScope(scope);
    }

    test("ShipIt's merge -i ignores the automated review's changes requested", async () => {
      const event = mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN);
      const owner = event.payload.repository.owner.login;
      const repo = event.payload.repository.name;
      const pr_number = event.payload.issue.number;
      const comment_number = event.payload.comment.id;
      const scope = nock("https://api.github.com")
        .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
        .reply(200, reviewsWithAutomatedChangesRequested())
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"+1"}');
            return true;
          }
        )
        .reply(200, {})
        .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
          expect(JSON.stringify(body)).toContain(
            `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"ignore_current":true}}`
          );
          return true;
        })
        .reply(200, {});
      await probot.receive(event);
      handleScope(scope);
    });

    test("ShipIt's merge -i still counts an approval from the automated review", async () => {
      const event = mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN);
      const reviews = reviewsWithAutomatedChangesRequested();
      reviews[1].state = "APPROVED";
      const owner = event.payload.repository.owner.login;
      const repo = event.payload.repository.name;
      const pr_number = event.payload.issue.number;
      const comment_number = event.payload.comment.id;
      const scope = nock("https://api.github.com")
        .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
        .reply(200, [reviews[1]])
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"+1"}');
            return true;
          }
        )
        .reply(200, {})
        .post(`/repos/${owner}/${repo}/dispatches`)
        .reply(200, {});
      await probot.receive(event);
      handleScope(scope);
    });

    test("ShipIt's merge -i does not revive an earlier automated approval", async () => {
      const reviews = reviewsWithAutomatedChangesRequested();
      reviews[0].user.login = "github-actions[bot]";
      await expectRefused(
        mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN),
        reviews,
        undefined,
        "This PR needs to be approved by an authorized maintainer before merge."
      );
    });

    test("ShipIt's merge -i is refused when a human also requested changes", async () => {
      const reviews = reviewsWithAutomatedChangesRequested();
      const human = requireDeepCopy("./fixtures/pull_request_reviews.json")[2];
      human.user.login = "some-maintainer";
      human.state = "CHANGES_REQUESTED";
      human.submitted_at = "2024-01-03T00:00:00Z";
      await expectRefused(
        mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN),
        [...reviews, human]
      );
    });

    test("ShipIt's plain merge is still refused for the automated review", async () => {
      await expectRefused(
        mergeEvent("@pytorchbot merge", SHIPIT_MERGE_LOGIN),
        reviewsWithAutomatedChangesRequested()
      );
    });

    test("A human's merge -i is still refused for the automated review", async () => {
      await expectRefused(
        mergeEvent("@pytorchbot merge -i", "some-maintainer"),
        reviewsWithAutomatedChangesRequested(),
        "write"
      );
    });

    test("ShipIt's merge -i is still refused for a human's changes requested", async () => {
      const reviews = reviewsWithAutomatedChangesRequested();
      reviews[1].user.login = "some-maintainer";
      await expectRefused(
        mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN),
        reviews
      );
    });

    describe("posted by the PR review App on pytorch/pytorch", () => {
      // The App reviews with author_association NONE, which reviewApproval
      // honors only on pytorch/pytorch.
      function appReviews() {
        const reviews = reviewsWithAutomatedChangesRequested();
        reviews[1].user.login = "pytorch-pr-review[bot]";
        reviews[1].author_association = "NONE";
        return reviews;
      }

      function pytorchEvent(body: string, commenter: string) {
        const event = mergeEvent(body, commenter);
        event.payload.repository.name = "pytorch";
        return event;
      }

      test("ShipIt's merge -i ignores the App's changes requested", async () => {
        const event = pytorchEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN);
        const owner = event.payload.repository.owner.login;
        const repo = event.payload.repository.name;
        const pr_number = event.payload.issue.number;
        const comment_number = event.payload.comment.id;
        const scope = nock("https://api.github.com")
          .get(
            `/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`
          )
          .reply(200, appReviews())
          .post(`/repos/${owner}/${repo}/issues/${pr_number}/labels`)
          .reply(200, {})
          .post(
            `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
            (body) => {
              expect(JSON.stringify(body)).toContain('{"content":"+1"}');
              return true;
            }
          )
          .reply(200, {})
          .post(`/repos/${owner}/${repo}/dispatches`, (body) => {
            expect(JSON.stringify(body)).toContain(
              `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number},"ignore_current":true}}`
            );
            return true;
          })
          .reply(200, {});
        const permissions = utils.mockPermissions(
          `${owner}/${repo}`,
          event.payload.issue.user.login,
          "write"
        );
        await probot.receive(event);
        handleScope(scope);
        handleScope(permissions);
      });

      test("A plain merge is refused for the App's changes requested", async () => {
        await expectRefused(
          pytorchEvent("@pytorchbot merge", SHIPIT_MERGE_LOGIN),
          appReviews()
        );
      });

      test("A human's merge -i is refused for the App's changes requested", async () => {
        await expectRefused(
          pytorchEvent("@pytorchbot merge -i", "some-maintainer"),
          appReviews(),
          "write"
        );
      });

      test("Off pytorch/pytorch, ShipIt's merge -i does not ignore the App's changes requested", async () => {
        const reviews = appReviews();
        reviews[1].author_association = "CONTRIBUTOR";
        await expectRefused(
          mergeEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN),
          reviews
        );
      });

      test("The App's changes requested also drops an earlier GitHub Actions approval", async () => {
        const reviews = appReviews();
        reviews[0].user.login = "github-actions[bot]";
        await expectRefused(
          pytorchEvent("@pytorchbot merge -i", SHIPIT_MERGE_LOGIN),
          reviews,
          undefined,
          "This PR needs to be approved by an authorized maintainer before merge."
        );
      });
    });
  });

  describe("a merge_rules.yaml approval and the automated review", () => {
    const RULES = `
- name: Core
  patterns: ["*"]
  approved_by: [huydhn]
`;

    function mergeEvent() {
      const event = requireDeepCopy("./fixtures/pull_request_comment.json");
      event.payload.comment.body = "@pytorchbot merge";
      event.payload.repository.owner.login = "pytorch";
      event.payload.repository.name = "pytorch";
      return event;
    }

    // huydhn approves, then the automated review requests changes.
    function reviews(approver = "huydhn") {
      const all = requireDeepCopy("./fixtures/pull_request_reviews.json");
      all[0].user.login = approver;
      all[0].state = "APPROVED";
      all[0].submitted_at = "2024-01-01T00:00:00Z";
      all[1].user.login = "github-actions[bot]";
      all[1].state = "CHANGES_REQUESTED";
      all[1].submitted_at = "2024-01-02T00:00:00Z";
      all[1].body = "<!-- hardened-pr-review -->\n**Automated review**";
      return [all[0], all[1]];
    }

    function mockRules(event: any, rules: number | string = RULES) {
      const scope = nock("https://api.github.com")
        .get(
          `/repos/pytorch/pytorch/pulls/${event.payload.issue.number}/reviews?per_page=100`
        )
        .reply(200, event.reviews ?? reviews(event.approver))
        .get(
          `/repos/pytorch/pytorch/pulls/${event.payload.issue.number}/files?per_page=100`
        )
        .reply(200, [{ filename: "torch/x.py" }]);
      const contents = scope.get(
        "/repos/pytorch/pytorch/contents/.github%2Fmerge_rules.yaml"
      );
      if (typeof rules === "number") {
        contents.reply(rules);
      } else {
        contents.reply(200, {
          content: Buffer.from(rules).toString("base64"),
        });
      }
      return scope;
    }

    function mockRefused(event: any) {
      return nock("https://api.github.com")
        .post(
          `/repos/pytorch/pytorch/issues/comments/${event.payload.comment.id}/reactions`,
          (body) => {
            expect(body).toMatchObject({ content: "confused" });
            return true;
          }
        )
        .reply(200, {})
        .post(
          `/repos/pytorch/pytorch/issues/${event.payload.issue.number}/comments`,
          (body) => {
            expect(JSON.stringify(body)).toContain(
              "This PR has pending changes requested"
            );
            return true;
          }
        )
        .reply(200);
    }

    test.each([
      ["github-actions[bot]", "CONTRIBUTOR"],
      ["pytorch-pr-review[bot]", "NONE"],
    ])(
      "lets the merge past %s's changes requested",
      async (login, association) => {
        const event = mergeEvent();
        event.reviews = reviews();
        event.reviews[1].user.login = login;
        event.reviews[1].author_association = association;
        const pr_number = event.payload.issue.number;
        const comment_number = event.payload.comment.id;
        const scopes = [
          mockRules(event),
          nock("https://api.github.com")
            .post(`/repos/pytorch/pytorch/issues/${pr_number}/labels`)
            .reply(200, {})
            .post(
              `/repos/pytorch/pytorch/issues/comments/${comment_number}/reactions`,
              (body) => {
                expect(body).toMatchObject({ content: "+1" });
                return true;
              }
            )
            .reply(200, {})
            .post(`/repos/pytorch/pytorch/dispatches`, (body) => {
              expect(JSON.stringify(body)).toContain(
                `{"event_type":"try-merge","client_payload":{"pr_num":${pr_number},"comment_id":${comment_number}}}`
              );
              return true;
            })
            .reply(200, {}),
          utils.mockPermissions(
            "pytorch/pytorch",
            event.payload.issue.user.login,
            "write"
          ),
        ];
        await probot.receive(event);
        handleScope(scopes);
      }
    );

    function mockHead(event: any, sha: string) {
      return nock("https://api.github.com")
        .get(`/repos/pytorch/pytorch/pulls/${event.payload.issue.number}`)
        .reply(200, { head: { sha } });
    }

    test("an approval of an earlier commit than the request leaves it blocking", async () => {
      const event = mergeEvent();
      event.reviews = reviews();
      event.reviews[0].commit_id = "e".repeat(40);
      const scopes = [
        mockRules(event),
        mockHead(event, event.reviews[1].commit_id),
        mockRefused(event),
      ];
      await probot.receive(event);
      handleScope(scopes);
    });

    test("an approval of the head lets the merge past a request on an older commit", async () => {
      const event = mergeEvent();
      const pr_number = event.payload.issue.number;
      const comment_number = event.payload.comment.id;
      event.reviews = reviews();
      event.reviews[0].commit_id = "e".repeat(40);
      const scopes = [
        mockRules(event),
        mockHead(event, "e".repeat(40)),
        nock("https://api.github.com")
          .post(`/repos/pytorch/pytorch/issues/${pr_number}/labels`)
          .reply(200, {})
          .post(
            `/repos/pytorch/pytorch/issues/comments/${comment_number}/reactions`,
            (body) => {
              expect(body).toMatchObject({ content: "+1" });
              return true;
            }
          )
          .reply(200, {})
          .post(`/repos/pytorch/pytorch/dispatches`)
          .reply(200, {}),
        utils.mockPermissions(
          "pytorch/pytorch",
          event.payload.issue.user.login,
          "write"
        ),
      ];
      await probot.receive(event);
      handleScope(scopes);
    });

    test("an approval merge_rules.yaml does not accept still leaves it blocking", async () => {
      const event = mergeEvent();
      event.approver = "someone-else";
      const scopes = [mockRules(event), mockRefused(event)];
      await probot.receive(event);
      handleScope(scopes);
    });

    test("a change request from another github-actions workflow still blocks", async () => {
      const event = mergeEvent();
      event.reviews = reviews();
      event.reviews[1].body = "Lint found problems";
      const scope = nock("https://api.github.com")
        .get(
          `/repos/pytorch/pytorch/pulls/${event.payload.issue.number}/reviews?per_page=100`
        )
        .reply(200, event.reviews);
      const refused = mockRefused(event);
      await probot.receive(event);
      handleScope([scope, refused]);
    });

    test("unreadable merge rules leave it blocking", async () => {
      const event = mergeEvent();
      const scopes = [mockRules(event, 500), mockRefused(event)];
      await probot.receive(event);
      handleScope(scopes);
    });
  });

  test("Comment only workflows don't let a PR get merged in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests = requireDeepCopy(
      "./fixtures/pull_request_reviews.json"
    );
    pull_requests[0].state = "COMMENTED";
    pull_requests[1].state = "COMMENTED";
    pull_requests[2].state = "COMMENTED";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("This PR needs to be approved");
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("Zero Reviews in PyTorch org blocks the merge", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests: any[] = [];

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("This PR needs to be approved");
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  test("Approvals from unauthorized users don't count in pytorch org", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");
    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";

    const pull_requests = requireDeepCopy(
      "./fixtures/pull_request_reviews.json"
    );
    pull_requests[0].author_association = "FIRST_TIME_CONTRIBUTOR";
    pull_requests[1].author_association = "FIRST_TIME_CONTRIBUTOR";
    pull_requests[2].author_association = "FIRST_TIME_CONTRIBUTOR";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;

    const scope = nock("https://api.github.com")
      .get(`/repos/${owner}/${repo}/pulls/${pr_number}/reviews?per_page=100`)
      .reply(200, pull_requests)
      .post(
        `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
        (body) => {
          expect(JSON.stringify(body)).toContain('{"content":"confused"}');
          return true;
        }
      )
      .reply(200, {})
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain("This PR needs to be approved");
        return true;
      })
      .reply(200);
    await probot.receive(event);

    handleScope(scope);
  });

  // The greenlight App bot posts reviews with author_association=NONE, so it is
  // only honored as an approver on pytorch/pytorch (see getApprovalStatus).
  const greenlightApprovedReview = {
    user: { login: "pytorchgreenlight[bot]" },
    state: "APPROVED",
    author_association: "NONE",
    submitted_at: "2024-01-01T00:00:00Z",
  };

  function makeApprovalHandler(
    owner: string,
    repo: string,
    reviews: any[]
  ): PytorchBotHandler {
    const params: PytorchbotParams = {
      owner,
      repo,
      prNum: 42,
      ctx: {
        octokit: {
          paginate: jest.fn().mockResolvedValue(reviews),
          pulls: { listReviews: jest.fn() },
        },
        log: jest.fn(),
      },
      url: "https://github.com/pytorch/pytorch/pull/42#issuecomment-123",
      login: "test-user",
      commentId: 123,
      commentBody: "@pytorchbot merge",
      useReactions: false,
      cachedConfigTracker: {} as any,
    };
    return new PytorchBotHandler(params);
  }

  test("greenlight bot approval (author_association NONE) counts as approved on pytorch/pytorch", async () => {
    const handler = makeApprovalHandler("pytorch", "pytorch", [
      greenlightApprovedReview,
    ]);
    expect(await handler.getApprovalStatus()).toBe("approved");
  });

  test("greenlight bot approval is not honored on a supported-org repo that is not pytorch/pytorch", async () => {
    const handler = makeApprovalHandler("pytorch", "gha-ci-playground", [
      greenlightApprovedReview,
    ]);
    expect(await handler.getApprovalStatus()).toBe("");
  });

  test("non-greenlight approval with author_association NONE is not honored on pytorch/pytorch", async () => {
    const handler = makeApprovalHandler("pytorch", "pytorch", [
      {
        user: { login: "some-random-bot[bot]" },
        state: "APPROVED",
        author_association: "NONE",
        submitted_at: "2024-01-01T00:00:00Z",
      },
    ]);
    expect(await handler.getApprovalStatus()).toBe("");
  });

  test("greenlight bot review dismissed after approval is not honored on pytorch/pytorch", async () => {
    const handler = makeApprovalHandler("pytorch", "pytorch", [
      greenlightApprovedReview,
      {
        user: { login: "pytorchgreenlight[bot]" },
        state: "DISMISSED",
        author_association: "NONE",
        submitted_at: "2024-01-02T00:00:00Z",
      },
    ]);
    expect(await handler.getApprovalStatus()).toBe("");
  });

  test("pytorchmergebot -h rebase command on pull request prints help message and does not execute rebase", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchmergebot -h rebase";
    event.payload.comment.user.login = "wdvr";
    event.payload.issue.user.login = "random";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "Rebase a PR. Rebasing defaults to the stable viable/strict branch of pytorch."
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });

  test("pytorchmergebot rebase -h command on pull request prints help message and does not execute rebase", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchmergebot rebase -h";
    event.payload.comment.user.login = "wdvr";
    event.payload.issue.user.login = "random";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scope = nock("https://api.github.com")
      .post(`/repos/${owner}/${repo}/issues/${pr_number}/comments`, (body) => {
        expect(JSON.stringify(body)).toContain(
          "Rebase a PR. Rebasing defaults to the stable viable/strict branch of pytorch."
        );
        return true;
      })
      .reply(200, {});

    await probot.receive(event);

    handleScope(scope);
  });
});

describe("merge-bot not supported repo", () => {
  let probot: probot.Probot;

  beforeEach(() => {
    probot = utils.testProbot();
    probot.load(pytorchBot);
  });

  afterEach(() => {
    nock.cleanAll();
    jest.restoreAllMocks();
  });

  test("no config", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    const scopes = [
      nock("https://api.github.com")
        .get(`/repos/${owner}/${repo}/contents/.github%2Fpytorch-probot.yml`)
        .reply(200, {
          message: "Not Found",
          documentation_url:
            "https://docs.github.com/rest/repos/contents#get-repository-content",
        })
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"confused"}');
            return true;
          }
        )
        .reply(200, {}),
      utils.mockPostComment(`${owner}/${repo}`, pr_number, [
        "Mergebot is not configured for this repository",
      ]),
    ];

    await probot.receive(event);
    handleScope(scopes);
  });

  test("config does not have mergebot key", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    utils.mockConfig("pytorch-probot.yml", "hello: true", `${owner}/${repo}`);
    const scopes = [
      nock("https://api.github.com")
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"confused"}');
            return true;
          }
        )
        .reply(200, {}),
      utils.mockPostComment(`${owner}/${repo}`, pr_number, [
        "Mergebot is not configured for this repository",
      ]),
    ];

    await probot.receive(event);
    handleScope(scopes);
  });

  test("config mergebot key set to false", async () => {
    const event = requireDeepCopy("./fixtures/pull_request_comment.json");

    event.payload.comment.body = "@pytorchbot merge";
    event.payload.repository.owner.login = "pytorch";
    event.payload.repository.name = "pytorch";

    const owner = event.payload.repository.owner.login;
    const repo = event.payload.repository.name;
    const pr_number = event.payload.issue.number;
    const comment_number = event.payload.comment.id;
    utils.mockConfig(
      "pytorch-probot.yml",
      "mergebot: False",
      `${owner}/${repo}`
    );
    const scopes = [
      nock("https://api.github.com")
        .post(
          `/repos/${owner}/${repo}/issues/comments/${comment_number}/reactions`,
          (body) => {
            expect(JSON.stringify(body)).toContain('{"content":"confused"}');
            return true;
          }
        )
        .reply(200, {}),
      utils.mockPostComment(`${owner}/${repo}`, pr_number, [
        "Mergebot is not configured for this repository",
      ]),
    ];

    await probot.receive(event);
    handleScope(scopes);
  });
});
