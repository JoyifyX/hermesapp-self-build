---
name: hermesapp-self-build
description: "Automated pipeline: user provides fork URL, agent syncs upstream, restores custom workflow files (desktop-build.yml, package.json dual-arch), triggers desktop-build workflow, downloads artifacts. Fails gracefully to URL list on network issues."
version: 1.0.0
author: agent-created
license: MIT
metadata:
  hermes:
    tags: [github, desktop-build, self-build, fork, sync, workflow, artifact]
    related_skills: [github-auth, github-repo-management, computer-use]
---

# Hermes App Self-Build

Automated desktop build pipeline for a user's fork of hermes-agent.

## When to Use

- User wants to sync their fork to latest upstream and rebuild desktop app
- User wants CI-built DMG/installer without local source code
- User provides a fork URL and wants the full pipeline

## Prerequisites

1. `gh` CLI authenticated with GitHub
2. Fork repo exists (user provides URL)
3. `desktop-build.yml` content available (we keep a template)
4. `package.json` patch ready (dual-arch config)

## Pipeline Steps

### Step 1: Parse fork URL

```python
from hermesapp_selfbuild import parse_fork_url
owner, repo = parse_fork_url("https://github.com/JoyifyX/hermes-agent")
# Returns: ("JoyifyX", "hermes-agent")
```

### Step 2: Sync upstream

```python
from hermesapp_selfbuild import sync_upstream
sync_upstream(owner, repo, upstream="NousResearch/hermes-agent")
```

⚠️ **WARNING**: `gh repo sync` will drop fork-only commits. Always restore custom files AFTER sync.

If `gh repo sync` fails (divergent commits), falls back to `sync_upstream_manual()` which merges upstream into fork preserving custom commits.

### Step 3: Restore custom files

#### 3a. Restore desktop-build.yml

```python
from hermesapp_selfbuild import apply_custom_files
apply_custom_files(
    owner, repo,
    desktop_build_yml_path="/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/templates/desktop-build.yml"
)
```

The template is at: `/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/templates/desktop-build.yml`

#### 3b. Patch package.json for dual-arch

```python
apply_custom_files(
    owner, repo,
    package_json_patch={
        "mac_target_arch": ["x64", "arm64"],
        "win_target_arch": ["x64", "arm64"]
    }
)
```

### Step 4: Trigger workflow

```python
from hermesapp_selfbuild import trigger_workflow, wait_for_workflow
run_id = trigger_workflow(owner, repo, ref="main", baseline_dmg_mb="200")
# Returns run_id like 29153193425

# Wait for completion (up to 30 min)
result = wait_for_workflow(owner, repo, run_id, timeout_minutes=30)
```

### Step 5: Download artifacts

#### Option A: Try direct download

```python
from hermesapp_selfbuild import download_artifact
path = download_artifact(owner, repo, artifact_id, output_path="/path/to/output.zip")
```

#### Option B: Provide URLs (fallback on network issues)

```python
from hermesapp_selfbuild import provide_download_links
links = provide_download_links(owner, repo, run_id)
# Returns list of dicts with name, size_mb, web_url, signed_url
```

### Step 6: Report results

Print summary:

```
Build complete! Artifacts:
  macOS ARM64 DMG:     130.1 MB  [download link]
  macOS x64 DMG:       130.1 MB  [download link]
  Windows x64 NSIS:    112.0 MB  [download link]
  Windows arm64 NSIS:  107.0 MB  [download link]
  ...
```

## Artifact Naming Convention

All artifacts include version and arch, NO hash:
- `Hermes-0.18.2-mac-arm64.dmg`
- `Hermes-0.18.2-mac-x64.dmg`
- `Hermes-0.18.2-win-x64.exe`
- `Hermes-0.18.2-win-arm64.exe`

The workflow template already uses `${{ github.sha }}` in artifact names. To replace with version:
1. Extract version from `apps/desktop/package.json` before build
2. Pass as `version` input to workflow
3. Use `${{ inputs.version }}` in artifact names

## Known Issues & Workarounds

### Network timeouts downloading artifacts

GitHub artifact downloads via `gh run download` or `curl` to S3 URLs often timeout in this environment. **Fallback**: always provide browser download URLs to the user.

### Windows arm64 runner slow/expensive

`windows-11-arm` runner costs ~10x more than `windows-latest`. It's fine for occasional builds but may queue longer.

### Linux build always fails

Pre-existing electron-builder issue on `ubuntu-latest`. Not blocking — macOS + Windows artifacts build successfully.

## File Locations

| File | Path |
|------|------|
| Core logic | `/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/src/hermesapp_selfbuild.py` |
| Entry point | `/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/run.py` |
| Workflow template | `/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/templates/desktop-build.yml` |
| Package.json patch | In `apply_custom_files()` function |
| README | `/Users/nijun/Projects/Hermes Agent/hermesapp-self-build/README.md` |

## Quick Reference Commands

```bash
# Full pipeline (dry run)
cd /Users/nijun/Projects/Hermes\ Agent/hermesapp-self-build
python3 run.py --fork-url https://github.com/JoyifyX/hermes-agent --dry-run

# Full pipeline (actual)
python3 run.py \
  --fork-url https://github.com/JoyifyX/hermes-agent \
  --desktop-build-yml /Users/nijun/Projects/Hermes\ Agent/hermesapp-self-build/templates/desktop-build.yml \
  --baseline-dmg-mb 200 \
  --download-dir ~/Desktop/hermes-builds

# Just trigger workflow (after sync is done)
python3 -c "
import sys; sys.path.insert(0, 'src')
from hermesapp_selfbuild import trigger_workflow, wait_for_workflow
run_id = trigger_workflow('JoyifyX', 'hermes-agent', ref='main', baseline_dmg_mb='200')
print(f'Run ID: {run_id}')
"
```

## Maintenance Notes

- Keep `templates/desktop-build.yml` in sync with the latest working version
- The package.json patch targets are hardcoded: `mac_target_arch` and `win_target_arch`
- If upstream changes `package.json` structure, update the patch logic in `apply_custom_files()`
- Test the full pipeline monthly to catch upstream changes
