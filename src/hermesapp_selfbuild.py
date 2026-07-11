#!/usr/bin/env python3
"""
hermesapp-self-build — automate upstream sync + custom-file preservation
                     + desktop-build workflow trigger + artifact download.

Designed to be loaded by an agent, not run standalone.
The agent reads this file, follows the steps, and uses gh/curl/git as needed.
"""

import json
import subprocess
import sys
import os
import re

# ─────────────────────────────────────────────────────────────
# 0. Detect auth
# ─────────────────────────────────────────────────────────────
def get_github_token():
    """Return GITHUB_TOKEN or raise."""
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    # Try gh auth
    try:
        r = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=10
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except FileNotFoundError:
        pass
    # Try git credential store
    try:
        with open(os.path.expanduser("~/.git-credentials")) as f:
            for line in f:
                if "github.com" in line:
                    m = re.search(r"https://[^:]+:(\S+)@", line)
                    if m:
                        return m.group(1)
    except FileNotFoundError:
        pass
    raise RuntimeError(
        "No GitHub token found. Set GITHUB_TOKEN env var or run `gh auth login`."
    )


TOKEN = get_github_token()


def run(cmd, **kwargs):
    """Run shell command, return stdout."""
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, **kwargs)
    if r.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{r.stderr}")
    return r.stdout


def curl_json(url, method="GET", data=None):
    """Make a GitHub API call and return parsed JSON."""
    import urllib.request

    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "hermesapp-self-build/1.0",
    }
    if data:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, headers=headers, data=data, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# ─────────────────────────────────────────────────────────────
# 1. Parse user input
# ─────────────────────────────────────────────────────────────
def parse_fork_url(url: str):
    """Extract owner/repo from a GitHub URL."""
    m = re.search(r"github\.com[:/](.+?)/(.+?)(?:\.git)?$", url)
    if not m:
        raise ValueError(f"Cannot parse fork URL: {url}")
    return m.group(1), m.group(2)


def parse_upstream_url(fork_url: str):
    """Given a fork URL, infer the upstream URL.

    Heuristic: if the fork repo name matches the upstream, assume
    upstream is NousResearch/hermes-agent (or whatever the user specifies).
    """
    # Allow override via env var
    upstream = os.environ.get("HERMES_UPSTREAM", "NousResearch/hermes-agent")
    return upstream


# ─────────────────────────────────────────────────────────────
# 2. Sync upstream into fork
# ─────────────────────────────────────────────────────────────
def sync_upstream(fork_owner: str, fork_repo: str, upstream: str):
    """Fast-forward fork main to upstream main using gh repo sync.

    CRITICAL: This WILL overwrite fork-only commits. We handle this
    by backing up custom files BEFORE sync and restoring AFTER.
    """
    print(f"[1/5] Syncing fork {fork_owner}/{fork_repo} from upstream {upstream}...")

    # Use gh repo sync (safe, handles redirects)
    result = subprocess.run(
        ["gh", "repo", "sync", f"{fork_owner}/{fork_repo}", "--branch", "main",
         "--source", upstream],
        capture_output=True, text=True, timeout=120
    )
    if result.returncode != 0:
        # gh repo sync may fail if there are divergent commits.
        # Fall back to manual git-based approach.
        print(f"  gh repo sync failed: {result.stderr}")
        print("  Falling back to manual sync...")
        return sync_upstream_manual(fork_owner, fork_repo, upstream)
    print("  ✓ Fork synced to upstream main.")


def sync_upstream_manual(fork_owner: str, fork_repo: str, upstream: str):
    """Manual sync: fetch upstream, merge into fork main, push."""
    # We need a local checkout. Clone if not present.
    local_dir = f"/tmp/hermesapp-selfbuild-{fork_repo}"
    os.makedirs(local_dir, exist_ok=True)
    os.chdir(local_dir)

    # Set up remotes
    try:
        run(["git", "remote", "get-url", "upstream"])
    except Exception:
        run(["git", "remote", "add", "upstream",
             f"https://github.com/{upstream}.git"])

    try:
        run(["git", "remote", "get-url", "origin"])
    except Exception:
        run(["git", "remote", "add", "origin",
             f"https://github.com/{fork_owner}/{fork_repo}.git"])

    # Fetch upstream
    run(["git", "fetch", "upstream", "main"])
    upstream_sha = run(["git", "rev-parse", "upstream/main"]).strip()

    # Check if fork is already at upstream
    fork_sha = run(["git", "rev-parse", "origin/main"]).strip()
    if fork_sha == upstream_sha:
        print("  Fork is already at upstream main.")
        return upstream_sha

    # Merge upstream into local main (preserve fork commits)
    run(["git", "checkout", "origin/main"])
    result = subprocess.run(
        ["git", "merge", "upstream/main", "--no-ff",
         "-m", f"Merge upstream {upstream} main"],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        # Conflict — abort and tell user
        run(["git", "merge", "--abort"])
        raise RuntimeError(
            f"Merge conflict detected. Manual resolution required.\n"
            f"Fork: {fork_sha[:12]}\n"
            f"Upstream: {upstream_sha[:12]}"
        )

    # Push to fork
    run(["git", "push", "origin", "HEAD:main"])
    new_sha = run(["git", "rev-parse", "HEAD"]).strip()
    print(f"  ✓ Fork merged to {new_sha[:12]}")
    return new_sha


# ─────────────────────────────────────────────────────────────
# 3. Apply custom files (desktop-build.yml + package.json)
# ─────────────────────────────────────────────────────────────
def apply_custom_files(fork_owner: str, fork_repo: str,
                       desktop_build_yml_path: str = None,
                       package_json_patch: dict = None):
    """Restore custom files that upstream may have deleted or overwritten.

    Args:
        desktop_build_yml_path: Path to the desktop-build.yml content file.
                                If None, skips this file.
        package_json_patch: Dict of changes to apply to package.json.
                           e.g. {"mac_target_arch": ["x64", "arm64"],
                                 "win_target_arch": ["x64", "arm64"]}
    """
    print(f"\n[2/5] Restoring custom files to {fork_owner}/{fork_repo}...")

    # ── desktop-build.yml ──
    if desktop_build_yml_path:
        with open(desktop_build_yml_path, "r") as f:
            yml_content = f.read()

        # Get current blob sha (if file exists on fork)
        current_sha = None
        try:
            info = curl_json(
                f"https://api.github.com/repos/{fork_owner}/{fork_repo}/contents/"
                f".github/workflows/desktop-build.yml?ref=main"
            )
            current_sha = info["sha"]
        except Exception:
            pass  # File doesn't exist yet

        payload = {
            "message": "ci(desktop): restore desktop-build.yml (per-arch artifacts)",
            "content": __import__("base64").b64encode(
                yml_content.encode()
            ).decode(),
            "sha": current_sha,
            "branch": "main"
        }
        curl_json(
            f"https://api.github.com/repos/{fork_owner}/{fork_repo}/contents/"
            f".github/workflows/desktop-build.yml",
            method="PUT",
            data=payload
        )
        print("  ✓ desktop-build.yml restored.")

    # ── package.json ──
    if package_json_patch:
        info = curl_json(
            f"https://api.github.com/repos/{fork_owner}/{fork_repo}/contents/"
            f"apps/desktop/package.json?ref=main"
        )
        current_sha = info["sha"]
        current_content = __import__("base64").b64decode(info["content"]).decode()

        # Apply patch using simple string replacements
        modified = current_content
        for key, value in package_json_patch.items():
            if key == "mac_target_arch":
                # Replace mac.target to include arch
                modified = modified.replace(
                    '"target": ["dmg", "zip"]',
                    f'"target": [\n        {{ "target": "dmg", "arch": {json.dumps(value)} }},\n        {{ "target": "zip", "arch": {json.dumps(value)} }}\n      ]'
                )
            elif key == "win_target_arch":
                modified = modified.replace(
                    '"target": ["nsis", "msi"]',
                    f'"target": [\n        {{ "target": "nsis", "arch": {json.dumps(value)} }},\n        {{ "target": "msi", "arch": {json.dumps(value)} }}\n      ]'
                )

        payload = {
            "message": "feat(desktop): build both x64 and arm64 macOS DMG/zip + Windows NSIS/MSI",
            "content": __import__("base64").b64encode(modified.encode()).decode(),
            "sha": current_sha,
            "branch": "main"
        }
        curl_json(
            f"https://api.github.com/repos/{fork_owner}/{fork_repo}/contents/"
            f"apps/desktop/package.json",
            method="PUT",
            data=payload
        )
        print("  ✓ package.json patched.")

    return modified if package_json_patch else None


# ─────────────────────────────────────────────────────────────
# 4. Trigger workflow
# ─────────────────────────────────────────────────────────────
def trigger_workflow(fork_owner: str, fork_repo: str,
                     workflow_file: str = "desktop-build.yml",
                     ref: str = "main",
                     baseline_dmg_mb: str = ""):
    """Trigger a workflow_dispatch workflow."""
    print(f"\n[3/5] Triggering workflow '{workflow_file}'...")

    inputs = {"ref": ref}
    if baseline_dmg_mb:
        inputs["baseline_dmg_mb"] = baseline_dmg_mb

    result = curl_json(
        f"https://api.github.com/repos/{fork_owner}/{fork_repo}/actions/"
        f"workflows/{workflow_file}/dispatches",
        method="POST",
        data={"ref": ref, "inputs": inputs}
    )
    run_id = result.get("id")
    print(f"  ✓ Workflow triggered. Run ID: {run_id}")
    print(f"    URL: https://github.com/{fork_owner}/{fork_repo}/actions/runs/{run_id}")
    return run_id


def wait_for_workflow(fork_owner: str, fork_repo: str, run_id: int,
                      timeout_minutes: int = 30):
    """Poll workflow status until complete or timeout."""
    import time
    deadline = time.time() + timeout_minutes * 60
    print(f"\n[4/5] Waiting for workflow run {run_id} to complete...")

    while time.time() < deadline:
        result = curl_json(
            f"https://api.github.com/repos/{fork_owner}/{fork_repo}/actions/"
            f"runs/{run_id}"
        )
        conclusion = result.get("conclusion")
        status = result.get("status")

        if status == "completed":
            if conclusion == "success":
                print(f"  ✓ Workflow succeeded!")
                return result
            elif conclusion == "failure":
                print(f"  ✗ Workflow failed. Conclusion: {conclusion}")
                return result
            else:
                print(f"  ⚠ Workflow ended with: {conclusion}")
                return result

        print(f"  Status: {status} ({result.get('run_started_at', '')})")
        time.sleep(30)  # Poll every 30 seconds

    print(f"  ⏱ Timeout after {timeout_minutes} minutes.")
    return None


# ─────────────────────────────────────────────────────────────
# 5. Download artifacts (with fallback)
# ─────────────────────────────────────────────────────────────
def list_artifacts(fork_owner: str, fork_repo: str, run_id: int):
    """List all artifacts from a workflow run."""
    result = curl_json(
        f"https://api.github.com/repos/{fork_owner}/{fork_repo}/actions/"
        f"runs/{run_id}/artifacts"
    )
    return result.get("artifacts", [])


def get_artifact_download_url(fork_owner: str, fork_repo: str, artifact_id: int):
    """Get the signed S3 download URL for an artifact."""
    result = curl_json(
        f"https://api.github.com/repos/{fork_owner}/{fork_repo}/actions/"
        f"artifacts/{artifact_id}/zip",
        method="GET"
    )
    return result.get("archive_download_url", "")


def download_artifact(fork_owner: str, fork_repo: str, artifact_id: int,
                      output_path: str = None):
    """Download an artifact using the signed URL from gh API.

    Falls back to providing the URL if download fails (network issues).
    """
    if output_path is None:
        output_path = f"/tmp/{artifact_id}.zip"

    # Get signed URL
    download_url = get_artifact_download_url(fork_owner, fork_repo, artifact_id)

    if not download_url:
        raise RuntimeError(f"No download URL for artifact {artifact_id}")

    print(f"\n  Downloading artifact {artifact_id} to {output_path}...")

    # Use curl with token
    import urllib.request
    req = urllib.request.Request(download_url)
    req.add_header("Authorization", f"Bearer {TOKEN}")

    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 8192
            with open(output_path, "wb") as f:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total:
                        pct = downloaded / total * 100
                        print(f"  Progress: {downloaded/1024/1024:.1f} MB / "
                              f"{total/1024/1024:.1f} MB ({pct:.0f}%)")
            print(f"  ✓ Downloaded to {output_path}")
            return output_path
    except Exception as e:
        print(f"  ✗ Download failed: {e}")
        print(f"  → Use this URL to download manually:")
        print(f"    https://github.com/{fork_owner}/{fork_repo}/actions/runs/"
              f"{get_run_id_from_artifact(artifact_id)}/artifacts/{artifact_id}")
        return None


def get_run_id_from_artifact(artifact_id: int):
    """Extract run_id from artifact_id (not reliable, but best effort)."""
    # This is a heuristic; in practice the user should provide run_id.
    # We return None and let the caller handle it.
    return None


def provide_download_links(fork_owner: str, fork_repo: str, run_id: int,
                           artifact_filter: str = None):
    """Provide download links as fallback when actual download fails."""
    artifacts = list_artifacts(fork_owner, fork_repo, run_id)

    if not artifacts:
        print("  No artifacts found.")
        return []

    print(f"\n[5/5] Artifacts available for download:")
    print(f"  Run: https://github.com/{fork_owner}/{fork_repo}/actions/runs/{run_id}")
    print()

    results = []
    for a in artifacts:
        name = a["name"]
        size_mb = a["size_in_bytes"] / 1024 / 1024
        aid = a["id"]

        if artifact_filter and artifact_filter not in name:
            continue

        # Construct browser download URL
        web_url = (f"https://github.com/{fork_owner}/{fork_repo}/actions/"
                   f"runs/{run_id}/artifacts/{aid}")

        # Construct signed URL for direct download
        signed_url = get_artifact_download_url(fork_owner, fork_repo, aid)

        results.append({
            "name": name,
            "size_mb": round(size_mb, 1),
            "web_url": web_url,
            "signed_url": signed_url,
            "artifact_id": aid
        })

        print(f"  📦 {name:60s}  {size_mb:>6.1f} MB")
        print(f"     Web:  {web_url}")
        print(f"     Direct: {signed_url[:80]}...")
        print()

    return results


# ─────────────────────────────────────────────────────────────
# 6. Version-aware artifact naming
# ─────────────────────────────────────────────────────────────
def get_desktop_version(fork_owner: str, fork_repo: str, ref: str = "main"):
    """Extract the desktop version from package.json on the given ref."""
    info = curl_json(
        f"https://api.github.com/repos/{fork_owner}/{fork_repo}/contents/"
        f"apps/desktop/package.json?ref={ref}"
    )
    content = __import__("base64").b64decode(info["content"]).decode()
    pkg = json.loads(content)
    return pkg.get("version", "unknown")


def get_latest_release_tag(fork_owner: str, fork_repo: str):
    """Get the latest release tag."""
    result = curl_json(
        f"https://api.github.com/repos/{fork_owner}/{fork_repo}/releases/latest"
    )
    return result.get("tag_name", "unknown")


# ─────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────
def main():
    """Run the full self-build pipeline.

    Usage (called by agent):
        hermesapp_selfbuild.run(
            fork_url="https://github.com/Owner/hermes-agent",
            desktop_build_yml_path="/path/to/desktop-build.yml",
            baseline_dmg_mb="200",
            download_dir="/path/to/downloads"
        )
    """
    import argparse

    parser = argparse.ArgumentParser(description="Hermes App Self-Build Pipeline")
    parser.add_argument("--fork-url", required=True, help="Fork GitHub URL")
    parser.add_argument("--upstream", default="NousResearch/hermes-agent",
                        help="Upstream owner/repo")
    parser.add_argument("--desktop-build-yml", default=None,
                        help="Path to desktop-build.yml content file")
    parser.add_argument("--baseline-dmg-mb", default="",
                        help="Baseline DMG size for comparison")
    parser.add_argument("--download-dir", default="/tmp/hermes-build-artifacts",
                        help="Directory to download artifacts to")
    parser.add_argument("--ref", default="main", help="Branch/tag to build")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen without doing it")

    args = parser.parse_args()

    fork_owner, fork_repo = parse_fork_url(args.fork_url)
    upstream = args.upstream

    if args.dry_run:
        print(f"[DRY RUN] Would:")
        print(f"  1. Sync {fork_owner}/{fork_repo} from {upstream}")
        print(f"  2. Restore desktop-build.yml from {args.desktop_build_yml}")
        print(f"  3. Patch package.json with dual-arch targets")
        print(f"  4. Trigger desktop-build.yml workflow")
        print(f"  5. Download artifacts to {args.download_dir}")
        return

    # Step 1: Sync
    sync_upstream(fork_owner, fork_repo, upstream)

    # Step 2: Apply custom files
    apply_custom_files(
        fork_owner, fork_repo,
        desktop_build_yml_path=args.desktop_build_yml,
        package_json_patch={
            "mac_target_arch": ["x64", "arm64"],
            "win_target_arch": ["x64", "arm64"]
        }
    )

    # Step 3: Trigger workflow
    run_id = trigger_workflow(
        fork_owner, fork_repo,
        ref=args.ref,
        baseline_dmg_mb=args.baseline_dmg_mb
    )

    # Step 4: Wait
    wait_result = wait_for_workflow(fork_owner, fork_repo, run_id)

    if not wait_result:
        print("  Workflow did not complete in time.")
        return

    # Step 5: Download
    os.makedirs(args.download_dir, exist_ok=True)

    if wait_result.get("conclusion") == "success":
        # Get desktop version
        version = get_desktop_version(fork_owner, fork_repo, args.ref)
        print(f"\n  Desktop version: {version}")

        # List and download artifacts with version-aware naming
        links = provide_download_links(fork_owner, fork_repo, run_id)
        
        # Optionally rename artifacts to use version instead of hash
        if args.download_dir:
            for link in links:
                if link.get("signed_url"):
                    # Download with version-based filename
                    artifact_name = link["name"]
                    # Replace hash with version in filename
                    versioned_name = re.sub(r'-[a-f0-9]{12,}$', f'-{version}', artifact_name)
                    output_file = os.path.join(args.download_dir, versioned_name)
                    print(f"  Downloading {artifact_name} -> {output_file}")
                    download_artifact(fork_owner, fork_repo, link["artifact_id"], output_file)
    else:
        print(f"\n  Build failed. Check logs:")
        print(f"  https://github.com/{fork_owner}/{fork_repo}/actions/runs/{run_id}")


if __name__ == "__main__":
    main()
