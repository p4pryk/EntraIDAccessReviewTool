# Reproduce the README visuals

The six README images are screenshots of local presentation pages populated with **captured output from the actual offline CLI**. They use fictional fixtures; no live tenant data is included. The cover adds editorial typography around a real role inventory. The inventory presents three actual read commands. The coverage image presents the coverage table and one instance's decisions. The report image is the HTML file the `report` command itself writes for the demo tenant. Terminal colors are the CLI's own: the builder runs it with `FORCE_COLOR=1` and maps its color codes to CSS. The change preview splits one actual command's summary and full JSON payload into two columns without changing their content.

Sources are kept beside the PNGs in `docs/assets/`. No external fonts, stock photographs, telemetry, AI-generated product screens or hosted assets are used.

From the repository root, after installing runtime dependencies:

The builder also rewrites the three fictional baselines in `examples/history/` that feed the trend.

```bash
python scripts/build_readme_assets.py
python examples/demo.py > examples/demo-transcript.txt
```

Open each generated HTML file in a browser at a 1600-pixel-wide viewport and capture the full page:

| Source | Page size | Output |
| --- | --- | --- |
| `docs/assets/readme-hero.html` | 1600 × 1050 | `docs/assets/readme-hero.png` |
| `docs/assets/inventory.html` | 1600 × 1410 | `docs/assets/inventory.png` |
| `docs/assets/coverage.html` | 1600 × 1315 | `docs/assets/coverage.png` |
| `docs/assets/audit.html` | 1600 wide, full page | `docs/assets/audit.png` |
| `docs/assets/change-preview.html` | 1600 × 1253 | `docs/assets/change-preview.png` |
| `docs/assets/report.html` | 1280 wide, light scheme, 2× scale | `docs/assets/report.png` |

For example, with the separately installed `agent-browser` utility:

```bash
agent-browser --session entra-docs --allow-file-access open file:///ABSOLUTE_REPO_PATH/docs/assets/readme-hero.html
agent-browser --session entra-docs set viewport 1600 760
agent-browser --session entra-docs screenshot /ABSOLUTE_REPO_PATH/docs/assets/readme-hero.png
agent-browser --session entra-docs close
```

Repeat for the inventory, coverage, audit, change-preview and report files at their respective sizes. Inspect the images for clipped text and incorrect line wrapping before committing. The visual tool is not a runtime dependency of the access review CLI.
