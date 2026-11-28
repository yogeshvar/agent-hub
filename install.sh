#!/usr/bin/env bash
# Install agent-hub on the always-on Linux box (made for Omarchy / Arch). Re-runnable.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF_DIR="$HOME/.config/agent-hub"
UNIT_DIR="$HOME/.config/systemd/user"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }

[[ "$(uname -s)" == "Linux" ]] || warn "not Linux: skipping systemd steps (fine for a dev install)"

for bin in uv git tmux; do
  command -v "$bin" >/dev/null || { warn "missing $bin. On Arch: sudo pacman -S ${bin/uv/uv}"; exit 1; }
done

say "Installing Python deps (uv sync)"
(cd "$REPO" && uv sync --quiet)

say "Linking hub -> ~/.local/bin/hub"
mkdir -p "$HOME/.local/bin"
ln -sf "$REPO/.venv/bin/hub" "$HOME/.local/bin/hub"

if [[ ! -f "$CONF_DIR/agents.toml" ]]; then
  say "Copying agents.toml -> $CONF_DIR/agents.toml (edit this one)"
  mkdir -p "$CONF_DIR"
  cp "$REPO/agents.toml" "$CONF_DIR/agents.toml"
else
  say "Keeping existing $CONF_DIR/agents.toml"
fi

if [[ "$(uname -s)" == "Linux" ]] && command -v systemctl >/dev/null; then
  say "Installing systemd user service hubd"
  mkdir -p "$UNIT_DIR"
  cp "$REPO/systemd/hubd.service" "$UNIT_DIR/hubd.service"
  systemctl --user daemon-reload
  systemctl --user enable --now hubd.service
  if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]]; then
    say "Enabling linger so hubd keeps running when you're logged out"
    loginctl enable-linger "$USER" || warn "run: sudo loginctl enable-linger $USER"
  fi
fi

if command -v claude >/dev/null; then
  if claude mcp get agent-hub >/dev/null 2>&1; then
    say "Claude Code already has the agent-hub MCP server"
  else
    say "Registering agent-hub MCP server with Claude Code (user scope)"
    claude mcp add --scope user agent-hub -- uv run --quiet --project "$REPO" hub-mcp
  fi
else
  warn "claude not found; later run: claude mcp add --scope user agent-hub -- uv run --quiet --project $REPO hub-mcp"
fi

cat <<EOF

Done. Next steps:

  1. Check every worker (and fix grok flags in $CONF_DIR/agents.toml if told to):
       hub doctor

  2. Sign in each Grok account into its own home:
       hub login grok-a
       hub login grok-b

  3. Tailscale, if not set up yet (needs sudo):
       sudo pacman -S tailscale
       sudo systemctl enable --now tailscaled
       sudo tailscale up --ssh --hostname hub
       tailscale serve --bg 8787        # status page, tailnet only

  4. Try it:
       hub run claude "say hello" --wait
       hub ls
EOF
