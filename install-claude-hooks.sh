#!/bin/sh
# Register agent-sessiond's hook in ~/.claude/settings.json (idempotent).
# Replaces our hook from any earlier checkout path, keeps every other hook;
# backs the file up first.
set -eu
settings="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
here=$(cd "$(dirname "$0")" && pwd)
# The path goes in single quotes ('\'' for a quote in it). `|| true`: Claude Code
# treats exit code 2 as blocking, and python exits 2 if the checkout has moved.
q=$(printf '%s' "$here" | sed "s/'/'\\\\''/g")
cmd="python3 -I -S '$q/agent_sessiond.py' hook || true"

[ -f "$settings" ] || echo '{}' >"$settings"
backup="$settings.bak-agent-sessiond.$(date +%Y%m%d-%H%M%S)"
cp "$settings" "$backup"
jq --arg c "$cmd" --arg ours "agent_sessiond[.]py'? hook" '
  def h: {hooks: [{type: "command", command: $c, timeout: 5}]};
  .hooks //= {} |
  reduce ("SessionStart","UserPromptSubmit","PreToolUse","PostToolUse",
          "PermissionRequest","Notification","Stop","SessionEnd",
          "SubagentStart","SubagentStop") as $e
    (.; .hooks[$e] = ((.hooks[$e] // [])
                      | map(.hooks |= ((. // []) | map(select((.command // "") | test($ours) | not))))
                      | map(select(.hooks | length > 0))) + [h])
' "$backup" >"$settings.new"
jq -e . "$settings.new" >/dev/null
mv "$settings.new" "$settings"
echo "hooks installed in $settings (backup: $backup)"
jq -c '.hooks | to_entries[] | {event: .key, hooks: (.value | length)}' "$settings"
