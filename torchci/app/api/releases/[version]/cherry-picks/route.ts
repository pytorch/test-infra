import { publicRead } from "lib/api/public";
import { releaseTrackerCherryPicksHandler } from "lib/api/releases/handler";

export const GET = publicRead(releaseTrackerCherryPicksHandler);
export const dynamic = "force-dynamic";
