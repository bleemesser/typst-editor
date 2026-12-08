# Using the editor

[Back to the documentation index](../README.md)

## How it works

The editor shows the Typst source on one side and the compiled PDF on the other. Changes sync live between everyone in the project, and presence indicators show who is working where. The PDF is compiled in each user's browser with Typst as WebAssembly, so there is no compile service on the server.

## Projects, documents and files

A project is one file tree of folders and files.

- A **document** is a `.typ` file with its own preview, shares, read links and comments, for example `Chapters/Introduction.typ`. A project can contain several documents, and each one compiles on its own.
- The **main document** is the document that the project opens first and that the project menu exports. Each project has at most one. A new project starts with `main.typ` as its main document. To change it, use **Set as main** in the file menu.
- A **file** is everything else: plain Typst modules (`part.typ`), bibliographies (`refs.bib`), images, fonts and so on. **Preview on its own** turns a `.typ` module into a document at the same path. **Stop previewing on its own** turns it back.
- A document and a file cannot have the same path. Names are compared without regard to case.
- Folders can be nested up to 16 levels inside a project.

Paths in Typst code are relative to the folder of the `.typ` file that contains them:

```typst
// In a document inside Chapters/
#include "part.typ"              // Chapters/part.typ
#image("../img/logo.png")        // img/logo.png
#image("/img/logo.png")          // also img/logo.png, from the project root
```

A document can include another document, for example `#include "Chapter 1.typ"`.

Packages from the Typst package registry (`#import "@preview/..."`) are loaded by the browser from `packages.typst.org`.

Reloading the page reopens the document you had open. A new browser tab starts on the start page. The start page lists your projects in a table that you can sort and search.

## The sidebar

The sidebar shows one project at a time. A narrow rail on its left edge switches between the panels:

- **Files**: the file tree of the current project.
- **Outline**: the headings of the open document.
- **Search**: names and file contents in all your projects.
- **Snippets**: your own reusable Typst code.
- **Shared with me**: projects and documents that other users share with you, grouped by project.
- **Trash**: deleted items.

The bottom of the rail has the theme, the start page and the settings. Below 1200 pixels of window width, the sidebar starts folded to the rail.

### Switch projects

Click the project name at the top of the sidebar to open the project switcher. It lists your recent projects. Type to find a project, and press Enter to open it. **All projects** opens the start page, and **New project** creates one.

When you open a project, its main document opens. If the project has no main document, a landing page lists its `.typ` files. Click **Set as main** next to a file to make it the main document. You can also open any file from the tree. It opens without a preview.

### The file tree

- Folders come first, then files in alphabetical order. An icon shows the type of each file.
- A house badge marks the main document. An eye badge marks a document that is not the main document (it previews on its own).
- A file that is not a document opens as a tab next to the main document, so the preview keeps showing the main document.
- The buttons above the tree create a file or a folder and upload files. Right-click in empty space for the same actions. Uploads go to the selected folder.
- The file menu (three dots or right-click) can rename, move, copy, download, set the main document and upload a new version of a file. F2 or a double-click renames a file.
- The filter box above the tree shows only the rows that match.
- The breadcrumb above the editor shows the project and the folder of the open file. Click it to show that folder in the tree.
- Ctrl+P (Cmd+P on macOS) opens **Quick open**. Type part of a file name and press Enter to open it.

### Search

The Search panel matches names and file contents in all your projects. A number next to a result counts the hits in it. Click the result to open it with the first hit selected. The filter button next to the search box chooses where to search: your projects, shared projects, snippets and the trash.

### Select several entries

You can select several files, documents and folders in the tree:

- Ctrl+click (Cmd+click on macOS) adds or removes an entry. Shift+click selects a range. Ctrl+Shift+click adds a range.
- Up and Down move between rows. Shift+Up and Shift+Down extend the selection. Ctrl+Space toggles a row. Ctrl+A selects every visible entry. Esc clears the selection.
- The menu of a selected row duplicates, copies, moves or trashes the whole selection. If you drag a selected row, all selected entries move. Delete moves them to the trash.

### Snippets and trash

- **Snippets** are your own reusable Typst modules. They are available in every project. Save the editor text as a snippet, and insert a snippet at the cursor in any document.
- Deleted documents, files and snippets go to the trash first. Click a trashed file to see its content, and restore it from there.

## Roles

Every project has one owner. The owner can share the project with other users as **editor** or **reviewer** by entering their username. They need an account on the server first.

| Role | Can do |
|---|---|
| Owner | Everything, including sharing, removing members and deleting the project. |
| Editor | Edit documents and files, accept or discard proposals. |
| Reviewer | Read, comment on lines, @-mention people and propose changes. Cannot change the source directly. |

Downgrading a member from editor to reviewer takes effect immediately, including in open editor sessions.

## Review

- **Comments** are attached to lines. Reply to them and resolve them when done.
- **Mentions**: write `@username` in a comment to notify someone.
- **Proposals**: reviewers (and agents in proposal mode) hand in their changes as a proposal. Owners and editors look at the diff and accept or discard it change by change, or accept all changes at once. Nothing changes before a human accepts it.
- **Inbox**: mentions, proposals and review results arrive in your inbox.

## Versions

A version is a saved state of the whole project, including its files. Unnamed versions are listed by the time they were saved; hovering a version shows when it was saved, whether by hand or automatically, who edited the project since the previous version and, with Git, its commit. Compare, rename, restore and delete are in the version's ⋯ menu.

- Versions you save yourself are kept until you delete them. Naming an automatic version keeps it too.
- Automatic versions are saved while you edit, but only when something changed since the last version. The project owner can turn them off. The project owner sets the minimum interval between two automatic versions (from *Immediately* to 7 days, default 30 minutes) and how many of them are kept (default 15) under **Version settings** (the slider icon in the version history). The first version of a project is always kept.

Each version stores a full copy of the project's files, so versions count toward the storage of a project.

### Git

The project owner can turn on **Save versions as Git commits** in the version settings. From then on every version, automatic or manual, becomes a commit in a repository on the server, starting with the newest version. Documents appear at their path next to the project files. Unnamed versions without changes add no commit; a named version always gets one, so its name shows up in the history.

- Optionally enter a remote repository (`https://` only, not loopback or link-local addresses) with a branch and an access token with push rights, for example a GitHub fine-grained token with *Contents: read and write* on that repository. You can also save a default access token once under Settings → Integrations and override it per project here. With **Push after every version** each new commit is pushed; otherwise push a version from its ⋯ menu. Tokens are stored encrypted and never shown again. The push never forces: if the remote branch has other commits, the push fails and the reason is shown.
- The project owner is the author of every commit. Everyone else who changed the project since the previous version is listed as `Co-authored-by`, if they entered a **Git email** under Settings → Integrations (saving or naming a version is no change). Use the address of your GitHub account to have the commits linked to your profile.
- Versions without a commit (from before Git was turned on) can be committed from their ⋯ menu; versions the remote does not have yet can be pushed from there too.
- Deleting or renaming a version does not change commits that already exist.
- Uploading such a ZIP as a new project keeps its Git history and fills in the remote and branch; only the access token has to be entered again. Hooks and the repository config from the ZIP are never used.

## Zotero

[Zotero](https://www.zotero.org/) is a free tool to collect and organize research sources. Typst Editor reads your Zotero libraries through the Zotero Web API, and writes to them only for files you sync both ways. This is not an official Zotero integration.

- **Connect**: create a private key on [zotero.org/settings/keys/new](https://www.zotero.org/settings/keys/new) and paste it under Settings → Integrations. Read access to your library and groups is enough, unless you want two-way sync (below). Your Zotero user ID is detected automatically. The key is stored encrypted and never sent back to the browser; every Zotero request goes through the server. If Zotero rejects the key later, the settings say so.
- **Import a library**: right-click in empty space in the file tree and choose **Import from Zotero**. Pick your own library or a group library, optionally a collection, and a target `.bib` file. The file stays linked and mirrors Zotero: the server syncs it every 5 minutes, and the badge next to the file syncs it right away. The badge turns red when a sync failed or is paused; its tooltip says why. All Zotero actions of the file (sync, replace with Zotero, sync settings, unlink) are in its file menu under **Zotero** and behind the Zotero button in its toolbar.
- **Sync settings**: **Sync settings…** in that menu turns the automatic sync off or on and sets the direction. *Zotero to this file* (default) never overwrites edits made here: they pause the sync until you choose **Replace with Zotero**. *Both ways* writes edits made here back to Zotero (changed fields and new entries; an entry removed here only leaves a linked collection, deleting items is done in Zotero). It needs a key with write access. An edit Zotero has no field for, an entry changed on both sides or a file that does not parse stops the sync with a message instead of losing either side. Only the member who linked a file can change its sync settings.
- **Add single entries**: the **+** with the red Z in the toolbar of a `.bib` file searches Zotero and appends the chosen entry. This works in unlinked `.bib` files and in global `.bib` modules; a linked file gets its entries from Zotero. **Cite from library** (the book icon in the toolbar of a document) has a Zotero tab: an entry that is already in the project is cited directly, any other is added to an unlinked `.bib` of the project. The `.bib` joins the document's `#bibliography(...)` list if needed.
- **Shared projects**: every member connects their own key. A linked file always syncs with the key of the member who linked it, whoever starts the sync, so every editor can sync it; with *Both ways*, every editor's edits reach that member's Zotero library.
- Changes from Zotero go straight into the project files, so the Zotero actions are not available while you work on a proposal.

## Export

- A single document as `.typ`, PDF, SVG or PNG.
- A whole project as ZIP. Every document and file is at its path, and empty folders are kept. The file name is the project title. When you import such a ZIP as a new project, the `.typ` files that no other file includes become documents. The main document is `main.typ` at the top level, else a document named like the project, else the one that uses the most files. With Git turned on, the ZIP contains the project's `.git` (history, remote and branch, never the token), and so does the backup under Settings → Backup and storage.

## Account settings

In the settings you can change your password (if you forgot it, your administrator can set a new one, see [Installation](../self-hosting/installation.md#forgotten-passwords)), upload an avatar, manage API keys for agents (see [Agents and MCP](agents-and-mcp.md)) and adjust editor preferences such as the spell-check language.

## Limits

Your administrator sets per-user quotas for documents and storage, see [Configuration](../self-hosting/configuration.md). Independent of those, a document text can be up to 200 KB, a `.bib` file up to 2 MB and any other single file up to 10 MB.
