// The classic commit and pull request pages' way to a commit's tests page:
// a "Tests page" link with a "New" badge beside the GitHub and Phabricator
// links, the same path under /tests, and a tooltip listing what it adds.
import TestsPageLink, {
  TESTS_PAGE_FEATURES,
  TestsPageFeatures,
  testsPageHref,
} from "components/commit/TestsPageLink";
import VersionControlLinks from "components/commit/VersionControlLinks";
import { renderToStaticMarkup } from "react-dom/server";

describe("TestsPageLink", () => {
  test("leads to the same commit under /tests", () => {
    expect(testsPageHref("pytorch", "vision", "98de32e5")).toBe(
      "/tests/pytorch/vision/commit/98de32e5"
    );
  });

  test("is one plain link, Tests page, with a New badge after it", () => {
    const html = renderToStaticMarkup(
      <TestsPageLink href="/tests/pytorch/pytorch/commit/98de32e5" />
    );
    expect(html.match(/<a /g)).toHaveLength(1);
    expect(html).toContain(
      '<a href="/tests/pytorch/pytorch/commit/98de32e5">Tests page</a>'
    );
    expect(html.indexOf("Tests page")).toBeLessThan(html.indexOf("New"));
  });

  test("its tooltip lists each feature, one short line apiece", () => {
    const html = renderToStaticMarkup(<TestsPageFeatures />);
    expect(html.match(/<li/g)).toHaveLength(TESTS_PAGE_FEATURES.length);
    for (const feature of TESTS_PAGE_FEATURES) {
      expect(html).toContain(feature);
      // Changelog items, not sentences.
      expect(feature.split(" ").length).toBeLessThanOrEqual(3);
      expect(feature).not.toMatch(/\.$/);
    }
  });
});

describe("VersionControlLinks", () => {
  const github = "https://github.com/pytorch/pytorch/commit/98de32e5";

  test("puts the tests page after GitHub and Phabricator", () => {
    const html = renderToStaticMarkup(
      <VersionControlLinks
        githubUrl={github}
        diffNum="D123"
        testsUrl="/tests/pytorch/pytorch/commit/98de32e5"
      />
    );
    const order = ["GitHub", "Phabricator", "Tests page"].map((name) =>
      html.indexOf(`>${name}</a>`)
    );
    expect(order.every((at) => at >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });

  test("is unchanged without a tests page", () => {
    const html = renderToStaticMarkup(
      <VersionControlLinks githubUrl={github} diffNum={null} />
    );
    expect(html).toBe(`<div><a href="${github}">GitHub</a></div>`);
  });
});
