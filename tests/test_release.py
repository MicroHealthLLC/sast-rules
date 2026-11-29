"""At most one release, and one consumer pin bump, a day (owner's order, 2026-11-29).

* release.yml has no push trigger: promote-main moves `main` many times a
  day, and tagging every move opened six pin PRs a day in TueriCore. It runs
  on one daily schedule and by hand, and tags only when
  scripts/release_due.sh finds a change to what a scan runs since the newest
  tag.
* scripts/bump_consumers.sh pushes ONE commit to the consumer's integration
  branch (no side branch, no PR), closes the old per-release PRs and deletes
  their branches; only when protection refuses the push does it keep one
  rolling PR on `deps/sast-rules`. Tested against local bare repositories
  with a stand-in `gh`.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
SHA_OLD, SHA_NEW = "1" * 40, "2" * 40


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True,
                          capture_output=True, text=True).stdout.strip()


class ReleaseScheduleTests(unittest.TestCase):
    def test_daily_and_manual_only(self) -> None:
        rel = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
        on = rel[True] if True in rel else rel["on"]
        self.assertEqual(set(on), {"schedule", "workflow_dispatch"})
        self.assertEqual(len(on["schedule"]), 1)
        minute, hour, dom, month, dow = on["schedule"][0]["cron"].split()
        self.assertTrue(minute.isdigit() and hour.isdigit(), "one run a day")
        self.assertEqual((dom, month, dow), ("*", "*", "*"))
        self.assertEqual(rel["jobs"]["fips-fresh"]["if"], "needs.due.outputs.due == 'true'")
        self.assertIn("scripts/release_due.sh", str(rel["jobs"]["due"]))
        self.assertEqual(rel["jobs"]["due"]["steps"][0]["with"]["ref"], "main")
        self.assertNotIn("GITHUB_SHA", (ROOT / ".github" / "workflows" / "release.yml").read_text())


class ReleaseDueTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        git(self.repo, "init", "-q")
        self.write("dist/internal.yaml", "a\n")
        self.write("README.md", "a\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", name)

    def due(self) -> dict[str, str]:
        out = subprocess.run([str(ROOT / "scripts" / "release_due.sh")], cwd=self.repo,
                             check=True, capture_output=True, text=True).stdout
        return dict(line.split("=", 1) for line in out.split())

    def test_no_tag_yet_is_due(self) -> None:
        self.assertEqual(self.due(), {"prev": "", "due": "true"})

    def test_nothing_new_or_docs_only_is_not_due(self) -> None:
        git(self.repo, "tag", "v2026.11.9")
        self.assertEqual(self.due()["due"], "false")
        self.write("README.md", "b\n")
        self.write(".github/workflows/ci.yml", "x\n")
        self.assertEqual(self.due(), {"prev": "v2026.11.9", "due": "false"})

    def test_scan_change_is_due_against_the_newest_tag(self) -> None:
        git(self.repo, "tag", "v2026.11.9")
        self.write("dist/internal.yaml", "b\n")
        git(self.repo, "tag", "v2026.11.10")  # version sort, not lexical
        self.assertEqual(self.due()["due"], "false")
        for name in ("engine.json", "fips-images.json", "scripts/x.sh",
                     ".github/workflows/security-scan.yml"):
            git(self.repo, "tag", "-f", "v2026.11.10")
            self.write(name, "c\n")
            self.assertEqual(self.due()["due"], "true", name)


GH_STUB = r"""#!/usr/bin/env bash
# Stand-in gh: repos are bare repos under $ORIGINS; calls are logged.
echo "gh $*" >> "$GH_LOG"
case "$1 $2" in
  "repo clone") src="$ORIGINS/${3#*/}.git"; dst="$4"; shift 5; exec git clone "$@" "file://$src" "$dst" ;;
  "pr list") cat "$ORIGINS/open-prs" 2>/dev/null; exit 0 ;;
  "pr view") exit 1 ;;
  "pr create"|"pr close"|"pr edit") exit 0 ;;
  "auth git-credential") exit 0 ;;
esac
if [ "$1" = api ]; then
  if [ "$2" = -X ]; then  # DELETE repos/<o>/<r>/git/refs/heads/<b>
    p="${4#repos/}"; r="${p#*/}"; r="${r%%/*}"; ref="${p#*/git/}"
    exec git -C "$ORIGINS/$r.git" update-ref -d "$ref"
  fi
  p="${2#repos/}"; r="${p#*/}"; r="${r%%/*}"
  git -C "$ORIGINS/$r.git" for-each-ref --format='%(refname)' 'refs/heads/deps/sast-rules*'  # GitHub: plain prefix
  exit 0
fi
exit 0
"""


class BumpConsumersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.origins, self.log = tmp / "origins", tmp / "gh.log"
        self.origins.mkdir()
        bin_ = tmp / "bin"
        bin_.mkdir()
        gh = bin_ / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        # A copy of this repository's script with a one-consumer list.
        self.tool = tmp / "tool"
        (self.tool / "scripts").mkdir(parents=True)
        script = self.tool / "scripts" / "bump_consumers.sh"
        script.write_text((ROOT / "scripts" / "bump_consumers.sh").read_text().replace("sleep ", "true "))
        script.chmod(0o755)
        (self.tool / "consumers.yaml").write_text(
            "consumers:\n  - {repo: MicroHealthLLC/app, branch: integration}\n")
        self.origin = self.origins / "app.git"
        git(tmp, "init", "-q", "--bare", "-b", "integration", str(self.origin))
        self.dev = tmp / "dev"
        git(tmp, "clone", "-q", f"file://{self.origin}", str(self.dev))
        (self.dev / "Dockerfile").write_text(f"ARG SAST_RULES_COMMIT={SHA_OLD}\n")
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-q", "-m", "base")
        git(self.dev, "push", "-q", "origin", "HEAD:integration", "HEAD:deps/sast-rules-v2026.11.1")
        self.env = {**ENV, "PATH": f"{bin_}:{os.environ['PATH']}", "ORIGINS": str(self.origins),
                    "GH_LOG": str(self.log), "GH_TOKEN": "x"}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_bump(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(self.tool / "scripts" / "bump_consumers.sh"), "v2026.11.2", SHA_NEW],
                              env=self.env, capture_output=True, text=True)

    def heads(self) -> list[str]:
        return git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def test_one_direct_commit_and_old_branches_deleted(self) -> None:
        (self.origins / "open-prs").write_text("7 deps/sast-rules-v2026.11.1\n")
        out = self.run_bump()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("pushed to integration", out.stdout)
        self.assertEqual(self.heads(), ["integration"])
        self.assertIn(f"SAST_RULES_COMMIT={SHA_NEW}", git(self.origin, "show", "integration:Dockerfile"))
        self.assertEqual(git(self.origin, "log", "-1", "--format=%s", "integration"),
                         "chore(sast): sast-rules v2026.11.2")
        log = self.log.read_text()
        self.assertIn("gh pr close -R MicroHealthLLC/app 7", log)
        self.assertNotIn("pr create", log)
        again = self.run_bump()  # the same release twice: nothing new
        self.assertIn("already at v2026.11.2", again.stdout)
        self.assertEqual(git(self.origin, "rev-list", "--count", "integration"), "2")

    def test_protected_branch_falls_back_to_one_rolling_pr(self) -> None:
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nwhile read o n r; do [ \"$r\" = refs/heads/integration ] && "
                        "{ echo 'GH006: Protected branch update failed for refs/heads/integration.' >&2; exit 1; }; done\nexit 0\n")
        hook.chmod(0o755)
        out = self.run_bump()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("rolling PR on deps/sast-rules", out.stdout)
        self.assertEqual(sorted(self.heads()), ["deps/sast-rules", "integration"])
        self.assertIn(f"SAST_RULES_COMMIT={SHA_NEW}", git(self.origin, "show", "deps/sast-rules:Dockerfile"))
        self.assertIn("gh pr create -R MicroHealthLLC/app --base integration --head deps/sast-rules", self.log.read_text())


if __name__ == "__main__":
    unittest.main()
