#!/bin/bash
# Prints green=true when another push or workflow_dispatch run of ci.yml already passed on this commit, so CI
# can skip the suite and only publish. A skip publishes an image without running tests, so any doubt (a gh
# error, a rate limit, output that is not a count) prints green=false and the whole suite runs.
#
# Usage: ci_already_green.sh <owner/repo> <commit sha> <this run's id> <event name>
set -euo pipefail
repo=$1 sha=$2 run_id=$3 event=$4
green=false
if [[ "$event" == push && "$sha" =~ ^[0-9a-f]{40}$ && "$run_id" =~ ^[0-9]+$ ]]; then
  # The newest 100 runs, filtered here. The API's own head_sha/status filters read an index that lagged 20+
  # minutes behind a finished run (2026-12-03), so a dev push right after its branch run went unrecognised.
  # On an HTTP error gh prints the error body and ignores --jq, hence the exit-code and number checks.
  filter="[.workflow_runs[] | select(.head_sha == \"$sha\") | select(.conclusion == \"success\")
    | select(.id != $run_id) | select(.event == \"push\" or .event == \"workflow_dispatch\")] | length"
  if count=$(gh api "repos/$repo/actions/workflows/ci.yml/runs?per_page=100" --jq "$filter") \
    && [[ "$count" =~ ^[0-9]+$ ]] && ((count > 0)); then
    green=true
  fi
  echo "passing runs for this commit: ${count:-none}" >&2
fi
echo "green=$green"
