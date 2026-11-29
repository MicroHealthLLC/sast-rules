#!/usr/bin/env bash
# Is a release due?  scripts/release_due.sh [<commit>]   (default HEAD)
#
# release.yml runs once a day (and by hand). It tags `vYYYY.M.N` only when
# the commit changes what a scan runs since the newest `v*` tag: a bundle, the
# engine or FIPS pins, the scan workflows, the scripts they call. Anything
# else (docs, tests, CI-only workflows) or no new commit at all: no release,
# so consumers get at most one pin bump a day (owner's order, 2026-11-29).
# Prints `due=true|false` and `prev=<tag>` (GITHUB_OUTPUT format). Needs the
# tags fetched (checkout with fetch-depth: 0).
set -euo pipefail
commit="${1:-HEAD}"
paths=(
  dist engine.json fips-images.json scripts local
  .github/workflows/opengrep.yml .github/workflows/trivy.yml
  .github/workflows/zap.yml .github/workflows/security-scan.yml
)
prev="$(git tag -l 'v[0-9]*' --sort=-v:refname | head -1)"
echo "prev=${prev}"
if [ -z "$prev" ]; then echo "due=true"; exit 0; fi
if git diff --quiet "$prev" "$commit" -- "${paths[@]}"; then
  echo "due=false"
else
  echo "due=true"
fi
