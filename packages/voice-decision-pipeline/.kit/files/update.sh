#!/usr/bin/env bash
# Update voice-decision-pipeline to its newest release, then re-run the installer.
#
# "Newest" is whatever the release lookup below reports. A draft is never
# offered, and a pre-release (1.3.0-rc2, 2.0.0-beta1) only on the pre-release
# channel, which --pre turns on for this install and --stable turns off. This
# downloads that release's voice-decision-pipeline.tar.gz asset and extracts it over this
# directory, so it works the same whether you installed from a downloaded
# tarball or a git clone — no git required.
#
#   ./update.sh                  check, ask, upgrade, reinstall
#   ./update.sh --check          report what is available and stop
#   ./update.sh --yes            no prompts (the reinstall inherits this)
#   ./update.sh --pre            follow pre-releases from now on, then update
#   ./update.sh --stable         follow stable releases only from now on
#   ./update.sh --version 1.2.0  install exactly that release, older or newer;
#                                the channel is left as it is
#
# Any other options are passed straight through to install.sh, so
# `./update.sh --link` upgrades a symlinked development install.
#
# Needs `curl` and `tar`.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="voice-decision-pipeline"
GITHUB_SLUG="lenny1882/claude-impersonator"
TARBALL_NAME="voice-decision-pipeline.tar.gz"
CURL=(curl)

[ -f "$REPO/VERSION" ] || {
  printf '%s does not look like a %s install (no VERSION file).\n' "$REPO" "$PROJECT" >&2
  exit 1
}
CURRENT="$(head -1 "$REPO/VERSION" | tr -d '[:space:]')"

# The channel is kept beside lib/update-check.sh's state, which reads it too.
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/$PROJECT"

CHECK_ONLY=0; ASSUME_YES=0; PASSTHROUGH=(); SET_CHANNEL=""; WANT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check)    CHECK_ONLY=1 ;;
    --yes|-y)   ASSUME_YES=1; PASSTHROUGH+=("$1") ;;
    --pre)      SET_CHANNEL=pre ;;
    --stable)   SET_CHANNEL=stable ;;
    --version)  WANT="${2:-}"; shift ;;
    --version=*) WANT="${1#--version=}" ;;
    -h|--help)  sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)          PASSTHROUGH+=("$1") ;;
  esac
  shift
done

say()  { printf '%s\n' "$*"; }
die()  { printf '%s\n' "$*" >&2; exit 1; }

confirm() {
  [ "$ASSUME_YES" -eq 1 ] && return 0
  local reply
  read -r -p "$1 [Y/n] " reply </dev/tty || return 1
  case "$reply" in [Nn]*) return 1 ;; *) return 0 ;; esac
}

# --- version order -------------------------------------------------------------
# new-package.sh inserts this ahead of the release lookup, in update.sh and in
# lib/update-check.sh. The monorepo release workflow and skill/bin/kit-lib.sh
# carry copies; test/run-tests.sh checks every copy against the same cases.
#
# A version is numbers joined by dots — 1.2.3, or 1.2.3.4 for a build tweak —
# optionally followed by a pre-release suffix: -alpha, -beta or -rc, each with
# an optional number (1.0.0-rc, 1.0.0-rc3). Missing parts count as 0, so
# 1.2.3 = 1.2.3.0 and 1.2.3 < 1.2.3.4 < 1.2.4. A pre-release ranks below its
# own final release: 1.0.0-alpha1 < 1.0.0-beta8 < 1.0.0-rc < 1.0.0-rc2 <
# 1.0.0-rc10 < 1.0.0. sort -V is not used: it puts 1.0.0-rc1 above 1.0.0.

# What a lookup accepts: any version on the pre-release channel, a version
# with no suffix on the stable one. Anything else in a tag is skipped.
VERSION_RE='^[0-9]+(\.[0-9]+)*(-(alpha|beta|rc)[0-9]*)?$'
STABLE_RE='^[0-9]+(\.[0-9]+)*$'

# version_gt <a> <b> — true when <b> is a strictly higher version than <a>.
# An empty <b> is never higher; anything is higher than an empty <a>.
version_gt() {
  local a=$1 b=$2 ac bc ap="" bp="" i x y al bl ar br an bn
  [ -n "$b" ] || return 1
  [ -n "$a" ] || return 0
  ac=${a%%-*}; bc=${b%%-*}
  [ "$a" = "$ac" ] || ap=${a#*-}
  [ "$b" = "$bc" ] || bp=${b#*-}
  local IFS=.
  # shellcheck disable=SC2206
  local -a as=($ac) bs=($bc)
  i=0
  while [ "$i" -lt "${#as[@]}" ] || [ "$i" -lt "${#bs[@]}" ]; do
    x=${as[i]:-0}; y=${bs[i]:-0}
    x=${x//[!0-9]/}; y=${y//[!0-9]/}
    x=$((10#${x:-0})); y=$((10#${y:-0}))
    [ "$y" -gt "$x" ] && return 0
    [ "$y" -lt "$x" ] && return 1
    i=$((i + 1))
  done
  [ "$ap" = "$bp" ] && return 1
  [ -n "$bp" ] || return 0   # b is the final release a was a pre-release of
  [ -n "$ap" ] || return 1
  al=${ap%%[0-9]*}; bl=${bp%%[0-9]*}
  case $al in alpha) ar=1 ;; beta) ar=2 ;; rc) ar=3 ;; *) ar=0 ;; esac
  case $bl in alpha) br=1 ;; beta) br=2 ;; rc) br=3 ;; *) br=0 ;; esac
  [ "$br" -eq "$ar" ] || { [ "$br" -gt "$ar" ]; return; }
  [ "$bl" = "$al" ] || { [[ $bl > $al ]]; return; }
  an=${ap#"$al"}; bn=${bp#"$bl"}
  an=${an//[!0-9]/}; bn=${bn//[!0-9]/}
  [ "$((10#${bn:-0}))" -gt "$((10#${an:-0}))" ]
}
# --- release lookup: versions.txt on the versions branch ---------------------
# new-package.sh inserts this for a package in a monorepo. There,
# /releases/latest returns whichever package released last, so the repo's
# release workflow keeps one line per package in versions.txt on the versions
# branch:
#
#   <name> <stable version> [<pre-release version>]
#
# The stable column is "-" for a package with only pre-releases so far. The
# third column is there only while a pre-release is higher than the stable
# version. The workflow writes a line only after that release's tarball is
# uploaded, so the file never names a version that cannot be downloaded.
#
# The stable channel (CHANNEL unset or "stable") reads column 2 only; the
# pre-release channel (CHANNEL=pre) takes the higher of columns 2 and 3.
#
# release_lookup sets tag, latest and rel_url, or returns 1 with the reason in
# lookup_error. release_for <version> sets tag and rel_url for one named
# version, for update.sh --version. It runs curl as "${CURL[@]}", so a caller
# can wrap it in `timeout`. VERSIONS_URL can be overridden, which is how tests
# run it against a local file.

VERSIONS_URL="${VERSIONS_URL:-https://raw.githubusercontent.com/$GITHUB_SLUG/versions/versions.txt}"

release_for() {
  tag="$PROJECT-v$1"
  rel_url="https://github.com/$GITHUB_SLUG/releases/tag/$tag"
}

release_lookup() {
  local list line stable pre
  tag=""; latest=""; rel_url=""; lookup_error=""

  list=$("${CURL[@]}" -fsSL "$VERSIONS_URL" 2>/dev/null) \
    || { lookup_error="Could not read $VERSIONS_URL — no release published yet, or no network."; return 1; }

  line=$(printf '%s\n' "$list" | awk -v p="$PROJECT" '$1 == p { print $2, $3; exit }')
  stable=$(printf '%s' "${line%% *}" | grep -E "$STABLE_RE") || true
  latest=$stable
  if [ "${CHANNEL:-stable}" = pre ]; then
    pre=$(printf '%s' "${line#* }" | grep -E "$VERSION_RE") || true
    version_gt "$latest" "$pre" && latest=$pre
  fi
  [ -n "$latest" ] || { lookup_error="$VERSIONS_URL lists no release of $PROJECT yet."; return 1; }

  release_for "$latest"
}

WANT="${WANT#v}"
if [ -n "$WANT" ] && ! printf '%s' "$WANT" | grep -Eq "$VERSION_RE"; then
  die "--version $WANT is not a version: give one like 1.2.3, 1.2.3.4 or 1.3.0-rc2."
fi

if [ -n "$SET_CHANNEL" ]; then
  mkdir -p "$STATE"
  if [ "$SET_CHANNEL" = pre ]; then echo pre > "$STATE/channel"; else rm -f "$STATE/channel"; fi
  # What the last daily check found was found on the other channel.
  [ -x "$REPO/lib/update-check.sh" ] && "$REPO/lib/update-check.sh" clear >/dev/null 2>&1 || true
fi
CHANNEL=stable
[ "$(head -1 "$STATE/channel" 2>/dev/null | tr -d '[:space:]')" = pre ] && CHANNEL=pre

say "== $PROJECT — installed v$CURRENT ($CHANNEL channel)"
[ "$SET_CHANNEL" = pre ]    && say "   now following pre-releases; ./update.sh --stable goes back"
[ "$SET_CHANNEL" = stable ] && say "   now following stable releases only"

if [ -n "$WANT" ]; then
  # A named version is installed whether it is older or newer: --version is
  # also how a pre-release is left for the stable release before it.
  [ "$WANT" = "$CURRENT" ] && { say "   v$WANT is already installed"; exit 0; }
  latest="$WANT"
  release_for "$WANT"
  say
  say "   v$latest requested."
else
  say "   asking github.com/$GITHUB_SLUG for the newest release"
  release_lookup || die "$lookup_error"
  if ! version_gt "$CURRENT" "$latest"; then
    say "   already on the newest release (latest: v$latest)"
    exit 0
  fi
  say
  say "   v$latest is available."
fi
[ -n "$rel_url" ] && say "   release notes: $rel_url"
say

if [ "$CHECK_ONLY" -eq 1 ]; then
  say "   --check given; stopping here. Run without it to upgrade."
  exit 0
fi

if [ -n "$WANT" ]; then
  confirm "   Install v$latest in place of v$CURRENT?" || { say "   Left alone."; exit 0; }
else
  confirm "   Update now?" || { say "   Left alone."; exit 0; }
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
asset_url="https://github.com/$GITHUB_SLUG/releases/download/$tag/$TARBALL_NAME"
say "   downloading $TARBALL_NAME (v$latest)"
curl -fsSL -o "$tmp/$TARBALL_NAME" "$asset_url" \
  || die "Could not download $asset_url${WANT:+ — is there a release v$WANT?}"

# pre_update and post_update come from the new release's manifest.sh, which
# can know every version before it; the installed one cannot know what comes
# next. Both get the current and the new version. They are skipped with
# --dry-run and when KIT_SKIP_MACHINE_HOOKS=1, as test harnesses set it.
mkdir -p "$tmp/new"
tar -xzf "$tmp/$TARBALL_NAME" -C "$tmp/new" --strip-components=1 \
  || die "Could not unpack $TARBALL_NAME"
[ -f "$tmp/new/manifest.sh" ] || die "$TARBALL_NAME has no manifest.sh"
export CLAUDE_DIR="${CLAUDE_DIR:-$HOME/.claude}"
manifest_has() { ( FILES=(); DIRS=(); STATE_DIRS=(); REGISTRATIONS=(); . "$1" >/dev/null 2>&1; declare -F "$2" >/dev/null ); }
manifest_run() { local m=$1 h=$2; shift 2; ( FILES=(); DIRS=(); STATE_DIRS=(); REGISTRATIONS=(); . "$m"; "$h" "$@" ); }
run_hooks=1
case " ${PASSTHROUGH[*]-} " in *" --dry-run "*) run_hooks=0 ;; esac

if manifest_has "$tmp/new/manifest.sh" pre_update; then
  if [ "$run_hooks" -eq 0 ]; then say "   pre_update skipped (--dry-run)"
  elif [ "${KIT_SKIP_MACHINE_HOOKS:-0}" = 1 ]; then say "   pre_update skipped (KIT_SKIP_MACHINE_HOOKS=1)"
  elif manifest_run "$tmp/new/manifest.sh" pre_update "$CURRENT" "$latest"; then say "   pre_update ok"
  else die "pre_update in the new release's manifest.sh failed — nothing changed, still at v$CURRENT."; fi
fi

say "   extracting into $REPO"
if ! tar -xzf "$tmp/$TARBALL_NAME" -C "$REPO" --strip-components=1; then
  # pre_update may have stopped services, and install.sh will not run to put
  # them back, so install_failed is called here instead.
  if manifest_has "$tmp/new/manifest.sh" install_failed; then
    if [ "$run_hooks" -eq 0 ]; then say "   install_failed skipped (--dry-run)"
    elif [ "${KIT_SKIP_MACHINE_HOOKS:-0}" = 1 ]; then say "   install_failed skipped (KIT_SKIP_MACHINE_HOOKS=1)"
    elif manifest_run "$tmp/new/manifest.sh" install_failed reinstall "unpacking v$latest failed"; then say "   install_failed ok"
    else say "   install_failed in the new release's manifest.sh failed too"; fi
  fi
  die "Unpacking v$latest into $REPO failed — $REPO may be part old, part new. Re-run ./update.sh."
fi

say "   now at v$latest"
say
say "== Re-running the installer"
"$REPO/install.sh" "${PASSTHROUGH[@]+"${PASSTHROUGH[@]}"}" \
  || die "install.sh failed after updating to v$latest — post_update not run."

if manifest_has "$REPO/manifest.sh" post_update; then
  say
  say "== After updating"
  if [ "$run_hooks" -eq 0 ]; then say "   post_update skipped (--dry-run)"
  elif [ "${KIT_SKIP_MACHINE_HOOKS:-0}" = 1 ]; then say "   post_update skipped (KIT_SKIP_MACHINE_HOOKS=1)"
  elif manifest_run "$REPO/manifest.sh" post_update "$CURRENT" "$latest"; then say "   post_update ok"
  else die "post_update in manifest.sh failed — v$latest is installed, but the step after it is not done."; fi
fi
