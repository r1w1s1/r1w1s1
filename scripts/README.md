# Nixpkgs contribution activity

`nixpkgs-activity.py` uses Python 3.10+ and the standard library only. It reads
GitHub's official REST API and updates `../nixpkgs-activity.svg` plus the marked
section of `../README.md`. Content outside the markers is preserved.

## Run locally

From the repository root, with an existing GitHub CLI login:

```sh
GH_TOKEN="$(gh auth token)" python3 scripts/nixpkgs-activity.py
```

Alternatively provide `GITHUB_TOKEN`, or run unauthenticated within GitHub's
lower public API limit. No credentials are written into generated files or logs.
For a separate preview, copy README.md into an existing directory and pass
`--output-dir /path/to/preview`. A token with read access to public repository
data is sufficient for generation; no personal access token is needed in Actions.

## Counting rules

- The interval starts at 00:00 UTC 364 days before the update date and ends at
  the update timestamp. Today is partial; the chart always contains 365 days.
- Only `r1w1s1` activity in `NixOS/nixpkgs` counts.
- Total PRs and issues use their creation timestamps. Merged and open are current
  statuses of those PRs, not all-time totals or counts of merges during the window.
  Closed, unmerged PRs remain in total PRs but neither status subtotal.
- Reviews count individual submitted REST review records, not distinct reviewed
  PRs or GitHub's profile contribution-summary groups. Multiple reviews on one PR
  count separately. Submitted reviews later dismissed still count. Pending reviews
  do not count. A PR's age does not exclude its recent reviews.
- Each PR creation, issue creation, and submitted review contributes one heatmap
  event. Commits, merge events, review comments, and ordinary comments do not.
- Recent activity shows up to five distinct PRs/issues, ordered by their newest
  event. Each number appears once, linked to its latest PR creation, issue
  creation, or specific review. Repeated reviews and PR/review pairs do not
  occupy extra slots. This display-only deduplication does not change counters
  or heatmap events. Merge and status changes do not reorder that list.

PR/issue candidates come from paginated issue search. Review candidates come from
all-time `reviewed-by:r1w1s1` PR search; every candidate's paginated review list is
then filtered by author and submission time. Search time ranges are subdivided
when they exceed GitHub's 1,000-result limit. Incomplete results, changing page
counts, duplicates, unexpected repository/author data, and malformed responses
abort the update instead of publishing partial counts.

### API limitations and failure behavior

GitHub Search is eventually consistent, not a transactionally consistent snapshot.
Counts reflect the public, indexed records visible to the API at update time;
deleted or inaccessible contributions cannot be recovered. A later scheduled run
picks up indexing delays. No implementation based on public GitHub APIs can
promise an instantaneous historical audit of deleted data.

Transient network/HTTP failures and short rate-limit waits are retried, with at
most four attempts per request. Explicit rate-limit waits over 120 seconds fail
rather than occupying a runner until reset. Failed requests never replace the
existing README or SVG. All data is fetched, validated, and rendered before any
output is staged. Local file replacements are atomic individually, not a
cross-file filesystem transaction. The workflow publishes both files in one
GitHub commit, so the remote README and image advance together.

## Automation

`.github/workflows/nixpkgs-activity.yml` runs daily at **06:23 UTC** and supports
**Actions → Nixpkgs contribution activity → Run workflow**. Scheduled runs use the
default branch and may be delayed by GitHub. The workflow uses the built-in,
job-scoped `GITHUB_TOKEN` with `contents: write`; no third-party actions, services,
Python packages, SSH keys, or PAT secrets are required.

The workflow reads an exact default-branch snapshot through the Contents API,
then uses the Git Trees/Commits/References APIs to publish only the README and
SVG. A concurrent branch change rejects the non-fast-forward update rather than
overwriting unrelated changes. A failed publication leaves the branch unchanged;
an unreferenced Git tree/commit may remain on GitHub. Protected-branch/ruleset
policies must allow this bot update; otherwise the job fails without bypassing
policy. Manual runs also target the default branch.

## Verification and current review checkpoint

Local verification on 2026-12-14:

- 17 offline standard-library unit tests passed, including recent-list
  deduplication, keeping tmux visible, backfilling five distinct items, unchanged
  heatmap/counts, empty activity, pagination, recursive
  search splitting, inclusive time bounds, multiple/dismissed reviews, exclusion
  filters, XML validity, Markdown escaping, README preservation, rate-limit
  handling, malformed responses, and API/staging-failure preservation.
- The live API snapshot returned 12 PRs, 8 merged, 3 open, 0 issues, and 3 reviews:
  15 heatmap events across 365 UTC dates. The remaining PR was closed unmerged.
- An independent GitHub CLI search confirmed the PR counts. REST reviews exposed
  submitted reviews that the GraphQL profile contribution summary did not report.
- Light and dark variants were rasterized locally and inspected. The generator
  and both inline workflow Python steps compiled, the original README remained
  a byte-for-byte prefix, and `git diff --check` passed. Full Actions linting was
  not run because `actionlint` was unavailable; no packages were installed.
- Test sources, saved verification output, and light/dark preview artifacts are
  under `/home/r1w1s1/projects/pi-projects/nixpkgs-activity/`, as required by the
  local agent test-file policy. They are not deployed profile assets.

The user approved committing and pushing the recent-list deduplication fix.
The initial workflow completed successfully in [run 49351022974](https://github.com/r1w1s1/r1w1s1/actions/runs/49351022974)
and published commit `378d856`; that generated update was preserved when integrating
this fix. Next action after deployment: verify that the next automated update
keeps five distinct entries, including tmux while it remains among the newest.
