"""Explicit pull and cancellation during a real filtered checkout (local Git only)."""

import json
import signal
import socket
import subprocess

from blackbox import HelperTest, command


class SlowPullTest(HelperTest):
    def setUp(self):
        super().setUp()
        upstream = self.init_repo(self.root / "upstream", files={".gitattributes": "*.pkg filter=gate\n"})
        self.checkout = self.root / "checkout"
        self.git("clone", "-q", upstream, self.checkout, cwd=self.root)
        self.before = self.git("rev-parse", "HEAD", cwd=self.checkout)
        (upstream / "release.pkg").write_text("release\n")
        self.git("add", "release.pkg", cwd=upstream)
        self.git("commit", "-qm", "release", cwd=upstream)
        self.after = self.git("rev-parse", "HEAD", cwd=upstream)
        self.git("fetch", "-q", cwd=self.checkout)
        self.git("config", "filter.gate.smudge", "smudge-fixture", cwd=self.checkout)
        self.git("config", "filter.gate.required", "true", cwd=self.checkout)
        self.git("config", "filter.gate.clean", "cat", cwd=self.checkout)
        self.fake(
            "smudge-fixture",
            """import os, socket, sys
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(60)
    sock.connect(os.environ["FILTER_SOCKET"])
    if sock.recv(1) != b"G":
        sys.exit(1)
sys.stdout.buffer.write(sys.stdin.buffer.read())
""",
            interpreter="/usr/bin/python3 -I",
        )
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        self.env["FILTER_SOCKET"] = str(self.root / "filter.sock")
        listener.bind(self.env["FILTER_SOCKET"])
        listener.listen(1)
        listener.settimeout(15)
        args = self.options([{"path": str(self.checkout), "depth": 0}])
        self.pull = subprocess.Popen(
            command("pull", str(self.checkout), *args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env
        )
        self.addCleanup(self.stop_pull)
        self.filter, _ = listener.accept()
        self.addCleanup(self.filter.close)
        self.lock = self.checkout / ".git/index.lock"
        self.assertTrue(self.lock.exists(), "Git reached the smudge filter with its index locked")

    def stop_pull(self):
        if self.pull.poll() is None:
            self.pull.terminate()
        self.pull.communicate(timeout=10)

    def test_pull_can_checkout_beyond_the_fetch_deadline(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.pull.wait(timeout=31)
        self.filter.sendall(b"G")
        out, err = self.pull.communicate(timeout=10)
        self.assertEqual(self.pull.returncode, 0, (out, err))
        self.assertTrue(json.loads(out)["ok"], out)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.checkout), self.after)
        self.assertEqual((self.checkout / "release.pkg").read_text(), "release\n")
        self.assertFalse(self.lock.exists())

    def test_interrupted_pull_releases_git_index(self):
        self.pull.terminate()
        out, _ = self.pull.communicate(timeout=10)
        self.assertEqual(out, b"", "an interrupted pull must not publish a result")
        self.assertEqual(self.pull.returncode, 128 + signal.SIGTERM)
        self.filter.settimeout(2)
        self.assertEqual(self.filter.recv(1), b"")
        self.assertFalse(self.lock.exists(), "Git must have time to release its index lock")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.checkout), self.before)
