# ChatGPT / Codex desktop (ChatGPT.exe) — add a local folder as a Project

Store app, `C:\Program Files\WindowsApps\OpenAI.Codex_<ver>_x64__2p2nqsd0c76g0\app\ChatGPT.exe`.
ChatGPT and Codex are two modes of one process; both use `%USERPROFILE%\.codex`.

## Add a folder (UI flow)

1. Sidebar → **Projects** header row → **Add new project** (the `+` right of the header).
   Background element clicks land fine, but if the window is partly off-screen the
   click is refused as `element_not_visible` — maximize it first
   (`ShowWindow(hwnd, 3)` via user32) so the renderer's element bounds are on screen.
2. **Create project** modal: `set_value` on the `Project name` Edit (AXValue works).
3. `Source folders` → **Add** → a native **"Select Project Root"** dialog opens.
   Do NOT browse: `set_value` the `Folder:` Edit at the bottom to the full path
   (`C:\Users\skyla\Documents\HermesVault`), verify it by screenshot, then
   **Select Folder**. The folder then appears as a chip in the modal.
4. **Create project** → modal closes, project is created.

Shortcut: the command menu (`Search`, or Ctrl+K) lists **Open folder (Ctrl+O)** — the
same folder picker, which opens/reuses the project for that root.

## Verify (do not trust the sidebar)

The sidebar `Projects` list is a filtered/recent subset — it showed one entry while
14 projects existed. Verify three ways instead:

- Search the command menu for the project name: it renders a **Project** result with
  the root path.
- `%USERPROFILE%\.codex\state_5.sqlite`:
  `select p.id,p.name,r.path from projects p join project_roots r on r.project_id=p.id;`
- `%USERPROFILE%\.codex\config.toml` gets `[projects.'<path>'] trust_level = "trusted"`.
  That entry can pre-exist (created by Codex CLI) — its presence alone does NOT mean
  the Project was added in the desktop UI; check `projects`/`project_roots` too.

Opening the project in Work mode shows a `Change project: <name>` chip next to the
composer — cheapest on-screen proof that the project is live. Clear any stray draft
text (ctrl+a, delete) before leaving; never send.

## Coordinate trap on high-DPI

The AX tree reports bounds in physical pixels while the window rect from
`GetWindowRect` is DPI-virtualized (1536x864 logical vs 1920x1020 physical at 125%).
`coordinate=` takes **screenshot** pixels and multiplies by the reported
`bounds_scale`, so click by `element=` whenever the tree has one, and read back the
`Posted click … at (x, y)` line to see the real screen point.
