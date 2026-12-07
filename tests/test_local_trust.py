"""Machine-local repository approvals, exercised through the native helper."""

import json
import os
from pathlib import Path
import subprocess

from blackbox import HelperTest, command, needs_bwrap


class LocalTrustTest(HelperTest):
    def setUp(self):
        super().setUp()
        state = self.root / "state"
        for env in (self.env, self.git_env):
            env["XDG_STATE_HOME"] = str(state)
        self.store = state / "foamy-github" / "trusted-repositories.json"

    def request(self, body, *, reject=False):
        result = subprocess.run(
            command("trust-store"), input=body, capture_output=True, env=self.env, cwd=self.root, timeout=10
        )
        payload = self.payload(result)
        if reject:
            self.assertNotEqual(result.returncode, 0, payload)
            self.assertIsInstance(payload, dict)
            self.assertTrue(payload, "expected a structured error")
        else:
            self.assertEqual(result.returncode, 0, payload)
            self.assertIsInstance(payload, list)
        return payload

    def call(self, op, *, reject=False, **fields):
        return self.request(json.dumps({"op": op, **fields}).encode(), reject=reject)

    def entry(self, name):
        repo = self.init_repo(self.root / name, commit=False)
        (entry,) = self.trust(repo)
        self.assertTrue(entry["identity"], f"the identity helper could not pin {repo}")
        return entry

    @needs_bwrap
    def test_migration_keeps_only_matching_local_checkouts(self):
        local = self.entry("local")
        replaced = self.entry("replaced")
        Path(replaced["path"]).rename(self.root / "old-checkout")
        self.init_repo(replaced["path"], commit=False)
        other = self.entry("other")
        foreign = {**other, "identity": local["identity"]}
        missing = {**local, "path": str(self.root / "missing")}
        alias = self.root / "alias"
        alias.symlink_to(other["path"], target_is_directory=True)
        noncanonical = {**other, "path": str(alias)}
        self.assertEqual(self.call("init", entries=[foreign, missing, replaced, noncanonical, local, local]), [local])
        self.assertEqual(self.call("init", entries=[other]), [local])
        self.assertEqual(self.call("read"), [local])

    @needs_bwrap
    def test_btrfs_legacy_device_approvals_require_a_new_grant(self):
        if subprocess.check_output(["stat", "-f", "-c", "%T", self.root], text=True).strip() != "btrfs":
            self.skipTest("requires a temporary directory on Btrfs")
        kept = self.entry("kept")
        stale = self.entry("stale")

        def legacy(entry):
            path = Path(entry["path"])
            parts = []
            for directory, pin in zip((path, path / ".git"), entry["identity"].split("|"), strict=True):
                meta = directory.stat()
                parts.append(f"{meta.st_dev}:{meta.st_ino}:{pin.rsplit(':', 1)[1]}")
            return {**entry, "identity": "|".join(parts)}

        renumbered = legacy(self.entry("renumbered"))
        renumbered["identity"] = "|".join(
            f"{int(device) + 1}:{rest}"
            for device, rest in (part.split(":", 1) for part in renumbered["identity"].split("|"))
        )
        previous = legacy(kept)
        replaced = legacy(stale)
        Path(stale["path"]).rename(self.root / "old")
        self.init_repo(stale["path"], commit=False)
        # Even a matching device, inode and birth time cannot identify a Btrfs subvolume.
        self.assertEqual(self.call("init", entries=[previous]), [])
        self.store.write_text(json.dumps([previous, replaced, renumbered]))
        self.store.with_name("trust-migration-v1").write_text("1\n")
        saved = self.call("read")
        self.assertEqual(saved, [previous, replaced, renumbered])
        self.assertEqual(self.call("read"), saved)
        (row,) = self.payload(self.local_status([{"path": kept["path"], "depth": 0}], saved))["repos"]
        self.assertFalse(row["trusted"], "a legacy approval must not authorize the Btrfs checkout")
        self.assertEqual(self.call("update", before=saved, entries=[kept]), [kept])
        self.assertEqual(self.call("read"), [kept])

    @needs_bwrap
    def test_private_approvals_remain_revocable_offline(self):
        active = self.entry("active")
        revoked = self.entry("revoked")
        self.call("init", entries=[active, revoked])
        marker = self.store.with_name("trust-migration-v1")
        marker.write_text("1\n")
        path = self.env["PATH"]
        self.without_bwrap()
        self.assertEqual(self.call("read"), [active, revoked])
        self.assertEqual(self.call("update", before=[active, revoked], entries=[active]), [active])
        self.assertEqual(marker.read_text(), "1\n")
        self.env["PATH"] = path
        self.assertEqual(self.call("read"), [active])
        self.assertEqual(marker.read_text(), "1\n")

    @needs_bwrap
    def test_revocation_survives_a_missing_checkout_and_repeated_init(self):
        approved = self.entry("approved")
        self.assertEqual(self.call("init", entries=[approved]), [approved])
        repo = Path(approved["path"])
        moved = repo.rename(self.root / "moved")
        self.assertEqual(self.call("update", before=[approved], entries=[]), [])
        # Restore the very same checkout so an accidental second import could succeed.
        moved.rename(repo)
        self.assertEqual(self.call("init", entries=[approved]), [])
        self.assertEqual(self.call("read"), [])

    @needs_bwrap
    def test_stale_update_preserves_the_newer_grant(self):
        approved = self.entry("approved")
        other = self.entry("other")
        self.assertEqual(self.call("init", entries=[]), [])
        self.assertEqual(self.call("update", before=[], entries=[approved]), [approved])
        self.call("update", before=[], entries=[other], reject=True)
        self.assertEqual(self.call("read"), [approved])

    @needs_bwrap
    def test_grant_rejects_a_changed_identity(self):
        approved = self.entry("approved")
        stale = self.entry("candidate")
        self.assertEqual(self.call("init", entries=[approved]), [approved])
        Path(stale["path"]).rename(self.root / "original")
        self.init_repo(stale["path"], commit=False)
        self.call("update", before=[approved], entries=[approved, stale], reject=True)
        self.assertEqual(self.call("read"), [approved])

    def test_init_creates_private_state_and_preserves_corruption(self):
        self.assertEqual(self.call("init", entries=[]), [])
        self.assertEqual(self.store.stat().st_mode & 0o077, 0)
        self.assertEqual(self.store.parent.stat().st_mode & 0o077, 0)
        for data in (b"{", b'{"unexpected":true}'):
            with self.subTest(data=data):
                self.store.write_bytes(data)
                self.call("read", reject=True)
                self.call("init", entries=[], reject=True)
                self.call("update", before=[], entries=[], reject=True)
                self.assertEqual(self.store.read_bytes(), data)

    @needs_bwrap
    def test_obsolete_pins_do_not_block_matching_siblings(self):
        current = self.entry("local")
        old = [{**current, "identity": value} for value in ("1:2:3", "1:2:0|4:5:6")]
        self.assertEqual(self.call("init", entries=[*old, current]), [current])

    @needs_bwrap
    def test_missing_bubblewrap_leaves_migration_pending(self):
        entry = self.entry("local")
        self.without_bwrap()
        self.assertEqual(self.call("init", entries=[entry], reject=True)["code"], "UNVERIFIED")
        self.assertFalse(self.store.exists())

    @needs_bwrap
    def test_legacy_path_separators_do_not_block_migration(self):
        current = self.entry("local")
        spelling = current["path"].replace("/local", "//local") + "/"
        self.assertEqual(self.call("init", entries=[{**current, "path": spelling}, current]), [current])

    @needs_bwrap
    def test_migration_skips_entries_under_an_inaccessible_parent(self):
        local = self.entry("accessible")
        hidden = self.entry("other-home/checkout")
        parent = Path(hidden["path"]).parent
        parent.chmod(0)
        try:
            self.assertEqual(self.call("init", entries=[hidden, local]), [local])
            self.assertEqual(self.call("read"), [local])
        finally:
            parent.chmod(0o700)

    @needs_bwrap
    def test_failed_inspection_can_be_retried_before_migration_finishes(self):
        entry = self.entry("repo")
        directory = Path(entry["path"])
        directory.chmod(0)
        try:
            self.call("init", entries=[entry], reject=True)
            self.assertFalse(self.store.exists())
        finally:
            directory.chmod(0o700)
        self.assertEqual(self.call("init", entries=[entry]), [entry])

    @needs_bwrap
    def test_non_utf8_checkout_round_trips_without_changing_its_name(self):
        entry = self.entry("original")
        raw_name = os.fsdecode(b"local-\xff")
        entry["path"] = str(Path(entry["path"]).rename(self.root / raw_name))
        operand = json.dumps(entry["path"])
        result = self.run_helper("identity", "--repository-json", operand)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().strip(), entry["identity"])
        for bad in ('"relative"', "42", '"/bad\\u0000name"'):
            self.assertEqual(self.run_helper("identity", "--repository-json", bad).returncode, 2)
        self.assertEqual(self.run_helper("identity", entry["path"], "--repository-json", operand).returncode, 2)
        self.assertEqual(self.call("init", entries=[entry]), [entry])
        self.assertEqual(self.call("read"), [entry])
        self.assertEqual(self.call("update", before=[entry], entries=[]), [])
        self.assertEqual(self.call("update", before=[], entries=[entry]), [entry])

    @needs_bwrap
    def test_missing_state_does_not_repeat_a_completed_migration(self):
        old = self.entry("old")
        self.call("init", entries=[old])
        self.call("update", before=[old], entries=[])
        self.store.unlink()
        self.assertEqual(self.call("init", entries=[old], reject=True)["code"], "MISSING_STATE")
        self.assertFalse(self.store.exists())

    def test_invalid_marker_preserves_local_state(self):
        self.call("init", entries=[])
        marker = self.store.with_name("trust-migration-v1")
        for data in (b"0\n", b"damaged marker\n"):
            with self.subTest(marker=data):
                marker.write_bytes(data)
                self.assertEqual(self.call("read", reject=True)["code"], "INVALID_STATE")
                self.assertEqual(self.store.read_bytes(), b"[]\n")
                self.assertEqual(marker.read_bytes(), data)

    @needs_bwrap
    def test_initial_file_survives_an_interruption_before_the_marker(self):
        entry = self.entry("repo")
        self.assertEqual(self.call("init", entries=[entry]), [entry])
        marker = self.store.with_name("trust-migration-v1")
        marker.unlink()
        self.assertEqual(self.call("init", entries=[]), [entry])
        self.assertTrue(marker.is_file())

    @needs_bwrap
    def test_helper_uses_large_local_approval_list_without_argv(self):
        approval = self.entry("repo")
        self.call("init", entries=[approval])
        others = [{"path": f"/{i}/" + "a" * 600, "identity": approval["identity"]} for i in range(255)]
        data = json.dumps([*others, approval])
        self.assertGreater(len(data), 131072)
        self.store.write_text(data)
        folders = [{"path": approval["path"], "depth": 0}]
        result = self.local_status(folders, [*others, approval])
        self.assertEqual(result.returncode, 0, result.stderr)
        (row,) = self.payload(result)["repos"]
        self.assertTrue(row["trusted"])

    @needs_bwrap
    def test_local_approval_stays_with_its_saved_canonical_path(self):
        approved = self.entry("approved")
        self.call("init", entries=[approved])
        repo = Path(approved["path"])
        for current, trusted in [(repo, True), (self.root / "renamed", False)]:
            if current != repo:
                repo.rename(current)
                repo.symlink_to(current, target_is_directory=True)
            scan = self.local_status([{"path": str(current), "depth": 0}], [approved])
            self.assertEqual(scan.returncode, 0, scan.stderr)
            (row,) = self.payload(scan)["repos"]
            self.assertEqual(row["trusted"], trusted)

    def test_unsafe_file_permissions_and_links_refuse_to_load(self):
        self.call("init", entries=[])
        for file in (self.store, self.store.with_name("trust-migration-v1")):
            file.chmod(0o644)
            self.call("read", reject=True)
            file.chmod(0o600)
            other = file.rename(file.with_suffix(".backup"))
            file.symlink_to(other)
            self.call("read", reject=True)
            file.unlink()
            file.hardlink_to(other)
            self.call("read", reject=True)
            file.unlink()
            other.rename(file)
            self.assertEqual(self.call("read"), [])

    def test_blanket_and_local_trust_are_incompatible_for_all_commands(self):
        for mode in ["identity", "status", "watch"]:
            result = self.run_helper(mode, "--trust-repository-config", "--local-trust", "2")
            self.assertEqual(result.returncode, 2, result.stderr)

    def local_status(self, folders, snapshot):
        data = json.dumps(snapshot).encode()
        args = ("status", "--folders-json", json.dumps(folders), "--local-trust", str(len(data)))
        return subprocess.run(command(*args), input=data, env=self.env, capture_output=True, timeout=15)

    @needs_bwrap
    def test_job_trust_is_limited_to_both_its_snapshot_and_the_current_file(self):
        early = self.entry("early")
        late = self.entry("late")
        folders = [{"path": row["path"], "depth": 0} for row in [early, late]]
        self.call("init", entries=[early])
        self.call("update", before=[early], entries=[early, late])
        for disk, expected in (([early, late], [early["path"]]), ([late], [])):
            self.call("update", before=[early, late], entries=disk)
            result = self.local_status(folders, [early])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["path"] for r in self.payload(result)["repos"] if r["trusted"]], expected)

    def test_invalid_requests_leave_the_store_unchanged(self):
        self.assertEqual(self.call("init", entries=[]), [])
        update = b'{"op":"update","before":[],"entries":[]}'
        for label, body in (
            ("invalid JSON", b"{"),
            ("wrong entries type", b'{"op":"update","before":[],"entries":{}}'),
            ("missing snapshot", b'{"op":"update","entries":[]}'),
            ("oversized valid JSON", update + b" " * (17 * 1024 * 1024)),
        ):
            with self.subTest(case=label):
                self.request(body, reject=True)
                self.assertEqual(self.call("read"), [])
