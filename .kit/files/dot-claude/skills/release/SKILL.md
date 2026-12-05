---
name: release
description: Cut a new release of one package in claude-impersonator — bump packages/<package>/VERSION on main, move the matching release/<package>-vX.x branch onto it, and tag <package>-vX.Y.Z there so the GitHub Actions release workflow publishes it. Use when the user asks to cut, ship, or publish a new release/version of a package in this repo.
---

# Cutting a release of a package in claude-impersonator

Every package under `packages/` is released on its own, with its own version,
its own tags (`<package>-vX.Y.Z`) and its own release branches
(`release/<package>-vX.x`). This skill releases one package per run.

[`.github/workflows/release.yml`](../../../.github/workflows/release.yml)
turns any pushed `<package>-vX.Y.Z` tag into a GitHub Release, then records the
version in `versions.txt` on the `versions` branch. It does **not** check which
branch the tag came from — a tag push and a branch push are separate events,
so the workflow can't tell. That guarantee is enforced here instead, by
process: **a release tag only ever gets created on its
`release/<package>-vX.x` branch, after that branch has been moved onto
`main`.** This skill is the only place that should create release tags in this
repo — follow it in order, and don't tag straight off `main` or anywhere else.

There is one release branch per package per major version.
`release/handoff-gate-v1.x` carries every `handoff-gate` `1.Y.Z` release.
Minor versions do not get their own branch.

Treat every push in this skill as something to confirm with the user first —
they're visible to anyone watching the repo, and the last step publishes a
public GitHub Release.

## 0. Which package

The package is the skill's argument: `/release handoff-gate`. It must be a
directory under `packages/` with a `VERSION` file. If no package was given, or
the name isn't one, list the directories under `packages/` and ask which —
don't pick one.

Below, `<pkg>` is that name.

## Version forms

`packages/<pkg>/VERSION` holds one of these, and the tag is `<pkg>-v` followed
by it. The bump in step 2 can be to any of them; ask which when what is being
released doesn't make it obvious.

| Form | Example | Use it for |
|---|---|---|
| `X.Y.Z` | `1.4.0` | a normal patch, minor or major release |
| `X.Y.Z.W` | `1.4.0.1` | a build tweak too small to be a patch: packaging, a comment, a workflow fix. It ranks between `1.4.0` and `1.4.1`, and is a stable release |
| `X.Y.Z-alphaN` | `2.0.0-alpha1` | an early pre-release |
| `X.Y.Z-betaN` | `2.0.0-beta3` | a feature-complete pre-release |
| `X.Y.Z-rcN` | `2.0.0-rc2` | a release candidate |

The number after `alpha`, `beta` or `rc` is optional (`3.0.0-rc` is fine),
but once a line has used numbers, keep using them: `rc` < `rc1` < `rc2` <
`rc10`. Pre-releases of one version rank alpha < beta < rc < the final
release, so `2.0.0-rc2` < `2.0.0`. The workflow rejects any other suffix.

A tag with a suffix is published as a GitHub pre-release, and the workflow
puts it in the third column of the package's line in `versions.txt`. Installs
only see it once they have run `./update.sh --pre`; `./update.sh --version X`
installs any one release by name.

**Moving through pre-releases.** The next pre-release bumps only the suffix
(`2.0.0-rc1` → `2.0.0-rc2`, or `2.0.0-beta3` → `2.0.0-rc1`). Promoting a
release candidate means writing the bare version (`2.0.0-rc2` → `2.0.0`) and
releasing it the normal way; its code is whatever is on `main` then, so check
nothing landed after the last candidate that shouldn't ship. A pre-release goes
on the release branch of its own major number, like any other release: the
first `2.0.0-alpha1` creates `release/<pkg>-v2.x`.

## 1. Confirm `main` is ready to release

- `git status --porcelain` must be empty. If not, stop and ask whether to
  commit, stash, or discard those changes first — don't decide for the user.
- `git fetch origin`, then compare local `main` against `origin/main`. Pull
  if local is behind. If local has commits `origin/main` doesn't, that's
  expected — they're what's about to be released — but confirm that's really
  what the user wants shipped, e.g. with `git log origin/main..main`.
- Find the package's last release tag with
  `git -c versionsort.suffix=- tag --list '<pkg>-v*' --sort=-v:refname | head -1`
  (without `versionsort.suffix`, git sorts `1.0.0-rc2` above `1.0.0`), and read
  `git log <that tag>..main -- packages/<pkg>` as a sanity check that this
  package has actually changed. Commits to other packages don't count.

## 2. Bump the version and push to `main`

- Read `packages/<pkg>/VERSION` for the current version. Work out the new
  one — ask the user (patch/minor/major) if it isn't obvious from what's being
  released; there's no changelog to infer it from.
- Write the new version to `packages/<pkg>/VERSION` and commit as
  `Bump <pkg> to X.Y.Z`, matching the wording already in this repo's history.
- Confirm, then `git push origin main`.

## 3. Move the release branch onto the new commit

The release branch is `release/<pkg>-vX.x`, taking `X` from the new version's
major number and leaving the `x` literal.

Do this **without checking the branch out**. Checking it out and running
`git merge main` went wrong once: the merge reported "Already up-to-date",
the branch never moved, and the tag ended up on `main` — the exact thing this
skill exists to prevent. Run the commands one at a time and read the full
output of each; don't chain them or pipe them through anything that hides it.

- **New major line** (branch doesn't exist yet): `git branch release/<pkg>-vX.x main`.
- **Existing line**: confirm the move is a fast-forward, then make it.

  ```bash
  git merge-base --is-ancestor release/<pkg>-vX.x main   # exit 0 means fast-forward
  git fetch . main:release/<pkg>-vX.x                    # moves the branch, worktree untouched
  ```

  A non-zero exit from the first command means `release/<pkg>-vX.x` has
  commits `main` doesn't — it diverged some other way. Stop and ask rather
  than forcing it.
- Check the branch actually moved: `git log -1 --oneline release/<pkg>-vX.x`
  should show the version-bump commit.
- Confirm, then push the branch.

## 4. Tag on the release branch

- `git tag -a <pkg>-vX.Y.Z release/<pkg>-vX.x -m "<pkg> vX.Y.Z"` — annotated,
  and naming the branch explicitly so the tag can't attach to whatever happens
  to be checked out. Match the message convention of the existing tags; a repo
  with none yet has its convention set by the first one.
- A pre-release takes its suffix in the tag too: `<pkg>-v2.0.0-rc2`.
- Verify with `git branch --contains <pkg>-vX.Y.Z`; it must list
  `release/<pkg>-vX.x`.
- Confirm, then `git push origin <pkg>-vX.Y.Z`. This is the step that fires
  the release workflow.

## 5. Wrap up

- Point the user at the Actions run (`https://github.com/<owner>/<repo>/actions`)
  and, once it finishes, the published release
  (`https://github.com/<owner>/<repo>/releases/tag/<pkg>-vX.Y.Z`). Derive
  `<owner>/<repo>` from `git remote get-url origin`.
- Check the run's last step reported `versions.txt now lists <pkg> ...` with
  the new version in it. Until it does, installs and update checks still see
  the previous version.
