import TestsPageLink from "components/commit/TestsPageLink";

export default function VersionControlLinks({
  githubUrl,
  diffNum,
  testsUrl,
}: {
  githubUrl: string;
  diffNum: string | null;
  // The commit's tests page, when the page links to it.
  testsUrl?: string;
}) {
  return (
    <div>
      <a href={`${githubUrl}`}>GitHub</a>
      {typeof diffNum === "string" ? (
        <span>
          {" "}
          |{" "}
          <a href={`https://www.internalfb.com/diff/${diffNum}`}>Phabricator</a>
        </span>
      ) : null}
      {testsUrl !== undefined ? (
        <span>
          {" "}
          | <TestsPageLink href={testsUrl} />
        </span>
      ) : null}
    </div>
  );
}
