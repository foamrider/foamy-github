# Foamy GitHub

Local Git repository status, fetch, push, and pull.

![Foamy GitHub screenshot](preview.png)

## Install

Requires Omarchy 4.5 or 4.6 on x86_64 or aarch64,
Git, Bash, `bubblewrap` (standard on Omarchy), `jq` and `wl-clipboard`. The
plugin's helper is a bundled static binary (`bin/<arch>/foamy-github-helper`),
so nothing is built on install; on other CPUs the panel says the helper isn't
available. Opening a repository requires `lazygit` and Omarchy's terminal
launcher; **Browse for folder** opens the desktop's folder chooser through
xdg-desktop-portal (standard on Omarchy; the helper asks it over the session
bus).

```sh
omarchy plugin add https://github.com/foamrider/foamy-github.git --enable
```

## Use

1. Left-click the widget, open **Settings** (cog or `s`) and add your repository folders.
2. Choose how many levels deep to search each folder, and the refresh intervals.
3. Refresh (the button in the popup footer, `r`, or middle-click the widget) fetches remotes and updates status.
4. A repository's arrows push or pull; the terminal button (or Enter) opens it in lazygit.
5. **Pull all** (the arrow onto a line left of the cog, or `p`) pulls every repository a row's
   pull arrow would: behind, with no local changes and nothing to push. It shows only when
   there is something to pull. They are pulled one at a time, and only repositories you
   [trust](#per-repository-trust). When some of them aren't trusted yet, Pull all first
   names them (label and path), says what trust means, and asks: **Trust and pull** saves
   trust for exactly those repositories and pulls everything, **Skip** pulls only the
   trusted ones, and Back or Esc (or closing the popup) pulls nothing. Before an answer,
   closing saves nothing. After **Trust and pull**, closing cancels only the pull: the
   save still ends, and the warning line says either that it failed or "Trust saved;
   Pull all didn't start" (the prompt says this while it waits). The prompt also names
   the repositories that can't be trusted (no identity, see below); Pull all leaves
   them out either way; when no prompt opens, the warning line counts them. The answer
   applies to the repositories the prompt was opened for: if they or the repository
   folders change before Pull all starts, the warning line explains why the pull did not start.
   Changing folders closes an open prompt as soon as its pending save ends, or immediately
   when there is no pending save. After **Trust and pull**, Pull all starts once
   its own save succeeded, the local store confirms the new trust, and a status check
   with it has run; when the approval doesn't take effect within 10 seconds, Pull
   all doesn't start ("Trust saved; Pull all didn't start") and you can run it again.
   After **Skip**, it starts once a running check ends. Each
   repository is asked about once; its tooltip counts those not trusted yet. The
   title shows the count pulled, and the warning line under it the repositories left out
   ("Not pulled: …"; pull each with its own arrow) and anything that failed, until the
   next push, pull or fetch.

The popup lists repositories that need attention: ahead, behind, changed, or
whose last fetch failed. A failed fetch is shown on the repository's row, in
red after its status line (for example `main · 10 changed · No origin remote
configured…`); hover it for the full message. The footer shows how many
repositories were found, when their status was last updated (hover it for
the last remote sync), and Refresh, which spins while a fetch runs.

Keyboard: arrows or `hjkl` move one cursor through the rows, Pull all (when shown), Settings
and Refresh (hovering moves the same cursor); Enter activates; `r` refreshes;
`p` pulls all; `s` opens Settings; Esc closes (or leaves Settings); Tab and Shift+Tab move to
the next bar panel.
IPC: `omarchy-shell foamy.github open|close|toggle|settings|refresh|status`
(`refresh` fetches remotes and answers `ok` when the fetch started, else
`busy`, `offline` or `unavailable` when the helper can't run on this CPU;
`status` prints JSON).

## Settings

Select a repository folder to edit its path and search depth. At depth 0 the plugin checks only that folder.
Open **Advanced** for live monitoring and the local and remote update intervals. The watch usage meter shows how many directory watches the running helper has installed against its total limit. **Trusted repositories** opens the searchable approval list.

| Setting | Default | |
|---|---|---|
| Repository folders | none | Folders to search, each with a search depth of 0 to 5 levels (up to 32 folders) |
| Detect changes automatically | on | Updates through filesystem notifications (inotify); recommended |
| Watch at most | 8,192 | Maximum directory watches across all repositories. Choose 16,384 for a larger collection |
| Skip large repositories | off | Use timed refresh for a repository above its own directory threshold, even when the total limit has room |
| Skip repositories above | 4,096 | Applies when skipping large repositories. Repositories at the threshold still get live updates |
| Refresh every | 30 seconds | Interval for repositories without live updates. **Off** disables timed local checks. A manual refresh or a completed remote fetch still checks local status |
| Fetch remotes every | 15 minutes | Background `git fetch` of every repository |
| Trusted repositories | none | Opens a searchable list of Git LFS repositories and saved approvals. See [Per-repository trust](#per-repository-trust) |

Settings save in place (`bar.shell.updateEntryInline`, else `omarchy bar set`).
A missing or out-of-range value (say, hand-edited) reads as its default.

**Detect changes automatically** groups changes saved close together over
300 ms and checks only the affected repositories. It watches non-ignored
worktree directories, directories with tracked files and Git metadata,
including shared refs in linked worktrees and repository-specific config,
ignore and attribute files. Git object stores are excluded. LFS storage,
rerere caches and T3 checkpoint indexes are skipped except for the parent
directories of explicitly configured inputs. Editing or replacing one of
those inputs refreshes status. A repository with branch-conditioned config,
a path Git must expand at runtime, a nonstandard submodule Git directory,
a symlink in a configured input or submodule Git directory, or a hard-linked
input file uses the broader metadata walk. It watches physical directories
inside the existing roots.
With **Skip large repositories** on, the watch limit for one repository counts
the directories the plugin would watch, including Git metadata. Settings lists
the repositories using timed refresh. Each interval checks their status and
rechecks the size of one in turn. A repository that fits again resumes live
updates. Manual refresh rechecks all repositories, including when the network is offline. New repositories within
the search depth are picked up.
Opening the popup doesn't rescan while monitoring is live. If monitoring
fails (for example, the remaining live repositories exceed the total limit), the panel explains the
failure and uses the configured timed refresh. It retries monitoring after
30 seconds, then 1, 2, 4… up to 30 minutes while it keeps failing.

On Omarchy 4.5, which draws a bar on every monitor, the status helper,
filesystem watcher, timers and IPC target run once per shell, not once per
monitor.

## Trust model

The widget runs Git by itself, in every repository it finds: `status`,
`ls-files` and `rev-parse` on every change, and `git fetch` on a timer. A
repository's own Git config (`.git/config`, `config.worktree` and any file they
include) and its attributes can make Git run programs. A repository unpacked
from an untrusted archive into one of your folders could otherwise run code
just by being there.

So unless you trust that repository, automatic status checks run with
overrides that Git applies after all config files and includes. They are
passed as `GIT_CONFIG_COUNT`/`KEY`/`VALUE` pairs, so key names can't be
misparsed. Automatic fetches don't read the repository's config at all; see
below.

| Vector | Status checks | Automatic fetch |
|---|---|---|
| `core.fsmonitor`, untracked cache | off | off |
| Hooks (`core.hooksPath`, `.git/hooks`) | off (`/dev/null`) | off |
| Clean/smudge/process filters, including global ones such as Git LFS that the repository's attributes select (LFS reads repository settings like `lfs.extension.*`) | off for every defined filter | off |
| Submodule worktrees | not inspected | not fetched |
| `credential.helper` (repository-local) | — | never read (only your global/system config applies) |
| `core.sshCommand` (repository-local) | — | never read: custom SSH commands in a repository's own config apply only to trusted repositories. Your global one, `GIT_SSH_COMMAND`, or `ssh -o BatchMode=yes` is used |
| `core.askPass`, prompts | — | off: `GIT_ASKPASS=""` unless you set it, `SSH_ASKPASS_REQUIRE=never`, SSH `BatchMode` |
| `core.gitProxy` (repository-local) | — | never read |
| Transports (`ext::`, `fd::`, `file://`, remote helpers, `remote.*.vcs`, `protocol.*`, every subsection spelling) | none | only http(s), ssh and git, plus remote helpers your own config allows `always` (`user` isn't enough for an automatic fetch) |
| Local origins (a path, `file://`, relative, `~`, or an `insteadOf` rewrite to one) | — | skipped: "Automatic fetch skipped: local origins need a trusted repository." Trusted repositories fetch them |
| Symlinked or foreign-owned Git-directory paths (`objects`, `refs/remotes/origin`, `packed-refs`, `shallow`, …), `objects/info/alternates` | — | fetch refused with a message (alternates: untrusted only) |
| On-demand fetches of missing objects from a promisor remote (partial clone) | off (`GIT_NO_LAZY_FETCH=1`, and no transport on older Git). Trusted repositories fetch them like Git in a terminal | — |
| `remote.*.uploadpack` | — | `--upload-pack=git-upload-pack` |
| `http.*` / `remote.*.proxy` (proxy, TLS, CA, cookies, extra headers, resolve) | — | never read: your own global/system values (for example a private CA) apply as usual |
| `core.alternateRefsCommand` | — | neutral |
| Automatic maintenance / gc (`gc.recentObjectsHook`, `maintenance.*`, `gc.auto`) | — | not run (`--no-auto-maintenance`) |
| Commit-graph write | — | off |

Include files (`include.path`, `includeIf`) are covered: the overrides come
after them.

The overrides are worked out from a snapshot of the repository's config, but
each Git command reads the config again. A repository changed during a check,
for example by an include adding a filter that `.gitattributes` already
selects, could slip past them. Where available, untrusted **status checks** also run under a
[Landlock](https://docs.kernel.org/userspace-api/landlock.html) execute
restriction, applied by the helper itself right before it starts Git (inside
the namespace below when there is one): only the Git binary and its loader
may be executed, so no filter, hook, shell or helper can start at all.

A plain filter that can't run passes the content through, so counts stay
right. A `required` one fails the check, which then shows **Status
unavailable**. This costs about 0.6 ms per Git call (measured: 8.2 vs 7.6 ms
for `git --version` in the namespace).

**Automatic fetches** can't run under that restriction, because they need ssh
and your credential helpers. Instead, Git fetches the repository in place,
with a read-only minimal config mounted over the repository's own (in a
private mount namespace, see below). That config holds only the snapshot's
remote URLs (none when the origin comes from your own config), the origin's
fetch refspecs and tag option, repository format and partial-clone settings.
One function decides which keys survive, for this and the status overlay.

Git reads your system and global config natively, against the repository's
real path. So `includeIf` (gitdir, onbranch, hasconfig), bare booleans, empty
resets, `insteadOf`, relative and `~` origins all behave exactly as in a
terminal. The repository's own config is never read during a fetch. Hooks
are off, and objects, refs and the shallow file are written by Git itself.
Existing tags and `origin/HEAD` are left alone. Reftable, SHA-256, worktrees,
shallow and partial clones work as usual.

**Pinned repositories.** The helper opens the repository's directories once and
reads each directory's filesystem identity, inode and birth time from its
open file descriptor. Git then runs in a private mount namespace (`bubblewrap`) where
the repository's paths are bound to exactly those directories. A rename or
symlink swap during a check therefore can't make a trusted check run another
repository's config, and can't redirect a fetch's objects or ref updates. In that namespace the whole filesystem and the worktree are read-only;
only the pinned Git directories are writable. `/dev` is a fresh minimal one
(null, zero, full, random, urandom, tty), so nothing of the host's `/dev`,
`/dev/shm` included, is reachable. It has its own process, IPC and UTS
namespaces and `/proc`, so no outside process is visible (and
`/proc/<pid>/root` can't lead back to the host's mounts), and it ends with
the helper. `/tmp` and `/run` (the ssh agent socket) are the read-only host
view, and the network is shared. Only your own user ID exists inside, so
root-owned files appear owned by `nobody`. ssh refuses included config files
like that, so a copy of `/etc/ssh/ssh_config.d` owned by you, with the same
content, is mounted over it. So a symlink anywhere inside
them that points into another repository (for example below
`refs/remotes/origin`) can't be written through, and the fetch fails
instead. Helpers that run there (ssh, your credential helpers) can read what
they need but can't write outside the Git directory. This
applies to trusted checks and fetches, and to every automatic fetch. The
pin comes first: the trust check and the config snapshot are read through
it. Every Git command gets `GIT_DIR`, `GIT_COMMON_DIR` and `GIT_WORK_TREE`
pointing at the pinned directories, and read-only copies of the `.git` file
and `commondir` (as read when pinning) are mounted over the originals, so
rewriting either can't send Git elsewhere. The
identity covers the worktree as well as the Git and common directories, so
a different worktree whose `.git` file points back at the original Git
directory isn't trusted either. Trust covers one repository: submodule
worktrees aren't inspected or fetched in automatic runs, even for trusted
repositories. Without
bubblewrap, trusted repositories are checked like untrusted ones, and
automatic fetches of untrusted repositories are skipped with a message.

With bubblewrap, untrusted status checks also run in the pinned, read-only
namespace with a frozen minimal config mounted over the repository's own. It
holds only the repository format, worktree and ignore settings, the
branch/remote mapping for upstream counts, and the remote URLs; there are no
filter, fsmonitor, hooks or other driver keys. The URLs are only context, so
your own `includeIf "hasconfig:remote.*.url:…"` matches as in a terminal (an
included `core.excludesFile` still applies). Untrusted status checks never
contact a remote: no transport is allowed and a partial clone's missing
objects are never fetched on demand (`GIT_NO_LAZY_FETCH`). Trusted ones
behave like `git status` in a terminal and may fetch them. A mid-check edit to the repository's config is
therefore invisible to Git, and Landlock stays on as a second layer. Values
are kept as Git read them: a bare boolean (`filemode` with no value, which is
true) stays a bare key, not an empty value (false).

Without bubblewrap, untrusted status checks use the snapshot overrides and
Landlock. The config can change between Git commands, but the exec restriction
still applies. Without Landlock, the pinned namespace and frozen config
protect the check. If neither protection is available, the row shows **Status
unavailable** before Git reads the repository. Open it in lazygit to inspect it.

Your global Git config, credential helpers (for example `gh auth
git-credential`) and SSH agent keep working. Repository-local credential
helpers and unusual repository-local SSH commands don't apply to automatic
fetches: such a repository shows the authentication error on its row, and you
can fetch it in lazygit. A partial clone whose status needs a missing object
shows an error on its row instead of downloading it. Your global
`core.hooksPath` hooks don't run for automatic commands. Files tracked with Git LFS that you touched can count as
changed until Git refreshes its index. **Push and pull** are explicit actions
on one repository and run with its normal Git config and hooks, exactly like
`git push` in a terminal. **Pull all** pulls repositories you didn't pick one
by one, so it runs that config only in a repository with a saved approval
(its path and identity) for its current identity; the earlier global switch
is not one. The helper checks this for each repository right before its
pull, from a fresh pin, with the trust of that moment: trust taken away
during Pull all applies to the repositories still queued. Before it starts,
Pull all asks about the repositories that aren't trusted yet (see Use, step
5). A repository that still isn't trusted (you chose Skip, or its identity
changed) is left out without running Git, and the warning line names it. A
repository without an identity can't be trusted: it is left out too, and the
warning line gives how many there were. Without bubblewrap, or when the pull's own namespace
can't start, Pull all pulls nothing and says that instead. A trusted one is pulled like a row's pull, but every
Git command of that step runs through the pin: the pull in a namespace where
the pinned directories are bound over their paths and the rest of the system
stays as it is, and the reads after it (the commit count) in the read-only
one, without lazy fetches. The pull never enters submodules
(`--no-recurse-submodules`, whatever `fetch.recurseSubmodules` or
`submodule.recurse` say): trust covers one repository. A checkout swapped in
at the path before the step's last check is refused ("The repository changed
during the check"); one swapped in after it, until the pull's namespace is
set up, or after the pull, is neither pulled nor read. For a repository with
a plain `.git` directory, Git starts in the pinned worktree (bubblewrap's
`--chdir`) and gets no path to it, so a rename while the pull runs mostly
doesn't redirect it. Short windows remain: between setting up the namespace
and the `--chdir`, and when `git pull` and the `git merge` it runs start,
since Git then changes into its worktree again by its absolute name. A
linked worktree or a separate Git directory needs `GIT_DIR`,
`GIT_COMMON_DIR` and `GIT_WORK_TREE`, which are path names: Git resolves them
again during the pull, so a rename of the checkout or a parent folder while
the pull runs can redirect what it reads or writes later. Only a process
that can rename the checkout or a parent folder can use these windows, and
such a process already acts as you; a repository's content or a remote
can't. Git also follows a `.git` replaced inside the approved checkout after
the namespace is set up; that needs write access inside the checkout. None
of Git's repository-local variables (`GIT_DIR`, `GIT_WORK_TREE`,
`GIT_INDEX_FILE` and the rest of `git rev-parse --local-env-vars`) is
inherited by any of the helper's Git commands; each command names its
repository itself. Your own `GIT_CONFIG_COUNT` settings are kept. Before
the checks, Pull all asks Git where it would work, started exactly as the
pull starts (same namespace, binds, directory and environment), and goes on
only when Git names the pinned worktree and Git directory. Otherwise (for
example a `core.worktree` in the repository's config, which would send the
pull to another folder than the one checked) the warning line says that Git
would work in another folder; when Git can't answer, it says Pull all
couldn't check. Either way nothing is pulled.
Each step carries only its own approval: its path at the identity Pull all
started with, so a checkout swapped in and approved while Pull all runs
isn't pulled. An explicit pull has a 30-minute deadline for fetching
and checking out large Git LFS files. If a pull is interrupted, inspect the
working tree in lazygit before retrying.

Requires Git 2.31 or later (`GIT_CONFIG_COUNT`); `--no-auto-maintenance`
needs 2.29.

### Per-repository trust

Trust is per repository. The panel offers it in two places: on the rows of
repositories that use Git LFS, because there the hardened checks can't run
LFS's own filter, and in **Pull all**, which pulls only trusted repositories
and asks before it meets others. **Trust and pull** saves each listed
repository's trust at the identity the prompt was built from; if a repository
changes after that, the helper refuses its pull. The prompt closes, saving
nothing, when the list it shows changes while it is open. A repository
counts as using LFS when its top-level `.gitattributes` (or the Git
directory's `info/attributes`) sets `filter=lfs`, or it has a top-level
`.lfsconfig`. Detection is a few bounded, no-follow file reads: no Git
command, nothing from the repository runs. Live monitoring reads them again
when it rescans a repository (found, refreshed, or one of those files
changed), not on every update. An `lfs/` folder in the Git directory doesn't
count: git-lfs creates one in any repository it touches and keeps it after a
repository stops using LFS. A `.gitattributes` only in a subdirectory isn't
seen.

- **Untrusted LFS repository:** an **(i) LFS** button after its status line.
  Click it (or Enter on it with the keyboard cursor) to open a note under the
  row: LFS files you edited may show as changed until Git refreshes, and a
  **Trust this repository** button. Click the button again to fold the note.
- **Trusted:** a quiet **LFS** chip replaces the button. That repository runs its
  own Git config, including LFS, hooks and filters, in automatic checks and
  fetches, so its counts are exact, and Pull all pulls it.
- **Settings → Trusted repositories** opens a list you can search by name or path. It lists every LFS repository found,
  every other repository found that is trusted, and every other saved
  approval, marked "not found" (its checkout is missing, offline or
  replaced), each with a toggle. The info button next to **How trust works** opens the full explanation. A toggle turns trust on only for an LFS repository; for
  the others it only removes trust (the next Pull all asks again). The
  page shows an empty state when there is nothing to list.

Keep `repositoryFolders` in `shell.json` to share folder choices across machines.
If its format is invalid, Settings shows an error and locks the folder editor
until you correct the list.

Approvals belong to the current account on this machine. The helper writes
`$XDG_STATE_HOME/foamy-github/trusted-repositories.json`, usually
`~/.local/state/foamy-github/trusted-repositories.json`. Only the account
owner can read or write the file. If it is damaged or missing after migration,
the plugin grants no trust and Settings shows an error. Restore the private
file from a local backup, or set its contents to `[]` with mode `0600` to
start with no approvals. Select Retry in Settings after the repair.

Taking trust away applies at once: a status check or fetch that is still
running with that repository trusted is stopped (its Git processes too) and
runs again without it. Giving trust stops nothing; it applies from the next
check or fetch.

Trust is stored as the repository's real path (symlinks resolved) plus the
identity of its worktree, Git directory and any separate common directory.
On Btrfs each directory is identified by filesystem UUID, subvolume ID,
inode and birth time. The kernel can assign a different device number
after a reboot. Other filesystems keep the device, inode and birth time.
A Btrfs approval saved with only a device number, inode and birth time needs
fresh approval because the old record cannot identify the original subvolume.
Existing private entries remain available to revoke. On other filesystems,
approvals continue to match the same device, inode and birth time. A moved or renamed repository
is untrusted again, and so is a different repository at the same path (deleted and
re-cloned, or swapped in). It shows the LFS button again. On a filesystem
without a birth time (`statx` reports none), device and inode alone could be
reused by a replacement, so trust isn't offered there: the row's LFS note and
the Settings row say so and stay untrusted. The identity offered is the one of the directories the
check actually inspected (its pin). When you trust a repository, the panel
pins it again and saves trust only if the identity still matches; otherwise
it says "Repository changed; refresh and try again" and saves nothing.
Repositories that don't use LFS show none of the row's LFS controls.

On first use, the plugin imports saved `trustedRepositories` entries from
`shell.json` only when the canonical path and filesystem identity both match
a checkout on this machine. It expands an explicit `~/` against the current
home. A bare relative path is invalid. Missing or replaced checkouts and
old entries without a complete identity need fresh approval in Settings.
An entry below an inaccessible directory, such as another user's private
home, is skipped. If inspecting your checkout fails after the helper finds
it, repair the folder access and choose Retry. The old global switch grants no
approvals. Each account migrates independently, so keep the shared list until
all accounts have migrated. A saved local list, including an empty one,
takes precedence. Later changes to the shared list cannot restore a revoked
approval. If Settings reports a damaged migration marker, restore
`trust-migration-v1` from a local backup in the same directory. Keep
`trusted-repositories.json` in place so existing approvals and revocations
survive the repair.

## Limits

Repository checks stream Git status without retaining file lists. A timeout,
resource limit or Git error shows **Status unavailable** for that repository
and disables push/pull until a fresh check succeeds; other repositories keep
updating. An incomplete folder scan reports an error; it never silently lists a
subset.

Checks allow 16 MiB of Git output and 15 seconds per status command, with at
most four commands at once. Folder discovery allows 256 repositories and
100,000 directory entries within five seconds per traversal. Monitoring allows
8,192 watches by default (optionally 16,384) and 32,768 repository-to-directory associations. Shell messages
and cached sync state are limited to 8 MiB. Pull requires a clean, non-diverged
branch with an upstream and is fast-forward only. Works with any Git host.

Repository-folder paste reads at most 16 KiB with a two-second deadline.

## Verifying the helper binaries

`bin/x86_64/foamy-github-helper` and `bin/aarch64/foamy-github-helper` are compiled from the Rust source in this repository: `native/`, the
shared crate in `kit/rust/`, the dependencies locked in `Cargo.lock` and the
toolchain pinned in `rust-toolchain.toml`, with the build tool in
`kit/native/`. The build is reproducible. `native/native.pin` records the
toolchain, a hash of every build input (`source`) and the SHA-256 of each
binary.

**CI.** The [Verify native helpers](https://github.com/foamrider/foamy-github/actions/workflows/verify-native.yml)
workflow rebuilds both binaries on a GitHub-hosted runner for every push,
compares them byte for byte with `bin/`, and attests the rebuilt files. To
check the committed files against that attestation (GitHub CLI):

```sh
gh attestation verify bin/x86_64/foamy-github-helper --repo foamrider/foamy-github \
  --signer-workflow foamrider/foamy-github/.github/workflows/verify-native.yml \
  --deny-self-hosted-runners
gh attestation verify bin/aarch64/foamy-github-helper --repo foamrider/foamy-github \
  --signer-workflow foamrider/foamy-github/.github/workflows/verify-native.yml \
  --deny-self-hosted-runners
```

Add `--source-digest <commit>` to require a particular commit.

**Yourself.** You need `rustup`, Python 3.11 or newer and `file`. From a
checkout of this repository at the commit you want to check:

```sh
rustup toolchain install "$(awk '$1 == "toolchain" { print $2 }' native/native.pin)" \
  --profile minimal --target x86_64-unknown-linux-musl,aarch64-unknown-linux-musl
kit/native/build-native.sh . --verify
```

It builds both binaries from scratch in `~/.cache/foamy-native/` (nothing is
written to the checkout), compares them byte for byte with `bin/`, checks
that the kit files are unmodified and that `native.pin` matches the source,
and ends with `verify OK (foamy-github-helper, <toolchain>, both arches reproducible)`.

### Building the helper yourself

To run binaries you built instead of the committed ones, build them in the
installed plugin with the same toolchain, then run `omarchy restart shell`:

```sh
cd ~/.config/omarchy/plugins/foamy.github
kit/native/build-native.sh .
```

The build is reproducible, so `git status` shows no change when your
binaries match the release, and `omarchy plugin update` still applies.

## Remove

```sh
omarchy plugin remove foamy.github
```

Removal stops repository monitoring and scheduled fetches (the helpers stop
their Git processes when the shell stops them). Your repositories,
Git configuration, authentication, and cached status remain on disk.

Local approvals and the migration marker stay in
`$XDG_STATE_HOME/foamy-github` (usually `~/.local/state/foamy-github`).
Omarchy manages the plugin entry in `shell.json`. Packages and data outside
the plugin directory are retained unless you remove them separately.

## License

Licensed under [MIT](LICENSE), with [Omarchy](LICENSE-OMARCHY) and
[Lucide](LICENSE-LUCIDE) notices.

Provided **as is**, without warranty or guaranteed support. Use at your own risk.

## Language

Language follows **Omarchy → Setup → Language** (English and Norwegian
catalogs; other languages fall back to English).

## Development

`kit/` holds shared components copied from [foamy-kit](https://github.com/foamrider/foamy-kit); edit them there, not here.

The helper is Rust (`native/`, its contract at the top of
`native/src/main.rs`), built with the tool in `kit/native/` into committed static
binaries for x86_64 and aarch64 (reproducible; `native/native.pin` records
the sources and checksums). After changing `native/`, rebuild and commit
`bin/` with the pin:

```sh
export CARGO_TARGET_DIR=~/.cache/foamy-native/foamy-github   # never a target/ in the plugin
kit/native/build-native.sh . --test   # fmt, clippy, cargo test
kit/native/build-native.sh .          # both arches, native.pin
kit/native/build-native.sh . --verify # byte-identical clean rebuild
```

All checks run with one command (foamy-kit's "Tooling"; `mise install`
first, for the pinned linters):

```sh
tests/validate.sh          # kit-check, linters, formatters, native tests, then tests/suite.sh
tests/validate.sh --ci     # what GitHub's runner does: no Quickshell or Omarchy host
tests/validate.sh --fast   # no native tests, no offscreen runtime tests
```

`tests/suite.sh` is this repository's part of it: the node tests and the
unit suite (and on the other architecture without `--fast`, when this machine
can run it), then, without `--ci` or `--fast`, every runtime test below. The
individual commands:

The unit tests (Python, dev only) run the helper as a process: this machine's
binary by default, another one with `FOAMY_HELPER` (the aarch64 build runs
through qemu binfmt; qemu-user has no Landlock, so those checks skip).

```sh
node --test tests/model.test.js tests/preferences.test.js
python3 -m unittest discover -s tests -p 'test_*.py'
FOAMY_HELPER='["bin/aarch64/foamy-github-helper"]' python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/stress.sh                               # the unit suite, 40 runs, 4 at a time
bash tests/kit-check.sh
python3 ~/GitHub/Personal/foamy-kit/preview/i18n_runtime.py .   # live language switching (the kit's catalog check)
python3 tests/runtime-panel.py                     # offscreen on 4.5, needs foamy-kit
python3 tests/runtime-pullall.py                   # Pull all over local Git repositories, a failing and a refused step, trust revoked during the run (also in Norwegian), and opening lazygit
python3 tests/runtime-trustprompt.py               # Pull all's trust prompt (polling and live monitoring): held keys, Esc, closing, Skip during a refresh, a list or folders that change, Trust and pull by keys, Esc while it waits, trust that doesn't take effect, a slow or failed local save, migration and revocation across a restart
python3 tests/runtime-watch-limit.py               # mixed live and timed status, global fallback and recovery
python3 tests/runtime-watcher.py                   # one watcher start at shell start, then a failing watcher's stderr, or none: fake helper, bounded, in English and Norwegian
python3 tests/runtime-lifecycle.py                 # helper jobs across unload, trust and folder edits, the LFS trust flow, the folder chooser, failures kept on the warning line, push texts in Norwegian, the text under an empty list and IPC (fake helper, fake NetworkManager)
python3 tests/runtime-stored.py                    # invalid shared folder settings and corrupt local approvals are reported and preserved
~/GitHub/Personal/foamy-kit/preview/render.py .
```

The runtime tests and the preview target Omarchy 4.5, the installed
`/usr/share/omarchy/shell` (`FOAMY_HOST_45` selects another shell tree).
