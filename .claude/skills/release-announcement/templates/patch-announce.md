Title: PyTorch Release X.Y.Z

Hi everyone,

We are going to be releasing PyTorch X.Y.Z, a patch release for the X.Y line, following the usual patch release process.

## Milestones

| Milestone | Description | Date |
| --- | --- | --- |
| **M1** | Patch Release Announcement | **<M1>** |
| **M2** | Cherry-pick post deadline (end of day, 5PM PST) | **<M2>** |
| **M3** | All RC binaries ready for testing | **<M3>** |
| **M4** | General Availability | **<M4>** |

## Tracking

Work for this release is tracked on GitHub:

- Milestone: https://github.com/pytorch/pytorch/milestone/<MILESTONE>
- Release Tracker: https://github.com/pytorch/pytorch/issues/<TRACKER>

## Submitting a cherry-pick

Your fix must land in `main` first. Once the PR is merged, request the cherry-pick by commenting on that same merged PR:

```
@pytorchbot cherry-pick --onto release/X.Y -c <classification>
```

Valid classifications are `regression`, `critical`, `fixnewfeature`, `docs` and `release`.

Only low-risk changes will be cherry-picked from `main`. All requests must be posted before the **M2** deadline above.

## What qualifies for a cherry-pick

- Critical, low-risk fixes for silent correctness, backwards compatibility, crashes, deadlocks, or (large) memory leaks
- Regressions against PyTorch X.Y.0
- Documentation improvements
- Changes specific to the release branch, such as blocking CI fixes and version identifiers
- Urgent fixes to features that first shipped in X.Y.0

## What does not qualify

- Feature work
- Anything risky or large in scope
- Numerical or performance changes that do not repair a regression

Thanks,

Team PyTorch
