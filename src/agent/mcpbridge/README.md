<!--
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# kdenlive_agent_mcp: the editor's tools for the built-in agent

Claude Code (headless, one process per task, see `../agentprocess.h`) launches this stdio MCP server. It forwards to
the editor's automation socket (`../automationserver.cpp`). MCP side: `initialize` (echoes the client's protocol
version if known: 2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05), `ping`, `tools/list`, `tools/call`, empty
`resources/list` / `prompts/list`, batches (an empty batch gets -32600); `notifications/cancelled` abandons the call
and tells the editor; other notifications are ignored; unknown methods get -32601; `arguments` that are not an
object get -32602.

The bridge is event driven (a QSocketNotifier on stdin, QLocalSocket signals): pings and cancellations are answered
while a call runs, several calls can be in flight, and end of input (Claude Code exited or was killed) makes it send
a task-wide cancel to the editor and exit at once.

## Environment
| variable | meaning |
|---|---|
| `KDL_AGENT_SOCKET` | automation socket path (required; AF_UNIX limit: 103 bytes, checked by AgentProcess) |
| `KDL_AGENT_TASK_ID`, `KDL_AGENT_PROPOSAL_ID` | copied into the context of every call (initial values) |
| `KDL_AGENT_CONTEXT` | JSON file `{"taskId","proposalId"}`, re-read before every call and overriding the two above. AgentProcess writes it (atomically) at start and on `setProposalId()`, so a warm session can serve a new request with a new proposal without a restart |
| `KDL_AGENT_IMAGE_LOG` | file the bridge appends `{"ref","path","caption"}` (one JSON line) to for each picture it shows; AgentProcess resolves refs there |
| `KDL_AGENT_TIMEOUT_MS` | per call, default 120000 |
| `KDL_AGENT_MAX_TEXT` | text truncated beyond this many characters (with a note), default 24000 |
| `KDL_AGENT_MAX_IMAGES`, `KDL_AGENT_MAX_IMAGE_BYTES` | default 8 images, 3 MB each |
| `KDL_AGENT_TOOL_FILTER` | optional comma-separated registry name prefixes to expose |
| `KDL_AGENT_NAME_MAP` | file the bridge writes `{"<mcp name>":"<registry name>"}` to after each tools/list (AgentProcess sets it and reads it for display names) |
| `KDL_AGENT_LOG` | optional protocol log file (socket paths and failures are logged here, never shown to the model) |

## Registry commands it sends (one JSON object per line; the shape `AutomationServer::handle()` parses)
    -> {"id":1,"cmd":"tools","args":{"agent":true}}
    <- {"id":1,"ok":true,"result":{"tools":[{"name":"grade.set","description":"...","inputSchema":{"type":"object",...},
                                              "agent":true,"effect":"edit"}],"count":N}}
       entries with "agent": false are skipped; "effect" (read/view/edit) becomes the MCP readOnlyHint annotation
       ("annotations" and "title" pass through; "schema"/"input_schema" are accepted for inputSchema)
    -> {"id":2,"cmd":"call","args":{"tool":"grade.set","args":{...},
                                    "ctx":{"actor":"agent","origin":"mcp","taskId":"...","proposalId":"..."}}}
    <- {"id":2,"ok":true,"result":{...}}   or   {"id":2,"ok":false,"error":"plain message"}
    -> {"id":3,"cmd":"cancel","args":{"taskId":"...","requestId":2}}       fire and forget; the answer is ignored
       requestId (the id of the abandoned "call" on this connection) is absent for a task-wide cancel (bridge exiting).

**Missing on the editor side:** `cancel` is not implemented in `automationserver.cpp` / `ToolRegistry` yet (an older
editor answers "unknown", which the bridge ignores). It should abort that task's in-flight asynchronous work
(analysis, baking, waits), and the editor's own Cancel button should call the same path. Until then an abandoned call
runs to completion in the editor, but no longer blocks the bridge or the agent.

## Result conventions
All optional: `text` (what the model reads), `images` = `[{"path":"/abs.jpg","caption":"...","mime":"image/jpeg"}]`
or `image` = one such object or a path, or (when neither is present) a top-level `path` ending in .png / .jpg / .jpeg /
.webp / .gif, with an optional top-level `caption` (the automation server's `screenshot` result has this shape, so it is
shown without change). `isError`: true (a tool-level failure the model should see and handle). Every other field is
passed to the model as compact JSON after `text`.

**Requirement for registry tools: a tool that produces a picture the model must see (frames, contact sheets, grade
previews, scopes, screenshots) returns it in one of these shapes.** Any other key holding a path is just text. Images
become MCP image content (base64) so the model sees them; keep them small (contact sheets around 1600 px wide, JPEG).

Before each image the bridge adds a text line `[kdenlive-image <ref>] <caption>`. The local path is NOT in it (it would
go to the API): the bridge writes `{ref, path, caption}` to `KDL_AGENT_IMAGE_LOG`, and AgentProcess resolves the ref
there and emits `pictureShown(toolId, path, caption)`. Captions must not contain user paths either.

## Names
Registry names are mapped to MCP names by replacing every character outside `[A-Za-z0-9_-]` with `_` (`grade.set`
-> `grade_set`, seen by the model as `mcp__kdenlive__grade_set`; clashes get a `_2` suffix). The exact mapping is
written to `KDL_AGENT_NAME_MAP`, so names such as `sequence.insert_clip` are shown correctly.

## Proposals in a warm session
The proposal id is not fixed for the life of the process. After Merge / Discard, or when the same warm session
serves a new request, the host calls `AgentProcess::setProposalId(newId)` (an empty id means "no proposal"; edits then
go to the active sequence directly) before `sendMessage()`. The bridge reads the context file before each call, so the
next tool call carries the new id. Tested: `setProposalId: warm session routes the next calls to the new proposal`.

## Still needed on the editor side (not part of this component)
* `src/agent/CMakeLists.txt`: add `agentprocess.cpp`, `agentprompt.cpp` (AUTOMOC) and `add_subdirectory(mcpbridge)`;
  install `kdenlive_agent_mcp` next to the kdenlive executable (bundle `Contents/MacOS/`).
* `AutomationServer`: a `cancel` command `{taskId, requestId?}` that aborts that task's in-flight asynchronous work
  (the bridge already sends it; an editor that answers "unknown" is tolerated).
* Picture-producing tools (monitor frame, contact sheet, grade preview, scopes) return `image` / `images` or a
  top-level image `path` as described above.
