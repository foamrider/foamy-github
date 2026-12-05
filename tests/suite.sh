#!/bin/bash
# foamy-github's own tests; tests/validate.sh runs this after the linters.
#   --ci    no Quickshell, no Omarchy host: the node tests and the Python unit
#           suite, which runs the helper over temporary Git repositories
#   --fast  skip the other architecture's qemu-user run and the offscreen
#           Quickshell runtime tests
# The other architecture's helper runs the unit suite too when this machine
# can execute it (qemu-user binfmt on x86_64), with core dumps off.
set -uo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." || exit 1
ci=0 fast=0
for arg in "$@"; do
  case $arg in
    --ci) ci=1 ;;
    --fast) fast=1 ;;
    *)
      echo "suite.sh: unknown argument $arg" >&2
      exit 2
      ;;
  esac
done
status=0
run() {
  echo "== $*"
  "$@" || status=1
}
skip() { echo "SKIP $*"; }

# Ubuntu 24.04 ships the user-namespace policy for /usr/bin/bwrap as an extra
# AppArmor profile. Provision it only on the disposable hosted runner.
if ((ci)) && [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]; then
  probe=(/usr/bin/bwrap --ro-bind / / --dev /dev --unshare-pid --proc /proc -- /usr/bin/true)
  if ! "${probe[@]}"; then
    sudo -n apt-get update || exit 1
    sudo -n apt-get install -y --no-install-recommends bubblewrap || exit 1
    if ! "${probe[@]}"; then
      (
        profile_dir=$(mktemp -d "${RUNNER_TEMP:?}/bwrap-profile.XXXXXXXX") || exit 1
        cd "$profile_dir" || exit 1
        apt-get download apparmor-profiles || exit 1
        dpkg-deb --extract ./apparmor-profiles_*.deb . || exit 1
        sudo -n apparmor_parser --add ./usr/share/apparmor/extra-profiles/bwrap-userns-restrict
      ) || exit 1
      "${probe[@]}" || exit 1
    fi
  fi
fi

run node --test tests/model.test.js tests/preferences.test.js
run python3 -I -m unittest discover -s tests -p 'test_*.py'

other=aarch64
[[ $(uname -m) == aarch64 ]] && other=x86_64
helper="$PWD/bin/$other/foamy-github-helper"
# -h prints the usage (and touches nothing), when this machine can run it at all.
if ((fast)); then
  skip "the $other helper: --fast"
elif "$helper" -h 2>/dev/null | grep -q '^usage: foamy-github-helper'; then
  (
    ulimit -c 0
    FOAMY_HELPER="[\"$helper\"]" run python3 -I -m unittest discover -s tests -p 'test_*.py'
    exit $status
  ) || status=1
else
  skip "the $other helper: this machine can't run it (no qemu-user binfmt)"
fi

if ((ci || fast)); then
  skip "tests/runtime-*.py and the kit's i18n_runtime.py: offscreen Quickshell"
else
  for test in panel pullall trustprompt watcher watch-limit lifecycle stored; do
    run python3 "tests/runtime-$test.py"
  done
  if [[ -n ${FOAMY_KIT:-} ]]; then
    run python3 "$FOAMY_KIT/preview/i18n_runtime.py" .
  else
    skip "the kit's i18n_runtime.py: FOAMY_KIT is not set"
  fi
fi
exit $status
