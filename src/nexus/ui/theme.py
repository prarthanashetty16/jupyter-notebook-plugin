"""Theme-aware CSS using native JupyterLab/Notebook CSS variables.

Adapts automatically to active light and dark Jupyter themes via ``--jp-*`` variables
with ``prefers-color-scheme`` fallbacks for Classic/VS Code notebooks.
"""

from __future__ import annotations

NEXUS_CSS = """
<style>
.nexus-card {
  --nx-bg: var(--jp-layout-color1, #ffffff);
  --nx-bg-subtle: var(--jp-layout-color2, #f5f5f5);
  --nx-fg: var(--jp-ui-font-color1, #212121);
  --nx-fg-muted: var(--jp-ui-font-color2, #616161);
  --nx-border: var(--jp-border-color1, #e0e0e0);
  --nx-font: var(--jp-content-font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
  --nx-mono: var(--jp-code-font-family, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
  --nx-ok: var(--jp-success-color1, #2e7d32);
  --nx-warn: var(--jp-warn-color1, #ef6c00);
  --nx-high: var(--jp-error-color1, #c62828);
  --nx-unknown: var(--jp-info-color1, #546e7a);
  font-family: var(--nx-font);
  font-size: 12.5px;
  line-height: 1.45;
  color: var(--nx-fg);
  background: var(--nx-bg);
  border: 1px solid var(--nx-border);
  border-left: 4px solid var(--nx-accent, var(--nx-unknown));
  border-radius: 4px;
  padding: 8px 12px;
  margin: 4px 0;
  max-width: 860px;
}
@media (prefers-color-scheme: dark) {
  .nexus-card {
    --nx-bg: var(--jp-layout-color1, #1e1e1e);
    --nx-bg-subtle: var(--jp-layout-color2, #252526);
    --nx-fg: var(--jp-ui-font-color1, #e0e0e0);
    --nx-fg-muted: var(--jp-ui-font-color2, #9e9e9e);
    --nx-border: var(--jp-border-color1, #3c3c3c);
    --nx-ok: var(--jp-success-color1, #66bb6a);
    --nx-warn: var(--jp-warn-color1, #ffa726);
    --nx-high: var(--jp-error-color1, #ef5350);
    --nx-unknown: var(--jp-info-color1, #90a4ae);
  }
}
.nexus-card[data-risk="OK"] { --nx-accent: var(--nx-ok); }
.nexus-card[data-risk="WARN"] { --nx-accent: var(--nx-warn); }
.nexus-card[data-risk="HIGH_RISK"] { --nx-accent: var(--nx-high); }
.nexus-card[data-risk="UNKNOWN"] { --nx-accent: var(--nx-unknown); }
.nexus-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.nexus-badge {
  display: inline-block;
  font-weight: 600;
  font-size: 11px;
  letter-spacing: 0.03em;
  padding: 2px 7px;
  border-radius: 3px;
  color: #ffffff;
  background: var(--nx-accent, var(--nx-unknown));
}
.nexus-pill {
  display: inline-block;
  font-weight: 600;
  font-size: 10.5px;
  letter-spacing: 0.03em;
  padding: 1px 6px;
  border-radius: 3px;
  border: 1px solid var(--nx-border);
  color: var(--nx-fg-muted);
  background: var(--nx-bg-subtle);
}
.nexus-pill-warn {
  border-color: var(--nx-warn);
  color: var(--nx-warn);
}
.nexus-reason { font-weight: 500; }
.nexus-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
  gap: 6px 12px;
  margin-top: 6px;
}
.nexus-metric {
  background: var(--nx-bg-subtle);
  border: 1px solid var(--nx-border);
  border-radius: 3px;
  padding: 5px 8px;
}
.nexus-label {
  font-size: 10.5px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--nx-fg-muted);
}
.nexus-value {
  font-family: var(--nx-mono);
  font-size: 12px;
  margin-top: 1px;
}
.nexus-bar-wrap {
  margin-top: 8px;
}
.nexus-bar-track {
  height: 7px;
  background: var(--nx-bg-subtle);
  border: 1px solid var(--nx-border);
  border-radius: 4px;
  overflow: hidden;
}
.nexus-bar-fill {
  height: 100%;
  background: var(--nx-accent, var(--nx-unknown));
}
.nexus-meta {
  margin-top: 6px;
  font-size: 11.5px;
  color: var(--nx-fg-muted);
}
.nexus-note {
  margin-top: 6px;
  padding: 4px 8px;
  font-size: 11.5px;
  border: 1px solid var(--nx-warn);
  border-radius: 3px;
  background: var(--nx-bg-subtle);
  color: var(--nx-warn);
}
.nexus-details {
  margin-top: 6px;
  border-top: 1px solid var(--nx-border);
  padding-top: 5px;
}
.nexus-details summary {
  cursor: pointer;
  font-size: 11.5px;
  color: var(--nx-fg-muted);
  font-weight: 500;
}
.nexus-table {
  width: 100%;
  border-collapse: collapse;
  margin-top: 5px;
  font-size: 11.5px;
}
.nexus-table th, .nexus-table td {
  text-align: left;
  padding: 3px 6px;
  border-bottom: 1px solid var(--nx-border);
}
.nexus-table th {
  color: var(--nx-fg-muted);
  font-weight: 600;
}
.nexus-mono { font-family: var(--nx-mono); }
</style>
""".strip()
