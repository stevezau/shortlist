#!/bin/bash
# Usage: ci_is_dev_tip.sh REPO SHA REF. Prints current=true when publishing SHA cannot move an image backwards:
# a tag build (it does not publish :dev), or the commit dev points at now. A re-run of an older dev push, or one
# that a newer push overtook, prints current=false. An unreadable tip fails the step, so nothing publishes.
set -euo pipefail

repo="$1"
sha="$2"
ref="$3"

if [[ "$ref" == refs/heads/dev ]]; then
    tip=$(gh api "repos/$repo/git/ref/heads/dev" --jq .object.sha)
    if [[ "$tip" != "$sha" ]]; then
        echo "::notice::dev has moved on to $tip, so this run publishes nothing. The newer push publishes." >&2
        echo "current=false"
        exit 0
    fi
fi
echo "current=true"
