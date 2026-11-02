#!/bin/sh
# Install agent-sessiond for the current user from this checkout (idempotent).
#
#   ./install.sh          daemon + CLI commands (+ the i3 focus watcher when i3 is found)
#   ./install.sh --no-i3  skip the i3 watcher
#
# Claude Code hooks are separate: ./install-claude-hooks.sh
set -eu

repo=$(cd "$(dirname "$0")" && pwd)
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
bindir="$HOME/.local/bin"
envfile="${XDG_CONFIG_HOME:-$HOME/.config}/agent-sessiond.env"
with_i3=1
[ "${1:-}" = "--no-i3" ] && with_i3=0
command -v i3-msg >/dev/null 2>&1 || with_i3=0

render() {  # render a template, replacing @REPO@ with this checkout's path
    sed "s|@REPO@|$repo|g" "$1" >"$2.tmp" && mv "$2.tmp" "$2"
}

mkdir -p "$units" "$bindir"
render "$repo/systemd/agent-sessiond.service" "$units/agent-sessiond.service"
[ "$with_i3" = 1 ] && render "$repo/systemd/agent-sessions-i3.service" "$units/agent-sessions-i3.service"

if [ ! -e "$envfile" ]; then
    render "$repo/config/agent-sessiond.env.example" "$envfile"
    echo "created $envfile"
fi

# `mark`, `unmark` and `icon` are meant to be run inside Claude Code as `! mark ...`.
for cmd in mark unmark icon; do
    printf '#!/bin/sh\nexec python3 -I -S %s/agent_sessiond.py %s "$@"\n' "$repo" "$cmd" >"$bindir/$cmd"
    chmod +x "$bindir/$cmd"
done

systemctl --user daemon-reload
systemctl --user enable --now agent-sessiond.service
systemctl --user restart agent-sessiond.service
if [ "$with_i3" = 1 ]; then
    systemctl --user restart agent-sessions-i3.service || true  # needs DISPLAY; i3 starts it too
fi

echo "agent-sessiond installed from $repo"
echo "next: ./install-claude-hooks.sh (once), then wire your bar (see README.md)"
