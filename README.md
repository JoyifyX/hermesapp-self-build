# hermesapp-self-build

Automated pipeline: sync upstream → restore custom files → trigger build → download artifacts.

## Requirements

- `gh` CLI authenticated with GitHub
- `python3` (standard library only)
- Network access to GitHub

## Usage

```bash
# Full pipeline
python3 run.py \
  --fork-url https://github.com/JoyifyX/hermes-agent \
  --desktop-build-yml /path/to/desktop-build.yml \
  --baseline-dmg-mb 200 \
  --download-dir ~/Desktop/hermes-builds

# Dry run
python3 run.py \
  --fork-url https://github.com/JoyifyX/hermes-agent \
  --desktop-build-yml /path/to/desktop-build.yml \
  --dry-run
```

## Steps

1. **Sync upstream** — fast-forward fork main to upstream main
2. **Apply custom files** — restore `desktop-build.yml` and patch `package.json`
3. **Trigger workflow** — run `desktop-build.yml` via workflow_dispatch
4. **Wait** — poll workflow status every 30s
5. **Download** — fetch artifacts with fallback to URL list

## File Structure

```
hermesapp-self-build/
├── run.py                    # Entry point
├── src/
│   └── hermesapp_selfbuild.py  # Core pipeline logic
└── templates/
    └── desktop-build.yml     # Default workflow template (optional)
```
