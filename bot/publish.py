"""Puts the latest trades on the site: copies trades.json into your local
clone of the site's repo, commits only that file and pushes. Vercel then
rebuilds the site by itself (the trade log is read at build time).

Throttled so a busy bot doesn't trigger a deploy on every trade.
"""
import os
import shutil
import subprocess
import time

MIN_SECONDS_BETWEEN_PUSHES = 30 * 60
_STAMP = os.path.join(".git", "claude_last_publish")  # kept inside .git so it is never committed


def publish(journal_path, repo_dir, force=False):
    stamp = os.path.join(repo_dir, _STAMP)
    if not force and os.path.exists(stamp):
        if time.time() - os.path.getmtime(stamp) < MIN_SECONDS_BETWEEN_PUSHES:
            return "skipped (pushed recently)"

    def git(*args):
        return subprocess.run(["git", "-C", repo_dir, *args],
                              check=True, capture_output=True, text=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout

    git("pull", "--rebase", "--quiet")
    target = os.path.join(repo_dir, "data", "trades.json")
    shutil.copyfile(journal_path, target)
    if not git("status", "--porcelain", "data/trades.json").strip():
        return "nothing new"
    git("add", "data/trades.json")
    git("commit", "-m", "Update paper trade log", "--quiet")
    git("push", "--quiet")
    open(stamp, "w").close()
    return "pushed"
