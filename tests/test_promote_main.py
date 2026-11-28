"""scripts/promote_main.sh: main only ever gets a tree integration held.

Release workflows in app repositories commit GitOps bumps straight to `main`,
so `main` regularly has changes `integration` lacks. The script then merges
`main` into `integration` (only when that merge is clean), pushes it and
stops; the back-merge is promoted by a later run, once CI passed on it.
These run the script against a local bare "origin".
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "promote_main.sh"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True,
                          capture_output=True, text=True).stdout.strip()


class PromoteMainTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.origin, self.dev, self.bot = tmp / "origin.git", tmp / "dev", tmp / "bot"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(tmp, "clone", "-q", str(self.origin), str(self.dev))
        self.commit(self.dev, "app.txt", "1\n")
        git(self.dev, "push", "-q", "origin", "HEAD:main", "HEAD:integration")
        git(self.dev, "checkout", "-q", "-b", "integration", "origin/integration")
        git(tmp, "clone", "-q", str(self.origin), str(self.bot))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def commit(self, repo: Path, name: str, text: str) -> str:
        (repo / name).write_text(text)
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", f"change {name}")
        return git(repo, "rev-parse", "HEAD")

    def on_integration(self, name: str, text: str) -> str:
        sha = self.commit(self.dev, name, text)
        git(self.dev, "push", "-q", "origin", "HEAD:integration")
        return sha

    def bot_to_main(self, name: str, text: str) -> None:
        # A release workflow's GitOps bump, committed straight to main.
        git(self.bot, "fetch", "-q", "origin")
        git(self.bot, "checkout", "-q", "--detach", "origin/main")
        self.commit(self.bot, name, text)
        git(self.bot, "push", "-q", "origin", "HEAD:main")

    def promote(self, sha: str) -> subprocess.CompletedProcess[str]:
        # The workflow runs it in a checkout of the picked commit.
        work = Path(self._tmp.name, "work")
        if not work.exists():
            git(Path(self._tmp.name), "clone", "-q", str(self.origin), str(work))
        git(work, "fetch", "-q", "origin")
        git(work, "checkout", "-q", "--detach", sha)
        return subprocess.run(["bash", str(SCRIPT), sha, "origin"], cwd=work, env=ENV,
                              capture_output=True, text=True)

    def ref(self, branch: str) -> str:
        return git(self.origin, "rev-parse", branch)

    def tree(self, rev: str) -> str:
        return git(self.origin, "rev-parse", f"{rev}^{{tree}}")

    def test_promotes_and_fast_forwards_integration(self) -> None:
        sha = self.on_integration("app.txt", "2\n")
        res = self.promote(sha)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.tree("main"), self.tree(sha))
        self.assertEqual(self.ref("integration"), self.ref("main"))

    def test_clean_drift_is_back_merged_then_promoted_on_the_next_run(self) -> None:
        sha = self.on_integration("app.txt", "2\n")
        self.bot_to_main("gitops.yaml", "image: v2\n")
        main_before = self.ref("main")

        res = self.promote(sha)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("back-merged main into integration; it promotes once CI passes on", res.stdout)
        self.assertEqual(self.ref("main"), main_before, "main must not move before CI ran on the back-merge")
        back = self.ref("integration")
        self.assertEqual(git(self.origin, "rev-list", "--parents", "-n1", back).split()[1:], [sha, main_before])
        self.assertIn(back[:8], res.stdout)

        # A run that picks an older green commit before CI finished adds nothing.
        again = self.promote(sha)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("already merged into integration", again.stdout)
        self.assertEqual(self.ref("integration"), back)
        self.assertEqual(self.ref("main"), main_before)

        # CI passed on the back-merge: it is promoted, and main's tree is its tree.
        done = self.promote(back)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.tree("main"), self.tree(back))
        self.assertEqual(git(self.origin, "show", "main:gitops.yaml"), "image: v2")
        self.assertEqual(self.ref("integration"), self.ref("main"))

    def test_conflicting_drift_fails_and_pushes_nothing(self) -> None:
        sha = self.on_integration("app.txt", "2\n")
        self.bot_to_main("app.txt", "bot\n")
        main_before, int_before = self.ref("main"), self.ref("integration")
        res = self.promote(sha)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not merge cleanly into integration", res.stdout)
        self.assertIn("merge main into integration first", res.stdout)
        self.assertEqual((self.ref("main"), self.ref("integration")), (main_before, int_before))

    def test_back_merge_is_onto_integrations_tip(self) -> None:
        # The picked green commit may be behind integration's tip; the
        # back-merge goes on the tip so it is a plain fast-forward push.
        sha = self.on_integration("app.txt", "2\n")
        tip = self.on_integration("later.txt", "x\n")
        self.bot_to_main("gitops.yaml", "image: v2\n")
        res = self.promote(sha)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        parents = git(self.origin, "rev-list", "--parents", "-n1", "integration").split()[1:]
        self.assertEqual(parents[0], tip)


if __name__ == "__main__":
    unittest.main()
