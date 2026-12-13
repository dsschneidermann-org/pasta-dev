---
name: cook
description: Workflow for planning, building and documenting software. Follow instructions when user asks to design, implement, build, fix a bug, change or spec.
---

# Pasta usage

Follow the pasta MCP instructions to start the user requested workflow. Immediately ToolSearch for the pasta MCP instructions tool and call it, then load the rest of the tool schemas.

Follow the user request for a new workflow and call ExitWorktree immediately to reset old state the user wanted to drop - don't inspect the previous worktree and follow the users new instructions.

If the pasta MCP server isn't running, stop and tell the user to start it. If the expected workspace (named in the user's request, or else in memory) is missing or archived in `listWorkspaces`, stop and tell the user which workspace you expected.
