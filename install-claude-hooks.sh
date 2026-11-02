#!/bin/sh
# Register agent-sessiond's hook in ~/.claude/settings.json (idempotent).
# Keeps every existing hook; backs the file up first.
set -eu
settings="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
here=$(cd "$(dirname "$0")" && pwd)
cmd="python3 -I -S $here/agent_sessiond.py hook"

[ -f "$settings" ] || echo '{}' >"$settings"
backup="$settings.bak-agent-sessiond.$(date +%Y%m%d-%H%M%S)"
cp "$settings" "$backup"
jq --arg c "$cmd" '
  def h: {hooks: [{type: "command", command: $c, timeout: 5}]};
  .hooks //= {} |
  reduce ("SessionStart","UserPromptSubmit","PreToolUse","PostToolUse",
          "PermissionRequest","Notification","Stop","SessionEnd",
          "SubagentStart","SubagentStop") as $e
    (.; .hooks[$e] = ((.hooks[$e] // [])
                      | map(select((.hooks // []) | all(.command != $c)))) + [h])
' "$backup" >"$settings.new"
jq -e . "$settings.new" >/dev/null
mv "$settings.new" "$settings"
echo "hooks installed in $settings (backup: $backup)"
jq -c '.hooks | to_entries[] | {event: .key, hooks: (.value | length)}' "$settings"
