#!/usr/bin/env bash
set -euo pipefail

base=${1:?Expected pull request base}
head=${2:?Expected pull request head}
if [[ $(git rev-parse --is-shallow-repository) != false ]]; then
    echo "DCO requires full Git history." >&2
    exit 1
fi

# NUL separates records from contributor-controlled text and multiline trailers.
git log -z --no-notes --format='%H%x00%an <%ae>%x00%(trailers:key=Signed-off-by,valueonly)' "$base..$head" -- |
(
    failed=0
    while IFS= read -r -d '' sha; do
        IFS= read -r -d '' author
        IFS= read -r -d '' signers
        if [[ $'\n'$signers$'\n' != *$'\n'"$author"$'\n'* ]]; then
            echo "Missing author DCO sign-off in $sha"
            failed=1
        fi
    done
    exit "$failed"
)
