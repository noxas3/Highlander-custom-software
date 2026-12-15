"""
Where new versions come from.

GitHubSource
    Your private GitHub repo. A release is a git TAG like "v0.2.0", so
    half-finished work on the main branch is never installed. The Pi uses a
    read-only "deploy key" (an SSH key that can only read this one repo).

UsbSource
    A file called  hamish-update-v0.2.0.tar.gz  on a USB stick, for when
    there's no Wi-Fi. Make one with  tools/release.sh  (it does both).

Both have the same two methods:
    latest()           -> the newest version name they offer, or None
    fetch(v, folder)   -> put that version's files into `folder`
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from .layout import version_key

TAG_PATTERN = re.compile(r"^v\d+(\.\d+)*$")  # v1, v1.2, v1.2.3 ...


class UpdateError(Exception):
    """Something went wrong getting or installing an update. The message is shown on screen."""


class GitHubSource:
    name = "GitHub"

    def __init__(self, repo_url: str, key_path: str | None = None, timeout: float = 120) -> None:
        self.repo_url = repo_url
        self.key_path = key_path
        self.timeout = timeout

    def _git(self, *args: str) -> str:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # never sit waiting for a password
        if self.key_path and os.path.exists(self.key_path):
            # Use only the deploy key, and trust GitHub's server key the first time
            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {self.key_path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
            )
        try:
            done = subprocess.run(["git", *args], env=env, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise UpdateError("GitHub took too long to answer (check Wi-Fi)") from None
        if done.returncode != 0:
            raise UpdateError(f"Couldn't reach GitHub: {done.stderr.strip().splitlines()[-1] if done.stderr else 'error'}")
        return done.stdout

    def latest(self) -> str | None:
        # ls-remote lists the repo's tags without downloading anything
        out = self._git("ls-remote", "--tags", "--refs", self.repo_url)
        tags = [line.split("refs/tags/")[1] for line in out.splitlines() if "refs/tags/" in line]
        tags = [t for t in tags if TAG_PATTERN.match(t)]
        return max(tags, key=version_key) if tags else None

    def fetch(self, version: str, folder: Path) -> None:
        # Download just that tagged version (no history), then drop git's own files
        self._git("clone", "--quiet", "--depth", "1", "--branch", version, self.repo_url, str(folder))
        shutil.rmtree(folder / ".git", ignore_errors=True)


class UsbSource:
    name = "USB stick"
    FILE_PATTERN = re.compile(r"hamish-update-(v[\d.]+)\.tar\.gz$")

    def __init__(self, patterns: list[str]) -> None:
        self.patterns = patterns

    def _files(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for pattern in self.patterns:
            for path in glob.glob(pattern):
                m = self.FILE_PATTERN.search(os.path.basename(path))
                if m:
                    found[m.group(1)] = path
        return found

    def latest(self) -> str | None:
        files = self._files()
        return max(files, key=version_key) if files else None

    def fetch(self, version: str, folder: Path) -> None:
        path = self._files().get(version)
        if not path:
            raise UpdateError("The USB stick was removed")
        folder.mkdir(parents=True)
        try:
            with tarfile.open(path) as tar:
                # The archive has one top folder (hamish-update-v0.2.0/); strip it.
                # filter="data" refuses anything unsafe (absolute paths, "..", devices).
                members = []
                for member in tar.getmembers():
                    parts = Path(member.name).parts
                    if len(parts) < 2:
                        continue
                    member.name = str(Path(*parts[1:]))
                    members.append(member)
                tar.extractall(folder, members=members, filter="data")
        except (tarfile.TarError, OSError) as exc:
            raise UpdateError(f"The update file is damaged: {exc}") from None
