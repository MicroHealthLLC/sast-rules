#!/usr/bin/env bash
# Promote a validated integration commit to main, then fast-forward
# integration to the merge so main never has a commit integration lacks
# (AI_RULES.md §1).
#
#   scripts/promote_main.sh <validated-sha> [remote]
#
# ci.yml's promote-main job calls it ONLY after build and self-scan passed on
# that commit (owner's decision 2026-10-18). It refuses a commit that is not
# on integration, does nothing when main already has it or its content, and
# pushes nothing to main unless the merge's tree is exactly the validated tree.
# Plain pushes only: both branches refuse a force push. PROMOTE_NOTE (optional)
# is added to the merge commit message.
#
# When main has changes integration lacks (a release workflow committed a
# GitOps bump straight to main), it does not promote: it merges main into the
# tip of integration and, ONLY if that merge is clean, pushes it to
# integration with the same key and exits 0. That push runs CI, and the
# back-merge is promoted by a later run once its CI is green, so main still
# only ever gets a tree integration held and CI validated. A back-merge that
# conflicts fails as before: a person merges main into integration.
set -euo pipefail
sha="$(git rev-parse --verify "${1:?validated commit}^{commit}")"
remote="${2:-origin}"
# The working branch's name (e-aar and simplr-ehr call it Integration).
ib="${INTEGRATION_BRANCH:-integration}"
short="${sha:0:8}"

git fetch -q --no-tags "$remote" \
  "+refs/heads/main:refs/remotes/$remote/main" \
  "+refs/heads/$ib:refs/remotes/$remote/$ib"
main="$(git rev-parse "$remote/main")"

if ! git merge-base --is-ancestor "$sha" "$remote/$ib"; then
  echo "::error::promote_main: $short is not on $ib; not promoted"
  exit 1
fi
if git merge-base --is-ancestor "$sha" "$main"; then
  echo "promote_main: $short is already on main"
  exit 0
fi
if git diff --quiet "$main" "$sha"; then
  echo "promote_main: main already has the content of $short"
  exit 0
fi

# main has changes integration lacks: merge main into integration's tip
# (never into main), push that if it is clean, and let CI on it decide.
back_merge() {
  local tip
  tip="$(git rev-parse "$remote/$ib")"
  if git merge-base --is-ancestor "$main" "$tip"; then
    echo "::notice::promote_main: main is already merged into $ib at ${tip:0:8}; it promotes once CI passes on it"
    exit 0
  fi
  git checkout -q --detach "$tip"
  if ! git merge -q --no-ff -m "Merge main into $ib: main has changes $ib lacks" "$main"; then
    git merge --abort || true
    echo "::error::promote_main: main has changes $ib lacks and does not merge cleanly into $ib:"
    git diff --stat "$sha...$main"
    echo "::error::not promoted; merge main into $ib first"
    exit 1
  fi
  local bm
  bm="$(git rev-parse HEAD)"
  if ! git push -q "$remote" "$bm:refs/heads/$ib"; then
    echo "::error::promote_main: could not push the back-merge ${bm:0:8} to $ib ($ib moved on, or refuses the key); not promoted; merge main into $ib first"
    exit 1
  fi
  echo "promote_main: main has changes $ib lacks:"
  git diff --stat "$sha...$main"
  echo "::notice::promote_main: back-merged main into $ib; it promotes once CI passes on ${bm:0:8} ($bm)"
  exit 0
}

git checkout -q --detach "$main"
msg="Promote integration $short to main"
if [ -n "${PROMOTE_NOTE:-}" ]; then msg="$msg

$PROMOTE_NOTE"; fi
if ! git merge -q --no-ff -m "$msg" "$sha"; then
  git merge --abort || true
  echo "promote_main: $short does not merge cleanly into main"
  back_merge
fi
if [ "$(git rev-parse 'HEAD^{tree}')" != "$(git rev-parse "$sha^{tree}")" ]; then
  git merge --abort 2>/dev/null || true
  back_merge
fi
merge="$(git rev-parse HEAD)"
git push -q "$remote" "$merge:refs/heads/main"
echo "promote_main: main is now ${merge:0:8} (merge of $short)"

# integration may have moved since this run started; then the next promotion
# brings main's merge in (its merge commit descends from both).
if git push -q "$remote" "$merge:refs/heads/$ib"; then
  echo "promote_main: $ib fast-forwarded to ${merge:0:8}"
else
  echo "::warning::promote_main: $ib moved on (or refuses the key); it is not fast-forwarded to ${merge:0:8} this time"
fi
