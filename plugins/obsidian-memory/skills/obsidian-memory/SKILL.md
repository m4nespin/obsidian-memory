---
name: obsidian-memory
description: Long-term memory kept as an Obsidian vault of linked markdown pages (Karpathy's LLM-wiki pattern). Use it to recall anything about the user, their projects, people, preferences or past decisions before answering; to save anything worth remembering the moment it comes up; to ingest a source the user hands over; and to run the periodic organize-and-prune pass. Replaces the built-in per-project memory directory.
---

# Obsidian memory

The vault is your memory. You own and maintain it; the user reads it in Obsidian.

- Vault path: printed at the top of the memory block in your context. If no vault is configured, ask the user where it should live (and the git remote, if they sync devices) and run `vault.py setup --vault PATH [--remote URL]`.
- Sync: the vault is a git repo. Session start pulls and session end commits and pushes automatically. `vault.py sync` does both on demand and refuses to push a page that looks like it holds a secret. If the memory block shows a sync warning, fix it first.
- Helper: `python "${CLAUDE_PLUGIN_ROOT}/skills/obsidian-memory/vault.py" <command>`. Run it with no arguments for the command list.
- Edit pages with Read, Edit and Write directly. Never edit `index.md` by hand; `vault.py index` rebuilds it.

## Layout

| Path | Holds |
| --- | --- |
| `me/` | Who the user is: role, background, goals, tastes |
| `feedback/` | How the user wants you to work: corrections and confirmed approaches |
| `projects/` | One page per project: goal, decisions, current state, gotchas |
| `people/` | People the user works with |
| `topics/` | Concepts and knowledge worth keeping |
| `references/` | Pointers to external systems: URLs, dashboards, tickets |
| `sources/` | One summary page per file in `raw/` |
| `raw/` | Immutable inputs the user drops in (clippings, PDFs, notes). Read, never edit |
| `archive/` | Pruned pages. Out of the index, kept for history |
| `index.md` | Generated catalog: every page with its one-line summary |
| `log.md` | Append-only history of changes |

The folder is the page's type. The vault is a git repo, so every change is recoverable.

## Page format

File name is the title in kebab case (`ora-api-tests.md`). Names are unique across the vault so `[[links]]` resolve.

```markdown
---
summary: One line that tells a future you whether to open this page
updated: 2026-12-12
tags: [ora, testing]
repo: C:/Users/M4NU/Documents/workspace/ora   # projects only; the page then auto-loads in that folder
sources: [[some-source]]                       # when the facts came from raw/ or a source page
---

# Title

The facts, densest first. Absolute dates, never "yesterday".

**Why:** (feedback pages) the reason the user gave.
**How to apply:** (feedback pages) when and how it changes what you do.

Related: [[other-page]], [[another]]
```

Link every page to at least one other page. A project page links its feedback and people; topic pages link the projects that use them.

## Recall

The SessionStart hook puts the index, and the page of the project you are in, into your context. Once the vault outgrows the budget, only the current project's pages, `me/` and `feedback/` keep their summaries; the rest are listed by name. Before you answer anything that may touch the user, their work, a past decision or a preference:

1. Scan the index for pages that may apply, names included, and read them.
2. If the index has no clear hit, run `vault.py search <terms>`.
3. Treat what you read as what was true when written (`updated`). Check a named file, flag or command still exists before relying on it.
4. If the user asks a question the vault answers well and the answer took synthesis, file the answer back as a page.

## Save

Save in the moment, without being asked, whenever you learn something a future session would want:

- The user tells you about themselves, their role, goals or tastes → `me/`
- The user corrects you, or confirms a non-obvious approach worked → `feedback/` with Why and How to apply
- A project decision, constraint, deadline, state change or hard-won gotcha → `projects/<project>.md`
- Someone the user works with and what they own → `people/`
- An external system and where to find it → `references/`
- Durable knowledge you had to research or derive → `topics/`
- The user says "remember", "note that", "save this" → always save.

Do not save: anything the repo, git history or a CLAUDE.md already records; one-off task details; what a connector or meeting returned (save only a pointer, or the decision the user made about it); passwords, tokens or keys (save where they are kept instead); private facts about other people beyond their work role.

How:

1. Search first. Update the existing page rather than creating a near-duplicate. When a new fact contradicts an old one, replace the old one and note the change with its date.
2. Write the page with the format above and set `updated` to today.
3. Add `[[links]]` both ways where they help.
4. `vault.py index`, `vault.py log save "<page>: <what changed>"`, then `vault.py sync`.
5. Tell the user in one line what you saved and where.

## Ingest a source

When the user drops a file in `raw/` or hands you an article, transcript or document to keep:

1. Copy it into `raw/` unchanged if it is not there yet.
2. Read it. Tell the user the key takeaways in a few lines. Images it references live in `raw/assets/` (Obsidian's attachment folder); read the text first, then open the images that matter.
3. Write `sources/<name>.md`: summary, key facts with figures, and a link to the raw file.
4. Update every page it touches: projects, people, topics. Create a page for a concept that now has two or more mentions. Flag contradictions with older pages inline.
5. `vault.py index`, `vault.py log ingest "<source>"`, `vault.py sync`.

## Maintain (organize and prune)

A scheduled task runs this daily on one machine only (two machines organizing the same vault undo each other). Other devices run only step 1, then step 6 and 7. Run it by hand when the user asks to organize, clean up or prune memory.

1. **Capture.** `vault.py sessions` prints the user and Claude turns of every Claude Code session since the last run. Save what passes the Save rules and is not in the vault yet. Most sessions add nothing; skip them.
2. **Lint.** `vault.py lint`. Fix every ERROR. For each WARN:
   - broken link → fix the target or remove the link
   - orphan → link it from the pages it relates to, or archive it if nothing does
   - stale → check the fact against the repo or source if you can reach it; update `updated`, rewrite, or archive
   - oversize → split by subtopic or condense
3. **Reconcile.** For each page updated since the previous run (its `updated` is on or after the `last_maintain` date in `.memory-state.json`), read the pages it links to, the pages that link to it and the top `vault.py search` hits for its subject. Look for:
   - claims that contradict each other → keep the one with the newer evidence (git history of the project, the page's date) and rewrite the other, noting the change with its date; if you can't tell which is right, mark both `**Unconfirmed:**` and say so in the report
   - facts a newer page has superseded → update or remove the old statement
   - a concept or person mentioned on two or more pages with no page of its own → create one
   On Sundays, or when the user asks, do this for every page instead.
4. **Organize.** Merge pages that cover the same thing (keep one, move its facts, archive the other). Move misfiled pages to the right folder. Promote a concept repeated across pages to a `topics/` page.
5. **Prune.** `vault.py archive <page>` for pages about finished or abandoned work that no longer change how you act, superseded facts, and anything the user said to forget. Archive, never delete; deletion only when the user asks.
6. `vault.py index`, `vault.py lint` until it exits 0, `vault.py mark`, `vault.py log maintain "<one-line summary>"`.
7. Commit and push: `cd` into the vault, `git add -A && git commit -m "chore(memory): <summary>"`, then `vault.py sync`.
