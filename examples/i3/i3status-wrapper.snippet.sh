# Snippet for an i3status JSON wrapper (the "holder" pattern from i3status' contrib
# wrapper): adds one i3bar block per agent session plus click handling.
#
# Three changes are needed in the wrapper:
#   1. the functions below (set AGENT_SESSIONS_I3 to your checkout);
#   2. enable click events in the protocol header that i3status prints first:
#        i3status </dev/null | (read line; echo "$line" | jq -c '. + {click_events: true}'; ...
#   3. call `agent_sessions` in the per-line loop, next to your other holders.
# i3status.conf.snippet adds the holder block that `agent_sessions` replaces.

AGENT_SESSIONS_I3="$HOME/workspace/agent-sessiond/adapters/i3/agent-sessions-i3"  # adjust

function agent_sessions {
  # Running Claude Code sessions (one chip each), published by agent-sessiond.
  local blocks
  blocks=$("$AGENT_SESSIONS_I3" blocks 2>/dev/null) || blocks='[{"full_text":"agents ?","color":"#888A85","name":"agent_sessions","instance":"none"}]'
  json_array=$(echo "$json_array" | jq -c --argjson b "$blocks" \
    '[.[] | if .instance == "holder__agent_sessions" then $b[] else . end]')
}

function handle_clicks {
  # i3bar writes one JSON click event per line to our stdin ("[" first, then ",{...}").
  # Left: detailed list with that agent preselected. Right: focus that agent.
  # Middle: jump to whoever needs you.
  local line name instance button x y
  while read -r line; do
    line="${line#,}"
    [ "${line:0:1}" = "{" ] || continue
    IFS=$'\t' read -r name instance button x y < <(jq -r '[.name // "", .instance // "", .button // "", .x // 0, .y // 0] | @tsv' <<<"$line" 2>/dev/null)
    [ "$name" = agent_sessions ] || continue
    case "$button:$instance" in
      1:none|1:more|3:none|3:more) "$AGENT_SESSIONS_I3" pick --at "$x,$y" >/dev/null 2>&1 & ;;
      3:*) "$AGENT_SESSIONS_I3" focus "$instance" >/dev/null 2>&1 & ;;
      1:*) "$AGENT_SESSIONS_I3" pick "$instance" --at "$x,$y" >/dev/null 2>&1 & ;;
      2:*) "$AGENT_SESSIONS_I3" next >/dev/null 2>&1 & ;;
    esac
  done
}

# Keep i3bar's stdin (click events) for the handler; i3status itself gets none.
exec 3<&0
handle_clicks <&3 &
exec 3<&-
