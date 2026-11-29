#!/usr/bin/env bash
# Move every consumer's sast-rules pins (consumers.yaml) to a release:
#   GH_TOKEN=... scripts/bump_consumers.sh <tag> <sha>
#
# A pin is `MicroHealthLLC/sast-rules…@<40-hex>` (with an optional
# `# vYYYY.MM.N` comment) or `SAST_RULES_COMMIT=<40-hex>`. Only files that
# already hold one are touched. release.yml runs this at most once a day.
#
# No side branches (owner's rule): the bump is ONE commit pushed straight to
# the consumer's integration branch, retried on a race with another push.
# Only when the branch's protection refuses that push does it fall back to ONE
# rolling pull request from the fixed branch `deps/sast-rules`, force-updated
# each release. Either way every older `deps/sast-rules-v*` pull request is
# closed and its branch deleted. git, gh and sed only: runner glue.
set -uo pipefail
tag="$1" sha="$2"
root="$(cd "$(dirname "$0")/.." && pwd)"
rolling="deps/sast-rules"
msg="chore(sast): sast-rules ${tag}"
body="Moves the sast-rules pins to ${tag} (\`${sha}\`). What changed in the rules — added, changed, retired: https://github.com/MicroHealthLLC/sast-rules/releases/tag/${tag}"
failed=()

# gh clones over https but git has no credential for it on a runner: hand git
# gh's token (GH_TOKEN) for these pushes only.
push() { git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push "$@"; }

# Close every open bump PR except the rolling one (when $2 = keep) and delete
# every per-release branch; the rolling branch too once nothing uses it.
tidy() {
  local repo="$1" keep="${2:-}" n head
  gh pr list -R "$repo" --state open --limit 100 --json number,headRefName \
    -q '.[] | select(.headRefName | startswith("deps/sast-rules")) | "\(.number) \(.headRefName)"' |
  while read -r n head; do
    [ "$keep" = keep ] && [ "$head" = "$rolling" ] && continue
    gh pr close -R "$repo" "$n" --comment "Superseded: sast-rules ${tag} is on the base branch or in the one rolling pull request." >/dev/null || true
  done
  gh api "repos/${repo}/git/matching-refs/heads/${rolling}" -q '.[].ref' |
  while read -r ref; do
    [ "$keep" = keep ] && [ "$ref" = "refs/heads/${rolling}" ] && continue
    gh api -X DELETE "repos/${repo}/git/${ref}" >/dev/null 2>&1 || true
  done
}

# Clone $base into $1 and move its pins; 0 = there is a change to push.
prepare() {
  local dir="$1" files f
  rm -rf "$dir"
  gh repo clone "$repo" "$dir" -- --quiet --depth 1 --branch "$base" 2>"$work/err" || return 2
  files="$(git -C "$dir" grep -l -E 'MicroHealthLLC/sast-rules[^@ ]*@[0-9a-f]{40}|SAST_RULES_COMMIT=[0-9a-f]{40}' || true)"
  [ -n "$files" ] || return 3
  for f in $files; do
    sed -i -E \
      -e "s#(MicroHealthLLC/sast-rules[^@ ]*@)[0-9a-f]{40}( \# v[0-9.]+)?#\1${sha} \# ${tag}#g" \
      -e "s#(SAST_RULES_COMMIT=)[0-9a-f]{40}#\1${sha}#g" "$dir/$f"
  done
  git -C "$dir" diff --quiet && return 4
  git -C "$dir" -c user.name='github-actions[bot]' \
    -c user.email='41898282+github-actions[bot]@users.noreply.github.com' commit -qam "$msg"
}

while read -r repo base; do
  work="$(mktemp -d)"
  result=""
  for attempt in 1 2 3; do
    prepare "$work/r"; rc=$?
    case $rc in
      2) result="clone failed: $(head -c 300 "$work/err")"; break ;;
      3) result="no pins"; break ;;
      4) result="already at $tag"; break ;;
    esac
    if (cd "$work/r" && push -q origin "HEAD:${base}") 2>"$work/err"; then
      result="pushed to $base"; break
    fi
    # Refused by branch protection or a ruleset: no retry will help.
    if grep -q -E 'GH006|GH013|protected branch|rule violations' "$work/err"; then
      if (cd "$work/r" && push -qf origin "HEAD:refs/heads/${rolling}") 2>>"$work/err"; then
        if [ "$(gh pr view -R "$repo" "$rolling" --json state -q .state 2>/dev/null)" = OPEN ]; then
          gh pr edit -R "$repo" "$rolling" --title "$msg" --body "$body" >/dev/null || true
        else
          gh pr create -R "$repo" --base "$base" --head "$rolling" --title "$msg" --body "$body" >/dev/null
        fi && result="rolling PR on $rolling (direct push refused: $(grep -m1 -o -E 'GH0[0-9]+[^.]*' "$work/err"))"
      fi
      break
    fi
    sleep $((attempt * 10)) # another push won the race: re-clone and retry
  done
  case "$result" in
    "pushed to"*|"already at"*) tidy "$repo" ;;
    "rolling PR"*) tidy "$repo" keep ;;
  esac
  if [ -z "$result" ] || [ "${result#clone failed}" != "$result" ]; then
    echo "$repo: ${result:-push failed: $(head -c 300 "$work/err")}" >&2; failed+=("$repo")
  else
    echo "$repo: $result"
  fi
  rm -rf "$work"
done < <(sed -n -E 's/^ *- *\{repo: *([^,]+), *branch: *([^}]+)\}.*/\1 \2/p' "$root/consumers.yaml")
if [ ${#failed[@]} -gt 0 ]; then echo "::error::pins not moved in: ${failed[*]}"; exit 1; fi
