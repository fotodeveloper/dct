   Which transport the agent can use depends on how it runs: an agent in an
   INTERACTIVE session with the dct MCP server (the owner's Codex session, a
   Claude Code session) writes `suggest_findings` itself under its own label
   — then step 2 is already done (check `export_triage`: its participant and
   its positions are there; never write them a second time). An agent run
   NON-INTERACTIVELY (a fresh `codex exec` session as the counter-model, a
   background subagent) cannot call MCP tools (its approval policy refuses
   them): give it the blind export file and the checkout, run it in the
   background and wait for it to finish (never cut it short with a short
   timeout), ask it to write its answers as a file holding the map above
   (e.g. `proposals-<label>.json` in the session scratchpad), and do step 2
   yourself with `by` = that agent's label. The ledger records the proposer
   either way; it never records who transported the file.
