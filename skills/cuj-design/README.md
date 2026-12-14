# CUJ-Driven Feature Design

This repository is a single stop-shop for feature design based on Critical User Journeys (CUJs).

## Install as a Skill

Install globally from GitHub:

```bash
npx skills add https://github.com/exokomodo/skill-cuj-design cuj-design -g
```

Important:

1. The CLI clones from GitHub, not your local working tree.
2. If you see "No skills found", make sure `SKILL.md` changes are committed and pushed to `origin`.

For local validation before pushing:

```bash
npx skills add . cuj-design -g
```

## What This Repo Stores

1. Product CUJ definitions in markdown.
2. Mermaid `journey` diagrams for each CUJ.
3. OpenSpec specs derived from CUJs.
4. Git submodules per spec that point to the target implementation repository and branch.
5. CUJ-level stacked PR manifests that track code review, merge, and deployment order.

## Directory Layout

```text
cuj/
  <cuj-slug>/
    cuj.md
    pr-stack.md
    specs/
      <spec-slug>/
        spec.md
        tracking.md
        target/   # git submodule to implementation repo
templates/
  cuj-template.md
  pr-stack-template.md
  spec-template.md
  tracking-template.md
```

## Quick Start

1. Create a CUJ folder under `cuj/<cuj-slug>/` and add `cuj.md` using `templates/cuj-template.md`.
2. Obtain CUJ approval by setting `approval_status: approved` in `cuj.md`.
3. Create `pr-stack.md` from `templates/pr-stack-template.md` to track stacked PR order.
4. Create a spec folder under `cuj/<cuj-slug>/specs/<spec-slug>/`.
5. Copy in `templates/spec-template.md` as `spec.md`.
6. Copy in `templates/tracking-template.md` as `tracking.md`.
7. Add the implementation repository as a submodule:

```bash
git submodule add -b <branch> <repo-url> cuj/<cuj-slug>/specs/<spec-slug>/target
```

8. Update `pr-stack.md` with PR links and dependencies as stacked PRs are opened.
9. Commit all changes including `.gitmodules`.

### Bootstrap Command

Use the helper script to do steps 2-5 in one go:

```bash
chmod +x scripts/new-spec.sh

scripts/new-spec.sh \
  --cuj <cuj-slug> \
  --spec <spec-slug> \
  --spec-id <SPEC-NNN> \
  --title "<Feature Spec Title>" \
  --owner "<team-or-person>" \
  --repo <git-url> \
  --branch <branch-name>
```

This creates the CUJ folder (if missing), the nested spec folder, copies templates, fills core metadata, and adds the target repository as a submodule at `cuj/<cuj-slug>/specs/<spec-slug>/target`.
It also creates `cuj/<cuj-slug>/pr-stack.md` if missing and appends the new spec as a stack entry.
The command fails if `cuj/<cuj-slug>/cuj.md` is missing or not approved.

## Notes

- Specs in this repo are design and coordination artifacts.
- Feature implementation code lives in the target repository submodule.
- The submodule commit hash in this repo provides auditable progress tracking.
- `pr-stack.md` under each CUJ is the source of truth for review, merge, and deployment sequence.

## Hard Gates

1. Specs cannot be created until the CUJ is approved (`approval_status: approved`).
2. Specs cannot be implemented until the CUJ is approved.
