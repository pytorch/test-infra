// Reads and writes /metrics page choices in the Next.js router query.

import {
  choiceOfQuery,
  PageChoice,
  queryOfChoice,
  sameSpan,
} from "lib/ciMetrics/url";
import { sameQuery } from "lib/helpers/urlQuery";
import { mergedUrlQuery, UrlQuery } from "lib/tests/url";
import { useRouter } from "next/router";
import { useCallback, useRef } from "react";

export interface PageChoices {
  // False until Next's router has populated `query`.
  ready: boolean;
  choice: PageChoice;
  // Replaces the current history entry (shallow, no scroll). Resolves to
  // whether the write landed, or null if the URL or an in-flight write matches.
  choose: (_change: Partial<PageChoice>) => Promise<boolean> | null;
}

export function usePageChoice(): PageChoices {
  const router = useRouter();
  // Latest router ref for deferred writes (after custom picker settle).
  const latest = useRef(router);
  latest.current = router;
  // Query of the pending router.replace so a second write before it lands
  // builds on it instead of reverting it.
  const inFlight = useRef<UrlQuery | null>(null);
  const choose = useCallback((change: Partial<PageChoice>) => {
    const { pathname, query } = latest.current;
    const base = inFlight.current ?? query;
    const previous = choiceOfQuery(base);
    const choice = { ...previous, ...change };
    if (
      choice.days !== previous.days ||
      !sameSpan(choice.custom, previous.custom)
    ) {
      // A range change resets the old override. A new rollup picked while
      // editing custom dates can arrive together with the new range.
      choice.rollup = change.rollup;
    }
    const next = mergedUrlQuery(base, queryOfChoice(choice));
    if (sameQuery(next, base)) return null;
    inFlight.current = next;
    const settled = (landed: boolean) => {
      if (inFlight.current === next) inFlight.current = null;
      return landed;
    };
    // Next's router resolves false when superseded and rejects on error.
    return latest.current
      .replace({ pathname, query: next }, undefined, {
        shallow: true,
        scroll: false,
      })
      .then(
        (landed) => settled(landed !== false),
        () => settled(false)
      );
  }, []);
  return {
    ready: router.isReady,
    choice: choiceOfQuery(router.query),
    choose,
  };
}
