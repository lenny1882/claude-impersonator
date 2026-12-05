# Installer tests for voice-decision-pipeline, sourced by run-tests.sh.
#
# This file belongs to claude-package-kit: upgrade-package.sh replaces it when
# the kit's installer changes, so a hand edit here is merged at best. Put this
# package's own tests in run-tests.sh. Expects REPO, TMP, CLAUDE_DIR and the ok
# and no functions to be set already.

# pre_install and post_install change the real machine, not the throwaway HOME.
# Exported here as well as in run-tests.sh, for a run-tests.sh written before
# those hooks existed.
export KIT_SKIP_MACHINE_HOOKS=1

echo "sanity"
for f in "$REPO"/*.sh "$REPO"/hooks/*.sh "$REPO"/lib/*.sh; do
  [ -f "$f" ] || continue
  bash -n "$f" && ok "$(basename "$f") parses" || no "$(basename "$f") parses" "syntax error"
done
[ -s "$REPO/VERSION" ] && ok "VERSION is set" || no "VERSION is set" "empty or missing"

# A mod is checked by Claude Code itself before anything is installed.
MOD_DIR=""
for d in "$REPO/plugin" "$REPO"; do
  [ -f "$d/.claude-plugin/plugin.json" ] && { MOD_DIR="$d"; break; }
done
if [ -n "$MOD_DIR" ]; then
  echo "mod"
  if ! command -v claude >/dev/null 2>&1; then
    no "claude is on PATH" "a mod's tests and installer need the claude CLI"
  else
    # Claude Code's config for these runs is the throwaway CLAUDE_DIR.
    export CLAUDE_CONFIG_DIR="$CLAUDE_DIR"
    claude plugin validate "$MOD_DIR" >"$TMP/out" 2>&1
    grep -q '✔ Validation passed' "$TMP/out" \
      && ok "claude plugin validate passes" || no "claude plugin validate passes" "$(grep -v '^$' "$TMP/out" | tail -8)"
    if find "$MOD_DIR" -path "$MOD_DIR/.claude-plugin/types" -prune -o \( -name '*.test.ts' -o -name '*.test.tsx' \) -print | grep -q .; then
      claude plugin test "$MOD_DIR" >"$TMP/out" 2>&1 \
        && ok "claude plugin test passes" || no "claude plugin test passes" "$(grep -v '^$' "$TMP/out" | tail -12)"
    else
      ok "no *.test.ts(x) for claude plugin test"
    fi
  fi
fi

echo "installer"
# A pre-existing hook from some other package, to prove we leave it alone.
printf '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"someone-elses-thing"}]}]}}\n' \
  > "$CLAUDE_DIR/settings.json"

"$REPO/install.sh" --link --yes >"$TMP/out" 2>&1 \
  && ok "installs" || no "installs" "$(tail -5 "$TMP/out")"
grep -q "someone-elses-thing" "$CLAUDE_DIR/settings.json" \
  && ok "leaves other packages' entries alone" || no "leaves other packages' entries alone" "removed them"

before=$(jq -S . "$CLAUDE_DIR/settings.json")
"$REPO/install.sh" --link --yes >/dev/null 2>&1
[ "$before" = "$(jq -S . "$CLAUDE_DIR/settings.json")" ] \
  && ok "installing twice changes nothing" || no "installing twice changes nothing" "settings drifted"

"$REPO/install.sh" --dry-run >"$TMP/out" 2>&1
grep -q "dry run" "$TMP/out" && ok "--dry-run writes nothing" || no "--dry-run writes nothing" "$(tail -3 "$TMP/out")"

if [ -n "$MOD_DIR" ]; then
  mod_id=$( . "$REPO/manifest.sh" 2>/dev/null; printf '%s@%s' "$MOD" "$MARKETPLACE")
  claude plugin list --json 2>/dev/null | jq -r --arg id "$mod_id" '.[] | select(.id == $id) | .readFromFolder' >"$TMP/out"
  [ "$(cat "$TMP/out")" = "$MOD_DIR" ] \
    && ok "Claude Code reads $mod_id from this directory" || no "Claude Code reads $mod_id from this directory" "read from: '$(cat "$TMP/out")'"
fi

"$REPO/uninstall.sh" --yes --keep-folder >/dev/null 2>&1
grep -q "someone-elses-thing" "$CLAUDE_DIR/settings.json" \
  && ok "uninstall leaves other packages alone" || no "uninstall leaves other packages alone" "removed them"
jq -e --arg o "voice-decision-pipeline" '[.. | .command? // empty] | any(contains($o))' \
  "$CLAUDE_DIR/settings.json" >/dev/null 2>&1 \
  && no "uninstall removes our entries" "still registered" || ok "uninstall removes our entries"
if [ -n "$MOD_DIR" ]; then
  claude plugin list --json 2>/dev/null | jq -e --arg id "$mod_id" 'any(.[]; .id == $id)' >/dev/null \
    && no "uninstall removes the plugin" "$mod_id still installed" || ok "uninstall removes the plugin"
  claude plugin marketplace list --json 2>/dev/null | jq -e --arg m "${mod_id#*@}" 'any(.[]; .name == $m)' >/dev/null \
    && no "uninstall removes the marketplace" "${mod_id#*@} still added" || ok "uninstall removes the marketplace"
  [ -f "$MOD_DIR/.claude-plugin/plugin.json" ] \
    && ok "--keep-folder keeps the directory" || no "--keep-folder keeps the directory" "plugin.json gone"
fi

echo "release tarball"
# Whether the release tarball is enough to install from — the one thing a git
# checkout can never tell you, because everything is present either way. CI
# builds it with git archive at the tag; this builds the same file list out of
# the checkout and installs it. A package in a monorepo keeps the list in its
# own PAYLOAD file, because the root's one workflow serves every package.
payload=""
if [ -f "$REPO/PAYLOAD" ]; then
  payload=$(cat "$REPO/PAYLOAD")
elif [ -f "$REPO/.github/workflows/release.yml" ]; then
  payload=$(sed -n 's/^ *"\$TAG" -- //p' "$REPO/.github/workflows/release.yml")
fi
if [ -f "$REPO/PAYLOAD" ] || [ -f "$REPO/.github/workflows/release.yml" ]; then
  [ -n "$payload" ] && ok "found the payload list" || no "found the payload list" "PAYLOAD empty, or no git archive line in the workflow"
  mkdir -p "$TMP/tarball/voice-decision-pipeline"
  ( cd "$REPO" && tar -cf - $payload ) | ( cd "$TMP/tarball/voice-decision-pipeline" && tar -xf - )
  CLAUDE_DIR="$TMP/tarball-claude" "$TMP/tarball/voice-decision-pipeline/install.sh" --yes >"$TMP/out" 2>&1 \
    && ok "a tarball install works" || no "a tarball install works" "$(tail -4 "$TMP/out")"
  if [ -n "$MOD_DIR" ]; then
    # Uninstalling an install unpacked from a tarball removes the directory.
    CLAUDE_DIR="$TMP/tarball-claude" "$TMP/tarball/voice-decision-pipeline/uninstall.sh" --yes >"$TMP/out" 2>&1
    [ ! -e "$TMP/tarball/voice-decision-pipeline" ] \
      && ok "uninstalling a tarball install removes its directory" \
      || no "uninstalling a tarball install removes its directory" "$(tail -4 "$TMP/out")"
  fi
else
  ok "no release workflow to check (--no-release)"
fi
