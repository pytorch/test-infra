import { requireGithubWriteAccess } from "lib/api/auth";
import { costBackendsHandler } from "lib/api/tests/cost/handler";

export const GET = requireGithubWriteAccess(costBackendsHandler, {
  admitHudPages: true,
});
export const dynamic = "force-dynamic";
