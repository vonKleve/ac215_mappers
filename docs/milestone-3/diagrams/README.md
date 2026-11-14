# Diagrams

Each PNG is exported from the source next to it. Edit the source, export again, and commit both.

| Diagram | Source | Export, from this folder |
|---|---|---|
| `cloud-architecture.png` | `cloud-architecture.svg`, drawn by hand | `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --hide-scrollbars --force-device-scale-factor=2 --window-size=1120,816 --screenshot="$PWD/cloud-architecture.png" "file://$PWD/cloud-architecture.svg"` |
| `cloud-request-flow.png` | `cloud-request-flow.mmd`, Mermaid | `npx -y @mermaid-js/mermaid-cli@11.4.2 -i cloud-request-flow.mmd -o cloud-request-flow.png -b white -s 2` |

The window size must match the SVG's `width` and `height`.
