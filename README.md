# Foamy GitHub

Local Git repository status, fetch, push, and pull.

![Foamy GitHub screenshot](preview.png)

## Install

Requires Omarchy 4.5 on x86_64 or aarch64,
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
   there is something to pull. They are pulled one at a time; the title shows the count pulled,
   and the warning line under it anything that failed, until the next push, pull or fetch.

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

| Setting | Default | |
|---|---|---|
| Repository folders | none | Folders to search, each with a search depth of 0 to 5 levels (up to 32 folders) |
| Detect changes automatically | on | Updates through filesystem notifications (inotify); recommended |
| Refresh every | 30 seconds | Timed refresh; with automatic detection it is only the fallback. **Off** turns polling off |
| Fetch remotes every | 15 minutes | Background `git fetch` of every repository |
| Git LFS: trust per repository | none | Shown only when a Git LFS repository is found. See [Trust model](#trust-model) |

Settings save in place (`bar.shell.updateEntryInline`, else `omarchy bar set`).
A missing or out-of-range value (say, hand-edited) reads as its default.

**Detect changes automatically** groups changes saved close together over
300 ms and checks only the affected repositories. Ignored dependency/build
directories and Git object stores aren't watched; Git worktrees and new
repositories within the search depth are picked up. Opening the popup doesn't
rescan while monitoring is live. If monitoring fails (for example, the system
watch limit is reached), the panel says so, uses the timed refresh, and
retries monitoring after 30 seconds, then 1, 2, 4… up to 30 minutes while it
keeps failing.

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
selects, could slip past them. So untrusted **status checks** also run under a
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

**Pinned repositories.** A repository's directories are opened once, and
its identity (device, inode, birth time) is taken from those open
directories. Git then runs in a private mount namespace (`bubblewrap`) where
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

Without bubblewrap the checks fall back to the snapshot overrides plus
Landlock, which leaves a race: someone who can already write into the
repository could change its config during a check. Where Landlock is missing (Omarchy's kernel has
it), status checks fall back to the snapshot overrides alone. A repository
rewritten during a check could then still run a filter; the trust settings
can't close that gap. Your global Git config, credential helpers (for example `gh auth
git-credential`) and SSH agent keep working. Repository-local credential
helpers and unusual repository-local SSH commands don't apply to automatic
fetches: such a repository shows the authentication error on its row, and you
can fetch it in lazygit. A partial clone whose status needs a missing object
shows an error on its row instead of downloading it. Your global
`core.hooksPath` hooks don't run for automatic commands. Files tracked with Git LFS that you touched can count as
changed until Git refreshes its index. **Push and pull** are explicit actions
on one repository and run with its normal Git config and hooks, exactly like
`git push` in a terminal. An explicit pull has a 30-minute deadline for fetching
and checking out large Git LFS files. If a pull is interrupted, inspect the
working tree in lazygit before retrying.

Requires Git 2.31 or later (`GIT_CONFIG_COUNT`); `--no-auto-maintenance`
needs 2.29.

### Per-repository trust (Git LFS)

Trust is per repository. It only matters for repositories that use Git LFS,
because there the hardened checks can't run LFS's own filter. A repository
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
  fetches, so its counts are exact.
- **Settings → Git LFS** lists only LFS repositories, each with a toggle; the
  (i) beside the title opens the full explanation inline. The section is
  hidden when none is found. Trust you gave a repository that no
  longer uses LFS, or that isn't found anymore, is kept as it is, not deleted;
  it just isn't listed.

If `repositoryFolders` or `trustedRepositories` in `shell.json` was edited
into a shape the widget can't read, that list counts as empty (no folders
are checked, no repository is trusted). Settings names the list, and its
editor stays locked, because saving from the panel would replace every entry
you had. Fix the list in `shell.json` and the editor unlocks.

Taking trust away applies at once: a status check or fetch that is still
running with that repository trusted is stopped (its Git processes too) and
runs again without it. Giving trust stops nothing; it applies from the next
check or fetch.

Trust is stored as the repository's real path (symlinks resolved) plus the
identity of its Git directory: device, inode and birth time
(`trustedRepositories`). A moved or renamed repository is untrusted again, and
so is a different repository that later appears at the same path (deleted and
re-cloned, or swapped in). It shows the LFS button again. On a filesystem
without a birth time (`statx` reports none), device and inode alone could be
reused by a replacement, so trust isn't offered there: the row's LFS note and
the Settings row say so and stay untrusted. The identity offered is the one of the directories the
check actually inspected (its pin). When you trust a repository, the panel
pins it again and saves trust only if the identity still matches; otherwise
it says "Repository changed; refresh and try again" and saves nothing.
Repositories that don't use LFS never show any of this.

**From the earlier global switch:** if you had turned on **Trust repository
config** (an earlier build of 1.1) for all repositories, the panel migrates it
once. After
the first complete scan, the LFS repositories found then become trusted and
the global switch is cleared. Non-LFS repositories lose nothing visible: trust
only changed fsmonitor speed and hooks for them.

## Limits

Repository checks stream Git status without retaining file lists. A timeout,
resource limit or Git error shows **Status unavailable** for that repository
and disables push/pull until a fresh check succeeds; other repositories keep
updating. An incomplete folder scan reports an error; it never silently lists a
subset.

Checks allow 16 MiB of Git output and 15 seconds per status command, with at
most four commands at once. Folder discovery allows 256 repositories and
100,000 directory entries within five seconds per traversal. Monitoring allows
8,192 watches and 32,768 repository-to-directory associations. Shell messages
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
python3 tests/runtime-pullall.py                   # Pull all over local Git repositories, a failing and a refused step (also in Norwegian), and opening lazygit
python3 tests/runtime-watcher.py                   # one watcher start at shell start, then a failing watcher's stderr, or none: fake helper, bounded, in English and Norwegian
python3 tests/runtime-lifecycle.py                 # helper jobs across unload, trust and folder edits, the LFS trust flow, the folder chooser, failures kept on the warning line, push texts in Norwegian, the text under an empty list and IPC (fake helper, fake NetworkManager)
python3 tests/runtime-stored.py                    # an invalid folder or trust list in shell.json is named and kept
~/GitHub/Personal/foamy-kit/preview/render.py .
```

The runtime tests and the preview target Omarchy 4.5, the installed
`/usr/share/omarchy/shell` (`FOAMY_HOST_45` selects another shell tree).
