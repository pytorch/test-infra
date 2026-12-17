---
name: release-announcement
description: Draft the announcements of a PyTorch release as markdown files - the dev-discuss posts (Key Dates, Branch Cut and RC1, Final RC, General Availability, patch release, patch GA) and the Workplace and Slack versions of the GA post. Use when asked to write, draft or prepare a release announcement, a dev-discuss post, a GA post, an RC announcement, a key dates post, or "the Slack and Workplace posts" for PyTorch X.Y or X.Y.Z. Release portal steps 2.15 and 4.7.
---

# Release announcements

Each release is announced on [dev-discuss](https://dev-discuss.pytorch.org/c/release-announcements)
at fixed points. This skill writes the posts as markdown files for the release
manager to post. Never post them yourself.

| Post | When | Template | Portal | 2.16 / 2.14.1 example |
|------|------|----------|--------|------------------------|
| Release X.Y.0 \| Key Dates | Start of the cycle (M1) | `templates/key-dates.md` | - | [3472](https://dev-discuss.pytorch.org/t/3472) |
| PyTorch X.Y Branch Cut is Complete and RC1 is Produced for PyTorch | Branch cut, once RC1 is on the test channel | `templates/rc1.md` | 2.15 | [3602](https://dev-discuss.pytorch.org/t/3602) |
| PyTorch X.Y Final RC Available | Final RC (M4) | `templates/final-rc.md` | - | [3649](https://dev-discuss.pytorch.org/t/3649) |
| PyTorch X.Y.0 General Availability | Release day, once everything below is live | `templates/ga.md`, `ga-workplace.md`, `ga-slack.md` | 4.7 | [3470](https://dev-discuss.pytorch.org/t/3470) (2.15) |
| PyTorch Release X.Y.Z | Patch release start | `templates/patch-announce.md` | - | [3444](https://dev-discuss.pytorch.org/t/3444) |
| PyTorch X.Y.Z General Availability | Patch release day | `templates/patch-ga.md` | 4.7 | [3455](https://dev-discuss.pytorch.org/t/3455) |

Portal steps 2.15 and 4.7 find the posts by title prefix (`title_starts_with` in
`release/portal/config/steps.yml`), so keep the titles exactly as in the templates.

To see the last post of a kind, read its raw markdown:
`curl -s https://dev-discuss.pytorch.org/raw/<topic id>/1`. Start from the most
recent one if its wording has moved on from the template.

## Filling in a template

Replace `X.Y`, `X.Y.Z` and every `<PLACEHOLDER>`, and check each fact against its
source. Don't guess: leave a placeholder and say so if a source isn't there yet.

| Fact | Source |
|------|--------|
| Dates (branch cut, final RC, GA) | The release cadence table in pytorch/pytorch `RELEASE.md`, or the Key Dates post |
| Release tracker, milestone | `release-create-tracker-issue` skill; `gh issue list -R pytorch/pytorch --label "release tracker"` |
| CUDA, ROCm versions | `CUDA_ARCHES_DICT["test"]`, `ROCM_ARCHES_DICT["test"]` in `tools/scripts/generate_binary_build_matrix.py` |
| Release managers | The Key Dates post of the release |
| Release notes | `gh api repos/pytorch/pytorch/releases/tags/vX.Y.Z` (published, not a draft) |
| Blog post, commit and contributor counts | `https://pytorch.org/blog/pytorch-X-Y-release-blog/`; check the page title, since an unknown slug still answers 200 with "Page not found" |
| Binaries | `https://pypi.org/pypi/torch/X.Y.Z/json` exists |

### RC posts

Build `<DOWNLOAD_INSTRUCTIONS>` from `templates/download-instructions.md`, one line
per CUDA and ROCm version. Every URL must exist before the post goes out:

```bash
for a in cpu cu132 cu134 cu135 rocm10.1 rocm10.2 xpu; do   # the release's accelerators
  echo "$a: $(curl -s https://download.pytorch.org/whl/test/$a/torch/ | grep -o "torch-X.Y.0[^\"#<]*" | sort -u | wc -l) wheels"
done
grep -o 'https://download.pytorch.org/libtorch/[^ )]*' <post>.md | while read -r u; do
  echo "$(curl -s -o /dev/null -w '%{http_code}' -I "$u") $u"
done
```

Every accelerator needs wheels and every libtorch URL must return 200; drop or fix
any that don't, and say which in your reply. Since 2.16 the RCs are for PyTorch
only: TorchVision is ABI stable and no longer ships in sync
([3535](https://dev-discuss.pytorch.org/t/3535)), so the commands install `torch` alone.

### GA post

- Since 2.16 the GA post links only the PyTorch release notes. Don't list
  TorchVision or TorchAudio unless the release ships new versions of them in sync.
- The thanks paragraph takes the commit and contributor counts from the release blog.
- The reply is posted as the first comment on the thread, thanking the people
  who worked on the release by name. Ask the release manager for the names; the last
  GA thread's first reply is the starting point.

### Workplace and Slack

Only the GA post has these. The dev-discuss post goes out first: replace
`DEV_DISCUSS_URL` with its URL.

- Workplace: posted in [PyTorch Releases](https://fb.workplace.com/groups/671272153461300/)
  (the 2.15 post: https://fb.workplace.com/groups/671272153461300/permalink/2153398645248636/).
- Slack: `ga-slack.md` uses Slack mrkdwn (`*bold*`, `<url|text>`), which renders
  when sent by a bot or the API. For pasting into the Slack composer, use the
  Workplace text.

## Output

Write each post to its own file in the scratch directory (`dev-discuss.md`,
`workplace.md`, `slack.md`) with the `Title:` line first, then report:

- the file paths;
- every link in the posts, in a table;
- each fact you could not verify, and each placeholder left.

The release manager posts them. Dev-discuss topics are public and stay indexed
once posted.
