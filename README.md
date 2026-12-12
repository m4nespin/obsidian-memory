# obsidian-memory

A Claude Code plugin that gives Claude long-term memory as an Obsidian vault of linked markdown pages, following Karpathy's [LLM wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) pattern. The vault syncs between devices through a private git repo.

What it does on every device:

- **Session start:** clones the vault if it is missing, pulls the latest pages, and loads the index (plus the current project's page) into Claude's context.
- **During a session:** the `obsidian-memory` skill tells Claude to check memory before answering and to save anything worth remembering.
- **After each turn that changed the vault:** commits and pushes in the background. A page that looks like it holds a password, token or key blocks the push until it is removed.

## Install on a device

Needs git, Python 3, and on Windows, Git Bash (it ships with Git for Windows). Git must be able to reach the private repos without prompting, for example via `gh auth login` and `gh auth setup-git`.

1. Add the marketplace and install the plugin:

   ```
   claude plugin marketplace add m4nespin/obsidian-memory
   claude plugin install obsidian-memory@obsidian-memory
   ```

2. Set the plugin's options when asked (or later in `/plugin`):
   - **Vault folder:** where the vault lives on this machine, e.g. `C:/Users/you/Documents/Claude Memory` or `~/Documents/Claude Memory`.
   - **Vault git remote:** the private vault repo, e.g. `https://github.com/m4nespin/claude-memory-vault.git`.

   The next session clones the vault there. Without the plugin options, run once:
   `python <plugin>/skills/obsidian-memory/vault.py setup --vault PATH --remote URL`.

3. Turn off Claude Code's built-in memory so there is one memory, not two. Add to `~/.claude/settings.json`:

   ```json
   "autoMemoryEnabled": false
   ```

   A plugin cannot change this setting.

4. Optional: open the vault folder in Obsidian ("Open folder as vault").

## Nightly maintenance

Organizing and pruning run as a scheduled task in the Claude desktop app, on **one** machine only, because two machines merging and archiving the same pages undo each other. Create it there with this prompt, daily:

> Run the daily maintenance pass on my long-term memory: load the `obsidian-memory` skill and follow its "Maintain (organize and prune)" section exactly. Touch nothing outside the vault.

On any other device, add a lighter task that only captures what in-session saving missed:

> Load the `obsidian-memory` skill. Run only step 1 (Capture) of its "Maintain" section, then steps 6 and 7. Do not lint, reconcile, organize or prune.

## Layout

```
.claude-plugin/marketplace.json      marketplace listing this one plugin
plugins/obsidian-memory/
  .claude-plugin/plugin.json         manifest and per-device options
  hooks/hooks.json                   SessionStart (pull + load) and Stop (sync)
  skills/obsidian-memory/SKILL.md    how Claude recalls, saves, ingests and maintains
  skills/obsidian-memory/vault.py    helper: setup, sync, index, search, lint, archive, sessions
```

Per-device settings live in `~/.claude/obsidian-memory.json`; the plugin's options are copied there so Claude's own shell finds them.
