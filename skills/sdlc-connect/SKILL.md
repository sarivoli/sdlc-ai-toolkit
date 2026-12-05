---
name: sdlc-connect
description: One-step sign-in check for the SDLC toolkit - makes the editor ask for the Jira (atlassian) and GitLab (gitlab) MCP sign-ins right away by calling one harmless read-only tool on each, then checks git access and the code graph index, and reports what is connected. Use right after installing, when Jira or GitLab tools are missing or unauthorized, or when the developer says "connect", "sign in", "log in" or "authenticate".
---

# Connect Jira, GitLab and git

Load the `sdlc-conventions` skill first. Read-only: this skill never changes
tickets, merge requests or code.

The Jira and GitLab MCP servers use OAuth. The editor (VS Code, Cursor,
Claude Code, ...) keeps those tokens and asks for the sign-in the **first
time a tool of that server is used**. So the fastest sign-in is to use one
read-only tool on each server, now.

## Steps

1. **Jira** - call the Atlassian tool `atlassianUserInfo` (if it is not
   available, `getAccessibleAtlassianResources`). The editor shows a
   prompt such as *"The MCP server `atlassian` wants to authenticate"*:
   tell the developer to click **Allow** and approve in the browser, then
   call the tool again. Report the Jira user and site it returns.
2. **GitLab** - call one read-only `gitlab` tool, e.g. `get_mcp_server_version`,
   or a search for the project/group from `@@SDLC@@ config` (`gitlab.group`).
   Same prompt, same answer: **Allow**, approve in the browser, retry once.
3. **Git and code graph** - run `@@SDLC@@ checklist` and read the git and
   code graph lines. If git is open, give the developer the command
   `@@SDLC@@ auth` to run in a terminal (it is interactive: SSH key or
   keychain credential helper, opens the browser). If the graph is not
   indexed, offer to run the index command it printed.
4. **Report** one short table: Jira / GitLab / git / code graph -> connected
   (as whom) or what is still to do. With panels, use `sdlc_ui_checklist`.

## If a server's tools do not show up at all

- The servers are defined in `~/.copilot/mcp-config.json` (VS Code 1.142+,
  Copilot CLI) - not in the VS Code profile `mcp.json`. On older VS Code
  they are in the profile `mcp.json`.
- VS Code: open **Chat: Open Customizations > MCP Servers**, select the
  server and start it (older VS Code: Command Palette `MCP: List Servers` >
  server > Start Server). Trust the server if asked.
- VS Code **Customizations > Migrations** listing `atlassian` / `gitlab`
  means an older, hand-made entry with the same name is still in the profile
  `mcp.json`. The toolkit entry is already active: choose **Ignore**, or
  re-run the installer with `--retire-vscode-mcp`.
- Copilot Business/Enterprise: the org admin must allow MCP servers in the
  GitHub Copilot policies, otherwise these tools stay disabled.
- Claude Code / Gemini CLI: `/mcp` > server > Authenticate.

Never ask the developer to paste a password or token into the chat.
