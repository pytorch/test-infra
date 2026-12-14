import { publicRead } from "lib/api/public";
import { releaseRevertsHandler } from "lib/api/releases/handler";

export const GET = publicRead(releaseRevertsHandler);
export const dynamic = "force-dynamic";
