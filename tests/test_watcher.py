"""The watcher streams status after filesystem changes (black-box)."""

import json
import os
from pathlib import Path
import shutil
import unittest

from blackbox import HelperTest, git_dir_of, subcommand


class WatcherTest(HelperTest):
    def setUp(self):
        super().setUp()
        self.projects = self.root / "projects"
        self.projects.mkdir()

    def repository(self, name):
        path = self.projects / name
        self.init_repo(path, files={"tracked.txt": "initial\n", ".gitignore": "node_modules/\nbuild/\n"})
        return path

    def start(self, folders=None, limits=()):
        self.monitor = self.watch(folders or [{"path": str(self.projects), "depth": 2}], limits=limits)
        payload = self.monitor.line(30)
        # Cache creation beside a configured root can wake its ancestor watch, but
        # must not schedule another status scan.
        self.assertTrue(self.monitor.quiet(0.8), "a second scan followed the first")
        return payload

    def changed(self):
        """The status after the change just made (the burst settles first)."""
        return self.monitor.settled()

    def status_calls(self):
        return {os.fsdecode(git_dir_of(argv)) for argv in self.hook.commands("status")}

    def planned(self):
        """The repositories whose watch plan was built (each plan lists ignored trees once)."""
        return [os.fsdecode(git_dir_of(argv)) for argv in self.hook.commands("ls-files")]

    def wide(self, name, count=60, below="wide"):
        """A repository with `count` more directories below `below` than a plain one."""
        repo = self.repository(name)
        for index in range(count):
            (repo / below / str(index)).mkdir(parents=True)
        return repo

    # A plain repository watches about ten directories; a wide one sixty more.
    REPO_LIMIT = ("--repo-watch-limit", "40")

    def test_watch_usage_matches_installed_descriptors_as_folders_change(self):
        limit = 9500
        # Discovery sees the directory, but inotify needs read permission to install a watch.
        unreadable = self.projects / "unreadable"
        unreadable.mkdir(mode=0)
        self.addCleanup(unreadable.chmod, 0o700)
        watch = self.watch([{"path": str(self.projects), "depth": 1}], limits=("--watch-limit", str(limit)))
        fdinfo = Path(f"/proc/{watch.process.pid}/fdinfo")

        def check(payload):
            used = sum(
                line.startswith(b"inotify wd:") for fd in fdinfo.iterdir() for line in fd.read_bytes().splitlines()
            )
            self.assertEqual(payload.get("watchUsage"), {"used": used, "limit": limit})
            return used

        original = check(watch.line())
        self.assertGreater(original, 0)
        added = self.projects / "new"
        added.mkdir()
        self.assertEqual(check(watch.line()), original + 1)
        added.rmdir()
        self.assertEqual(check(watch.line()), original)

    def test_repository_over_its_limit_is_reported_and_checked_on_poll_only(self):
        big, small = self.wide("big"), self.repository("small")
        self.git_hook()
        payload = self.start(limits=self.REPO_LIMIT)
        self.assertEqual(payload["timedRepositories"], [str(big)])
        self.assertEqual(payload["repoCount"], 2)
        row = next(row for row in payload["repos"] if row["path"] == str(big))
        self.assertEqual((row["complete"], row["dirty"], row["error"]), (True, False, ""), row)
        self.hook.calls.clear()
        (big / "tracked.txt").write_text("changed\n")
        (big / "wide/0/new").mkdir()
        self.assertTrue(self.monitor.quiet(0.8), "a repository over its limit is watched")
        # Its neighbour is still live, and a live update leaves the large tree alone.
        (small / "tracked.txt").write_text("changed\n")
        payload = self.changed()
        self.assertEqual(self.status_calls(), {str(small)})
        self.assertEqual(self.planned(), [])
        self.assertEqual(payload["totals"]["dirtyRepos"], 1)
        self.assertEqual(payload["timedRepositories"], [str(big)])
        self.hook.calls.clear()
        self.monitor.poll()
        payload = self.changed()
        self.assertEqual(self.status_calls(), {str(big)})
        self.assertEqual(self.planned(), [str(big)])
        self.assertEqual(payload["totals"]["dirtyRepos"], 2)
        self.assertEqual(payload["timedRepositories"], [str(big)])
        # The request is a whole line: its start alone asks for nothing.
        self.hook.calls.clear()
        self.monitor.send(b"po")
        self.assertTrue(self.monitor.quiet(0.8), "half a request was answered")
        self.monitor.send(b"ll\n")
        self.changed()
        self.assertEqual(self.status_calls(), {str(big)})

    def test_poll_without_timed_repositories_answers_and_checks_nothing(self):
        self.repository("one")
        self.git_hook()
        for limits in ((), self.REPO_LIMIT):
            with self.subTest(limits=limits):
                watch = self.watch([{"path": str(self.projects), "depth": 2}], limits=limits)
                self.assertEqual(watch.line()["timedRepositories"], [])
                self.hook.calls.clear()
                watch.poll()
                self.assertEqual(watch.line()["repoCount"], 1)
                self.assertEqual(self.hook.calls, [])
                self.assertTrue(watch.quiet(0.8), "one poll was answered twice")
                self.assertEqual(watch.close(), 0)

    def test_timed_repository_is_watched_again_once_it_fits_and_timed_when_it_grows(self):
        big = self.wide("big")
        self.git_hook()
        self.start(limits=self.REPO_LIMIT)
        self.hook.calls.clear()
        (big / "wide").rename(self.root / "moved-out")
        # Its top directory is watched for repositories that come and go.
        # That looks for repositories only: no status, and no new plan.
        self.assertEqual(self.changed()["timedRepositories"], [str(big)])
        self.assertEqual(self.hook.calls, [])
        self.monitor.poll()
        self.assertEqual(self.changed()["timedRepositories"], [])
        # Live again: an edit arrives without a poll.
        (big / "tracked.txt").write_text("changed\n")
        payload = self.changed()
        self.assertEqual(payload["totals"]["dirtyRepos"], 1)
        self.assertEqual(payload["timedRepositories"], [])
        for index in range(60):
            (big / "grown" / str(index)).mkdir(parents=True)
        self.assertEqual(self.changed()["timedRepositories"], [str(big)])
        (big / "tracked.txt").write_text("initial\n")
        self.assertTrue(self.monitor.quiet(0.8), "a repository that grew over its limit is still watched")
        self.monitor.poll()
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 0)

    def test_each_poll_checks_every_timed_repository_and_plans_one_in_turn(self):
        first, second = self.wide("first"), self.wide("second")
        self.repository("small")
        self.git_hook()
        self.assertEqual(self.start(limits=self.REPO_LIMIT)["timedRepositories"], [str(first), str(second)])
        (second / ".lfsconfig").write_text("[lfs]\n")
        planned = []
        for _ in range(4):
            self.hook.calls.clear()
            self.monitor.poll()
            payload = self.changed()
            self.assertTrue(next(row for row in payload["repos"] if row["path"] == str(second))["usesLfs"])
            self.assertIs(payload.get("watchRequestComplete"), True)
            self.assertEqual(self.status_calls(), {str(first), str(second)})
            planned += self.planned()
        self.assertEqual(planned, [str(first), str(second)] * 2)
        # The second one shrinks: it is found on its turn, and the first stays timed.
        (second / "wide").rename(self.root / "moved-out")
        self.monitor.poll()
        self.assertEqual(self.changed()["timedRepositories"], [str(first), str(second)])
        self.monitor.poll()
        self.assertEqual(self.changed()["timedRepositories"], [str(first)])

    def test_refresh_checks_and_plans_timed_repositories_too(self):
        big, small = self.wide("big"), self.repository("small")
        self.git_hook()
        self.start(limits=self.REPO_LIMIT)
        self.hook.calls.clear()
        self.monitor.refresh()
        self.assertEqual(self.changed()["timedRepositories"], [str(big)])
        self.assertEqual(self.status_calls(), {str(big), str(small)})
        self.assertEqual(sorted(self.planned()), [str(big), str(small)])
        (big / "wide").rename(self.root / "moved-out")
        self.monitor.refresh()
        self.assertEqual(self.changed()["timedRepositories"], [])

    def test_repository_stays_live_at_its_exact_directory_limit(self):
        # An empty files-backend repository without an init template needs five
        # watches: the checkout, .git, refs, refs/heads and refs/tags.
        repo = self.init_repo(self.projects / "boundary", "--template=", "--ref-format=files", commit=False)
        self.assertEqual(self.start(limits=("--repo-watch-limit", "5"))["timedRepositories"], [])
        (repo / "edit").write_text("live")
        self.assertTrue(self.changed()["repos"][0]["dirty"])
        (repo / "sixth-directory").mkdir()
        self.assertEqual(self.changed()["timedRepositories"], [str(repo)])

    def test_repository_limit_counts_watched_worktree_and_git_directories_only(self):
        ignored = self.wide("ignored", below="node_modules")
        tracked = self.wide("tracked", below="build/kept")
        for index in range(60):
            (tracked / "build/kept" / str(index) / "file").write_text("tracked")
        self.git("add", "-f", "build", cwd=tracked)
        self.git("commit", "-qm", "tracked files in an ignored tree", cwd=tracked)
        metadata = self.wide("metadata", below=".git/private")
        files = self.repository("files")
        for index in range(200):
            (files / f"file-{index}").write_text("untracked")
        payload = self.start(limits=self.REPO_LIMIT)
        self.assertEqual(payload["timedRepositories"], [str(metadata), str(tracked)])
        (ignored / "tracked.txt").write_text("changed\n")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 2, "files and ignored: live")

    def test_watch_limit_is_selectable_and_its_overflow_still_stops_the_watcher(self):
        repo = self.wide("one", count=8200)
        folders = [{"path": str(self.projects), "depth": 2}]
        stopped = self.watch(folders)
        self.assertEqual(stopped.process.wait(timeout=30), 1)
        stopped.close()
        self.assertIn(b"Directory watch limit reached", stopped.stderr)
        self.assertEqual(self.start(limits=("--watch-limit", "16384"))["timedRepositories"], [])
        (repo / "wide/8199/file").write_text("seen through a watch above the default limit")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        self.assertEqual(self.monitor.close(), 0)
        # Two repositories that each fit can still need more than the total.
        self.wide("two", count=8200)
        both = ("--watch-limit", "16384", "--repo-watch-limit", "16384")
        stopped = self.watch(folders, limits=both)
        self.assertEqual(stopped.process.wait(timeout=30), 1)
        stopped.close()
        self.assertIn(b"Directory watch limit reached", stopped.stderr)
        self.assertEqual(stopped.lines.get(timeout=5), None, "a status was sent before the limit stopped it")
        timed = self.watch(folders, limits=("--repo-watch-limit", "8192"))
        self.assertEqual(len(timed.line()["timedRepositories"]), 2)
        self.assertEqual(timed.close(), 0)

    def test_repository_limit_does_not_hide_other_planning_failures(self):
        repo = self.wide("one")
        (repo / ".gitignore").write_text("*.tmp/\n")
        for index in range(8200):
            (repo / f"{index}.tmp").mkdir()
        watch = self.watch([{"path": str(repo), "depth": 0}], limits=self.REPO_LIMIT)
        self.assertEqual(watch.process.wait(timeout=30), 1)
        watch.close()
        self.assertIn(b"Ignored directory limit reached", watch.stderr)

    def test_edits_refresh_only_the_affected_repository_and_do_not_loop(self):
        first, _second = self.repository("one"), self.repository("two")
        self.git_hook()
        self.start()
        self.hook.calls.clear()
        (first / "tracked.txt").write_text("changed\n")
        payload = self.changed()
        self.assertEqual(self.status_calls(), {str(first)})
        self.assertEqual(payload["totals"]["dirtyRepos"], 1)
        self.assertTrue(self.monitor.quiet(0.8), "the refresh triggered another one")
        (first / "tracked.txt").write_text("initial\n")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 0)

    def test_git_caches_leave_room_for_live_worktree_and_info_changes(self):
        repo = self.repository("one")
        caches = [repo / ".git" / name for name in ("lfs/tmp", "rr-cache", "t3-checkpoint-indexes")]
        for cache in caches:
            cache.mkdir(parents=True)
        for index in range(8200):
            (caches[index % len(caches)] / str(index)).mkdir()
        tracked = repo / "lfs/objects/file"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("one")
        self.git("add", ".", cwd=repo)
        self.git("commit", "-qm", "tracked worktree file", cwd=repo)

        self.assertEqual(self.start()["totals"]["dirtyRepos"], 0)
        for cache in caches:
            (cache / "new").mkdir()
        self.assertTrue(self.monitor.quiet(0.8), "a private Git cache triggered a refresh")
        tracked.write_text("two")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        (repo / ".git/info/attributes").write_text("*.psd filter=lfs\n")
        self.assertIs(self.changed()["repos"][0]["usesLfs"], True)
        tracked.write_text("one")
        (repo / "scratch").write_text("untracked")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        (repo / ".git/info/exclude").write_text("scratch\n")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 0)

    def test_submodule_head_is_watched_without_its_private_cache(self):
        repo = self.repository("super")
        origin = self.init_repo(self.root / "origin")
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "--name", "group/lib", origin, "lib", cwd=repo)
        self.git("commit", "-qam", "add submodule", cwd=repo)
        sub = repo / "lib"
        self.git("commit", "-qm", "advance submodule", "--allow-empty", cwd=sub)
        tip = self.git("rev-parse", "HEAD", cwd=sub).strip()
        self.git("reset", "--hard", "HEAD~1", cwd=sub)
        cache = repo / ".git/modules/group/lib/rr-cache/entry"
        cache.mkdir(parents=True)
        self.assertEqual(self.start()["totals"]["dirtyRepos"], 0)
        (cache / "download").write_text("cached")
        self.assertTrue(self.monitor.quiet(0.8), "the submodule cache triggered a refresh")
        # Only the submodule ref moves after monitoring starts.
        self.git("update-ref", "HEAD", tip, cwd=sub)
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)

    def test_linked_worktree_tracks_custom_upstream_under_nested_refs(self):
        for backend in ("files", "reftable"):
            with self.subTest(backend=backend):
                self.check_linked_upstream(backend)

    def check_linked_upstream(self, backend):
        repo = self.init_repo(self.projects / backend, f"--ref-format={backend}")
        linked = self.projects / f"linked-{backend}"
        self.git("worktree", "add", "-b", "linked", str(linked), cwd=repo)
        # Remote mappings can use any ref namespace, including names also used by Git caches.
        ref = "refs/company/hooks/lfs/topic"
        self.git("config", "remote.origin.fetch", "+refs/heads/*:refs/company/hooks/lfs/*", cwd=repo)
        self.git("config", "branch.linked.remote", "origin", cwd=repo)
        self.git("config", "branch.linked.merge", "refs/heads/topic", cwd=repo)
        self.git("update-ref", ref, "HEAD", cwd=repo)
        self.git("commit", "--allow-empty", "-qm", "second", cwd=linked)
        self.git("commit", "--allow-empty", "-qm", "third", cwd=linked)
        tip = self.git("rev-parse", "HEAD", cwd=linked).strip()
        self.git("reset", "--hard", "HEAD~1", cwd=linked)
        row = self.start([{"path": str(linked), "depth": 0}])["repos"][0]
        self.assertEqual((row["ahead"], row["behind"]), (1, 0), row)
        self.git("update-ref", ref, tip, cwd=repo)
        row = self.changed()["repos"][0]
        self.assertEqual((row["ahead"], row["behind"]), (0, 1), row)
        self.assertEqual(self.monitor.close(), 0)

    def test_private_config_and_excludes_rebuild_the_plan_on_replace(self):
        for trusted in (False, True):
            with self.subTest(trusted=trusted):
                repo = self.repository(f"configured-{trusted}")
                private = repo / ".git/local-settings"
                private.mkdir()
                config = private / "options"
                excludes = private / "patterns"
                config.write_text(f"[core]\n filemode = false\n excludesFile = {excludes}\n")
                excludes.write_text("scratch/\n")
                attributes = private / "conversions"
                attributes.write_text("tracked.txt text\n")
                # A global attributesFile applies under both trust policies.
                self.global_config(f"[core]\n attributesFile = {attributes}\n")
                self.git("config", "--add", "include.path", "local-settings/options", cwd=repo)
                tracked = repo / "tracked.txt"
                # Record the CRLF worktree size with LF content in the index.
                tracked.write_bytes(b"initial\r\n")
                self.git("add", "tracked.txt", cwd=repo)
                tracked.chmod(0o755)
                scratch = repo / "scratch"
                scratch.mkdir()
                notes = scratch / "notes"
                notes.write_text("excluded")
                watch = self.watch([{"path": str(repo), "depth": 0}], trust_all=trusted)
                row = watch.line()["repos"][0]
                self.assertIs(row["dirty"], False, row)
                replacement = self.root / "replacement"
                replacement.write_text(config.read_text().replace("false", "true"))
                replacement.replace(config)
                self.assertIs(watch.settled(timeout=6)["repos"][0]["dirty"], True)
                tracked.chmod(0o644)
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                replacement.write_text("")
                replacement.replace(excludes)
                self.assertIs(watch.settled(timeout=6)["repos"][0]["dirty"], True)
                notes.unlink()
                self.assertIs(watch.settled(timeout=6)["repos"][0]["dirty"], False)
                os.utime(tracked, (123, 123))
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                replacement.write_text("tracked.txt -text\n")
                replacement.replace(attributes)
                self.assertIs(watch.settled(timeout=6)["repos"][0]["dirty"], True)
                self.assertEqual(watch.close(), 0)

    def test_configured_inputs_in_a_cache_keep_only_their_parent_paths(self):
        repo = self.repository("cache-inputs")
        cache = repo / ".git/rr-cache"
        private = cache / "local/settings"
        private.mkdir(parents=True)
        unused = cache / "entries"
        unused.mkdir()
        for i in range(8200):
            (unused / str(i)).mkdir()
        options = private / "options"
        excludes = cache / "patterns"
        excludes.write_text("scratch/\n")
        # The first include names a second include relative to its own file.
        (cache / "local/config").write_text("[include]\n path = settings/options\n")
        options.write_text(f"[core]\n filemode = false\n excludesFile = {excludes}\n")
        self.git("config", "--add", "include.path", "rr-cache/local/config", cwd=repo)
        tracked = repo / "tracked.txt"
        tracked.chmod(0o755)
        scratch = repo / "scratch"
        scratch.mkdir()
        (scratch / "note").write_text("excluded")
        self.assertIs(self.start()["repos"][0]["dirty"], False)
        (unused / "0/data").write_text("cache")
        self.assertTrue(self.monitor.quiet(0.8), "an unrelated cache subtree was watched")
        replacement = self.root / "new"
        replacement.write_text(options.read_text().replace("false", "true"))
        replacement.replace(options)
        self.assertIs(self.monitor.settled(timeout=6)["repos"][0]["dirty"], True)
        tracked.chmod(0o644)
        self.assertIs(self.changed()["repos"][0]["dirty"], False)
        excludes.write_text("")
        self.assertIs(self.monitor.settled(timeout=6)["repos"][0]["dirty"], True)
        (scratch / "note").unlink()
        self.assertIs(self.monitor.settled(timeout=6)["repos"][0]["dirty"], False)

        # Adding an ambiguous input brings this repository's caches back under the same limit.
        external = self.root / "external"
        external.mkdir()
        (external / "config").write_text("[example]\n key = value\n")
        (cache / "alias").symlink_to(external, target_is_directory=True)
        self.git("config", "--add", "include.path", "rr-cache/alias/config", cwd=repo)
        self.assertEqual(self.monitor.process.wait(timeout=10), 1)
        self.monitor.close()
        self.assertIn(b"Directory watch limit reached", self.monitor.stderr)
        retry = self.watch([{"path": str(repo), "depth": 0}])
        self.assertEqual(retry.process.wait(timeout=10), 1)
        retry.close()
        self.assertIn(b"Directory watch limit reached", retry.stderr)
        unused.rename(self.root / "removed")
        self.assertIs(self.start()["repos"][0]["dirty"], False)
        (external / "config").write_text("[example]\n key = changed\n")
        self.assertTrue(self.monitor.quiet(0.8), "an external symlink target was watched")
        options.write_text(options.read_text().replace("true", "false"))
        tracked.chmod(0o755)
        self.assertIs(self.changed()["repos"][0]["dirty"], False)

    def test_hardlinked_config_updates_when_edited_through_a_cache(self):
        repo = self.repository("hardlinked-config")
        config = repo / ".git/local-config"
        config.write_text("[core]\n filemode = false\n")
        alias = repo / ".git/rr-cache/editor/config"
        alias.parent.mkdir(parents=True)
        os.link(config, alias)
        self.git("config", "include.path", "local-config", cwd=repo)
        (repo / "tracked.txt").chmod(0o755)

        self.assertFalse(self.start()["repos"][0]["dirty"])
        alias.write_text("[core]\n filemode = true\n")
        self.assertTrue(self.monitor.settled(timeout=6)["repos"][0]["dirty"])

    def test_symlinked_config_and_ignore_inputs_update_coverage(self):
        for trusted in (False, True):
            with self.subTest(trusted=trusted):
                repo = self.repository(f"alias-{trusted}")
                cache = repo / ".git/rr-cache/editor"
                cache.mkdir(parents=True)
                config = cache / "options"
                config.write_text("[core]\n filemode = false\n")
                (repo / ".git/local-config").symlink_to("rr-cache/editor/options")
                self.git("config", "include.path", "local-config", cwd=repo)
                tracked = repo / "tracked.txt"
                tracked.chmod(0o755)
                watch = self.watch([{"path": str(repo), "depth": 0}], trust_all=trusted)
                self.assertIs(watch.line()["repos"][0]["dirty"], False)
                config.write_text("[core]\n filemode = true\n")
                self.assertIs(watch.settled(timeout=5)["repos"][0]["dirty"], True)
                tracked.chmod(0o644)
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                self.assertEqual(watch.close(), 0)

                # Start with a direct include and a missing ancestor of the configured ignore file.
                alias = repo / ".git/local-config"
                alias.unlink()
                rules = repo / ".git/local-rules"
                alias.write_text(f"[core]\n excludesFile = {rules}/patterns\n")
                scratch = repo / "scratch"
                scratch.mkdir()
                note = scratch / "note"
                note.write_text("untracked")
                patterns = cache / "patterns"
                patterns.write_text("scratch/\n")
                watch = self.watch([{"path": str(repo), "depth": 0}], trust_all=trusted)
                self.assertIs(watch.line()["repos"][0]["dirty"], True)
                rules.symlink_to("rr-cache/editor", target_is_directory=True)
                self.assertIs(watch.settled(timeout=5)["repos"][0]["dirty"], False)
                replacement = self.root / "replacement"
                replacement.write_text("")
                replacement.replace(patterns)
                self.assertIs(watch.settled(timeout=5)["repos"][0]["dirty"], True)
                note.unlink()
                self.assertIs(watch.settled(timeout=5)["repos"][0]["dirty"], False)
                replacement.write_text(alias.read_text())
                replacement.replace(config)
                replacement.symlink_to("rr-cache/editor/options")
                replacement.replace(alias)
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                config.write_text("[core]\n filemode = false\n")
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                tracked.chmod(0o755)
                self.assertIs(watch.settled()["repos"][0]["dirty"], False)
                config.write_text("[core]\n filemode = true\n")
                self.assertIs(watch.settled(timeout=5)["repos"][0]["dirty"], True)
                self.assertEqual(watch.close(), 0)

    def test_inactive_conditional_include_does_not_stop_other_repositories(self):
        repo = self.repository("conditional")
        other = self.repository("other")
        self.git("config", "includeIf.onbranch:absent.path", "~foamy-no-such-user/options", cwd=repo)
        self.assertEqual(self.start()["repoCount"], 2)
        (other / "tracked.txt").write_text("edit")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)

    def test_optional_excludes_file_in_a_cache_updates_live(self):
        repo = self.repository("optional-excludes")
        patterns = repo / ".git/rr-cache/local/patterns"
        patterns.parent.mkdir(parents=True)
        patterns.write_text("scratch/\n")
        self.git("config", "core.excludesFile", f":(optional){patterns}", cwd=repo)
        note = repo / "scratch/note"
        note.parent.mkdir()
        note.write_text("ignored")

        self.assertFalse(self.start()["repos"][0]["dirty"])
        patterns.write_text("")
        self.assertTrue(self.monitor.settled(timeout=6)["repos"][0]["dirty"])
        note.unlink()
        self.assertFalse(self.monitor.settled(timeout=6)["repos"][0]["dirty"])

    def test_optional_attributes_file_in_a_cache_updates_live(self):
        repo = self.repository("optional-attributes")
        attributes = repo / ".git/rr-cache/local/attributes"
        attributes.parent.mkdir(parents=True)
        attributes.write_text("tracked.txt text\n")
        self.global_config(f"[core]\n attributesFile = :(optional){attributes}\n")
        tracked = repo / "tracked.txt"
        tracked.write_bytes(b"initial\r\n")
        self.git("add", "tracked.txt", cwd=repo)
        self.assertFalse(self.start()["repos"][0]["dirty"])
        os.utime(tracked, (123, 123))
        self.assertFalse(self.changed()["repos"][0]["dirty"])
        attributes.write_text("tracked.txt -text\n")
        self.assertTrue(self.monitor.settled(timeout=6)["repos"][0]["dirty"])

    def test_worktree_config_changes_which_directories_report_edits(self):
        for trusted in (False, True):
            with self.subTest(trusted=trusted):
                repo = self.repository(f"worktree-config-{trusted}")
                self.git("config", "extensions.worktreeConfig", "true", cwd=repo)
                patterns = repo / ".git/rr-cache/private/patterns"
                patterns.parent.mkdir(parents=True)
                patterns.write_text("scratch/\n")
                note = repo / "scratch/note"
                note.parent.mkdir()
                note.write_text("untracked")
                watch = self.watch([{"path": str(repo), "depth": 0}], trust_all=trusted)
                self.assertTrue(watch.line()["repos"][0]["dirty"])
                self.git("config", "--worktree", "core.excludesFile", str(patterns), cwd=repo)
                self.assertFalse(watch.settled()["repos"][0]["dirty"])
                patterns.write_text("")
                self.assertTrue(watch.settled(timeout=6)["repos"][0]["dirty"])
                note.unlink()
                self.assertFalse(watch.settled(timeout=6)["repos"][0]["dirty"])
                self.assertEqual(watch.close(), 0)

    def test_leaving_a_branch_watches_directories_it_ignored(self):
        repo = self.repository("branch-ignore")
        original = self.git("symbolic-ref", "--short", "HEAD", cwd=repo).strip()
        settings = repo / ".git/rr-cache/feature"
        settings.mkdir(parents=True)
        patterns = settings / "patterns"
        patterns.write_text("scratch/\n")
        (settings / "config").write_text(f"[core]\n excludesFile = {patterns}\n")
        self.git("config", "includeIf.onbranch:feature.path", "rr-cache/feature/config", cwd=repo)
        self.git("switch", "-qc", "feature", cwd=repo)
        note = repo / "scratch/note"
        note.parent.mkdir()
        note.write_text("untracked")
        self.assertFalse(self.start()["repos"][0]["dirty"])
        self.git("switch", "-q", original, cwd=repo)
        self.assertTrue(self.changed()["repos"][0]["dirty"])
        note.unlink()
        self.assertFalse(self.monitor.settled(timeout=6)["repos"][0]["dirty"])

    def test_reftable_switch_activates_a_nested_config_include_in_a_cache(self):
        repo = self.init_repo(self.projects / "conditional", "--ref-format=reftable")
        settings = repo / ".git/rr-cache/local"
        settings.mkdir(parents=True)
        (settings / "config").write_text("[include]\n path = nested/options\n")
        (settings / "nested").mkdir()
        options = settings / "nested/options"
        options.write_text("[core]\n filemode = false\n")
        self.git("config", "includeIf.onbranch:topic.path", "rr-cache/local/config", cwd=repo)
        self.git("branch", "topic", cwd=repo)
        (repo / "file.txt").chmod(0o755)
        self.assertIs(self.start()["repos"][0]["dirty"], True)
        self.git("symbolic-ref", "HEAD", "refs/heads/topic", cwd=repo)
        self.assertIs(self.changed()["repos"][0]["dirty"], False)
        options.write_text("[core]\n filemode = true\n")
        self.assertIs(self.monitor.settled(timeout=6)["repos"][0]["dirty"], True)

    def test_detached_commit_checks_status_without_rewalking(self):
        repo = self.repository("detached")
        self.git("switch", "--detach", "-q", cwd=repo)
        self.git_hook()
        before = self.start()["repos"][0]["branch"]
        self.hook.calls.clear()
        self.git("commit", "--allow-empty", "-qm", "next", cwd=repo)
        self.assertNotEqual(self.changed()["repos"][0]["branch"], before)
        self.assertFalse(self.hook.commands("ls-files"), "a detached commit walked the directory tree")

    def test_index_and_reftable_ref_updates_check_status_without_rewalking(self):
        repo = self.init_repo(self.projects / "table", "--ref-format=reftable")
        self.git_hook()
        self.start()
        self.hook.calls.clear()
        self.git("update-index", "--chmod=+x", "file.txt", cwd=repo)
        self.assertIs(self.changed()["repos"][0]["dirty"], True)
        self.assertFalse(self.hook.commands("ls-files"), "an index mode change walked the directory tree")
        self.hook.calls.clear()
        self.git("update-ref", "refs/heads/other", "HEAD", cwd=repo)
        self.changed()
        self.assertFalse(self.hook.commands("ls-files"), "a reftable update walked the directory tree")

    def test_submodule_with_separate_git_dir_inside_private_metadata(self):
        repo = self.repository("super")
        origin = self.init_repo(self.root / "origin")
        self.check_separate_git_dir(repo, origin, repo / ".git/vendor-data/library")

    def test_registered_submodule_with_git_dir_in_a_cache(self):
        repo = self.repository("super")
        origin = self.init_repo(self.root / "origin")
        self.check_separate_git_dir(repo, origin, repo / ".git/rr-cache/custom/admin")

    def test_registered_submodule_with_a_symlinked_store(self):
        for trusted in (False, True):
            with self.subTest(trusted=trusted):
                repo = self.repository(f"super-{trusted}")
                origin = self.init_repo(self.root / f"origin-{trusted}")
                self.check_separate_git_dir(
                    repo, origin, repo / ".git/rr-cache/custom/admin", alias=True, trusted=trusted
                )

    def check_separate_git_dir(self, repo, origin, admin, alias=False, trusted=False):
        admin.parent.mkdir(parents=True)
        sub = repo / "library"
        self.git("clone", "--separate-git-dir", admin, origin, sub, cwd=repo)
        self.git("submodule", "add", str(origin), "library", cwd=repo)
        self.git("commit", "-qam", "register submodule", cwd=repo)
        if alias:
            store = repo / ".git/modules/library"
            store.parent.mkdir(exist_ok=True)
            store.symlink_to(admin, target_is_directory=True)
            (sub / ".git").write_text("gitdir: ../.git/modules/library\n")
        self.git("commit", "-qm", "advance", "--allow-empty", cwd=sub)
        tip = self.git("rev-parse", "HEAD", cwd=sub).strip()
        self.git("reset", "--hard", "HEAD~1", cwd=sub)
        watch = self.watch([{"path": str(repo), "depth": 0}], trust_all=trusted)
        self.assertEqual(watch.line()["totals"]["dirtyRepos"], 0)
        self.git("update-ref", "HEAD", tip, cwd=sub)
        self.assertIs(watch.settled(timeout=6)["repos"][0]["dirty"], True)
        self.assertEqual(watch.close(), 0)

    def test_lfs_use_is_read_on_rescan(self):
        repo = self.repository("one")
        payload = self.start()
        self.assertIs(payload["repos"][0]["usesLfs"], False)
        (repo / "tracked.txt").write_text("changed\n")
        self.assertIs(self.changed()["repos"][0]["usesLfs"], False)
        # Adding a top-level .gitattributes with filter=lfs rescans that repository.
        (repo / ".gitattributes").write_text("*.psd filter=lfs diff=lfs merge=lfs -text\n")
        self.assertIs(self.changed()["repos"][0]["usesLfs"], True)
        (repo / ".gitattributes").unlink()
        self.assertIs(self.changed()["repos"][0]["usesLfs"], False)

    def test_new_nested_directories_rename_delete_and_permissions(self):
        repo = self.repository("one")
        self.start()
        nested = repo / "new/nested"
        nested.mkdir(parents=True)
        file = nested / "file.txt"
        file.write_text("new")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        file.rename(nested / "renamed")  # seen only through the new nested watch
        self.changed()
        (nested / "renamed").unlink()
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 0)
        (repo / "tracked.txt").chmod(0o755)
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)

    def test_ignored_trees_are_unwatched_and_ignore_changes_rebuild(self):
        repo = self.repository("one")
        ignored = repo / "node_modules/package"
        ignored.mkdir(parents=True)
        (ignored / "index.js").write_text("ignored")
        self.start()
        (ignored / "index.js").write_text("still ignored")
        self.assertTrue(self.monitor.quiet(0.8), "an ignored tree is watched")
        (repo / ".gitignore").write_text("")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        (ignored / "index.js").write_text("now observed")
        self.changed()

    def test_tracked_files_inside_ignored_directories_are_watched(self):
        repo = self.repository("one")
        folder = repo / "build"
        folder.mkdir()
        (folder / "tracked.txt").write_text("tracked")
        self.git("add", "-f", "build/tracked.txt", cwd=repo)
        self.git("commit", "-m", "tracked ignored path", cwd=repo)
        self.start()
        (folder / "tracked.txt").write_text("edit")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)

    def test_a_tree_deeper_than_the_path_limit_is_skipped_not_fatal(self):
        # Paths of 4096 bytes and more can't be listed or watched by name
        # (ENAMETOOLONG); that one deep tree must not end live monitoring.
        repo = self.repository("one")
        name = "d" * 250
        fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for _ in range(20):  # each level relative to the last: the whole path is too long for mkdir
                os.mkdir(name, dir_fd=fd)
                deeper = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = deeper
        finally:
            os.close(fd)
        self.assertEqual(self.start()["repoCount"], 1)
        (repo / "tracked.txt").write_text("changed\n")
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)

    def test_staging_commit_and_branch_change_are_detected(self):
        repo = self.repository("one")
        self.start()
        (repo / "tracked.txt").write_text("edit")
        self.git("add", ".", cwd=repo)
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        self.git("commit", "-m", "edit", cwd=repo)
        self.git("switch", "-c", "feature", cwd=repo)
        payload = self.changed()
        self.assertEqual(payload["repos"][0]["branch"], "feature")
        self.assertEqual(payload["totals"]["dirtyRepos"], 0)

    def test_linked_worktree_and_shared_refs(self):
        repo = self.repository("main")
        worktree = self.projects / "linked"
        self.git("worktree", "add", "-b", "linked", str(worktree), cwd=repo)
        self.git_hook()
        self.start()
        (worktree / "tracked.txt").write_text("edit")
        payload = self.changed()
        self.assertEqual(payload["totals"]["dirtyRepos"], 1)
        self.assertEqual(next(row for row in payload["repos"] if row["dirty"])["path"], str(worktree))
        self.hook.calls.clear()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=repo)
        self.changed()
        self.assertEqual(self.status_calls(), {str(repo), str(worktree)}, "the common refs belong to both")

    def test_linked_worktree_follows_replacement_of_external_primary_checkout(self):
        primary = self.init_repo(self.root / "primary", files={"file": "clean"})
        linked = self.projects / "linked"
        self.git("worktree", "add", "-b", "linked", str(linked), cwd=primary)
        self.git("branch", "after", cwd=primary)
        replacement = self.root / "replacement"
        shutil.copytree(primary, replacement)
        self.assertEqual(self.start()["repos"][0]["branch"], "linked")
        (primary / "unrelated").write_text("outside the linked checkout")
        self.assertTrue(self.monitor.quiet(), "a primary worktree edit caused a linked status scan")
        primary.rename(self.root / "previous")
        replacement.rename(primary)
        self.assertEqual(self.monitor.settled(timeout=6)["repos"][0]["branch"], "linked")
        self.git("symbolic-ref", "HEAD", "refs/heads/after", cwd=linked)
        self.assertEqual(self.monitor.settled(timeout=6)["repos"][0]["branch"], "after")
        primary.rename(self.root / "absent")
        self.assertTrue(self.monitor.settled(timeout=6)["repos"][0]["error"])
        (self.root / "previous").rename(primary)
        self.assertEqual(self.monitor.settled(timeout=6)["repos"][0]["branch"], "linked")

    def test_new_removed_and_replaced_repository_discovery(self):
        self.repository("one")
        self.start()
        repo = self.repository("two")
        self.assertEqual(self.changed()["repoCount"], 2)
        repo.rename(self.root / "removed")
        self.assertEqual(self.changed()["repoCount"], 1)
        (self.root / "removed").rename(repo)
        self.assertEqual(self.changed()["repoCount"], 2)

    def test_replacing_a_watched_tree_reports_later_edits_in_its_new_directories(self):
        repo = self.repository("one")
        tree = repo / "tree"
        (tree / "nested").mkdir(parents=True)
        replacement = self.root / "replacement"
        (replacement / "nested").mkdir(parents=True)
        self.assertEqual(self.start()["totals"]["dirtyRepos"], 0)
        tree.rename(self.root / "old-tree")
        replacement.rename(tree)
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 0)
        (tree / "nested/file").write_text("new")
        self.assertEqual(self.monitor.settled(timeout=6)["totals"]["dirtyRepos"], 1)
        (tree / "nested/file").unlink()
        self.assertEqual(self.monitor.settled(timeout=6)["totals"]["dirtyRepos"], 0)

    def test_replacing_a_discovery_directory_updates_the_same_repository_path(self):
        self.repository("group/one")
        replacement = self.root / "replacement"
        repo = self.init_repo(replacement / "one", files={"new/file": "clean"})
        (repo / "new/file").write_text("dirty")
        self.assertEqual(self.start()["totals"]["dirtyRepos"], 0)
        group = self.projects / "group"
        group.rename(self.root / "old-group")
        replacement.rename(group)
        self.assertEqual(self.changed()["totals"]["dirtyRepos"], 1)
        (group / "one/new/file").write_text("clean")
        self.assertEqual(self.monitor.settled(timeout=6)["totals"]["dirtyRepos"], 0)

    def test_missing_root_appears_later_and_depth_is_respected(self):
        missing = self.projects / "missing"
        self.start([{"path": str(missing), "depth": 1}])
        self.repository("missing/one")
        self.repository("missing/team/too-deep")
        self.assertEqual(self.changed()["repoCount"], 1)

    def test_unrelated_siblings_of_a_root_do_not_rescan(self):
        self.repository("one")
        self.start([{"path": str(self.projects / "one"), "depth": 0}])
        (self.projects / "unrelated").mkdir()
        self.assertTrue(self.monitor.quiet(0.8), "a sibling of the configured root triggered a scan")

    def test_stream_coalesces_bursts_and_exits_when_owner_closes(self):
        repo = self.repository("one")
        watch = self.watch([{"path": str(self.projects), "depth": 2}])
        self.assertEqual(watch.line()["totals"]["dirtyRepos"], 0)
        for count in range(20):
            (repo / "tracked.txt").write_text(str(count))
        self.assertEqual(watch.line()["totals"]["dirtyRepos"], 1)
        self.assertTrue(watch.quiet(0.5), "Unexpected repeated scan")
        watch.refresh()
        self.assertEqual(watch.line()["repoCount"], 1)
        self.assertEqual(watch.close(), 0)

    def test_refresh_rescans_every_repository(self):
        self.repository("one")
        self.repository("two")
        self.git_hook()
        watch = self.watch([{"path": str(self.projects), "depth": 2}])
        watch.line()
        self.hook.calls.clear()
        watch.refresh()
        self.assertEqual(watch.line()["repoCount"], 2)
        self.assertEqual(self.status_calls(), {str(self.projects / "one"), str(self.projects / "two")})
        self.assertTrue(
            any(subcommand(argv)[:1] == [b"ls-files"] for argv in self.hook.calls), "the watch plans were rebuilt"
        )

    def test_bad_arguments_stop_with_a_message(self):
        # The service shows this stderr as the warning's detail, and treats any
        # exit other than 126/127 as a monitoring failure (not a missing helper).
        stopped = b"Filesystem monitoring stopped: "
        for args, code, start, text in (
            ([], 2, b"usage: ", b"--folders-json"),
            (["--folders-json", "[1]"], 1, stopped, b"absolute path"),
            (["--folders-json", "[]", "--trusted-json", "{}"], 1, stopped, b"Trusted repositories must be"),
            *(
                (["--folders-json", "[]", "--watch-limit", value], 2, b"usage: ", b"a number from 8192 to 16384")
                for value in ("8191", "16385", "0", "+9000", "9000.0", " 9000", "0x2400", "", "9" * 40)
            ),
            *(
                (["--folders-json", "[]", *limits], 2, b"usage: ", b"0 or a number up to the watch limit")
                for limits in (
                    ["--repo-watch-limit", "8193"],
                    ["--repo-watch-limit", "9001", "--watch-limit", "9000"],
                    ["--watch-limit", "9000", "--repo-watch-limit", "9001"],
                    ["--repo-watch-limit", "all"],
                    ["--repo-watch-limit", "+1"],
                )
            ),
            (["--folders-json", "[]", "--repo-watch-limit"], 2, b"usage: ", b"expected one argument"),
        ):
            with self.subTest(args=args):
                result = self.run_helper("watch", *args)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertTrue(result.stderr.startswith(start), result.stderr)
                self.assertIn(text, result.stderr)

    def test_limits_are_accepted_in_either_order_and_up_to_their_bounds(self):
        for limits in (
            ["--repo-watch-limit", "9000", "--watch-limit", "9000"],
            ["--watch-limit=16384", "--repo-watch-limit=16384"],
            ["--watch-limit", "8192", "--repo-watch-limit", "1"],
            ["--repo-watch-limit", "0"],
        ):
            with self.subTest(limits=limits):
                watch = self.watch([], limits=limits)
                self.assertEqual(watch.line()["timedRepositories"], [])
                self.assertEqual(watch.close(), 0)

    def test_limits_belong_to_watch_only(self):
        repo = self.repository("one")
        for option in ("--watch-limit", "--repo-watch-limit"):
            for command_name in ("status", "fetch", "identity"):
                with self.subTest(option=option, command=command_name):
                    result = self.run_helper(command_name, "--folders-json", "[]", option, "8192")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(b"unrecognized arguments: " + option.encode(), result.stderr)
        # The other commands' abbreviations keep their meaning.
        result = self.run_helper("identity", "--repo", json.dumps(str(repo)))
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
