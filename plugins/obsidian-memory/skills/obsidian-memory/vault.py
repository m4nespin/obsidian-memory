"""Obsidian memory vault helper. Stdlib only.

Usage: python vault.py <command> [args]
  context            SessionStart hook: print the index and the current project's page
  index              rebuild index.md from page frontmatter
  search TERMS...    rank pages by term hits
  lint               report problems (exit 1 on errors)
  log OP TITLE       append an entry to log.md
  archive PAGE       move a page to archive/ and mark it archived
  sessions [--since ISO] [--until ISO] [--per-session CHARS]
                     digest of Claude Code transcripts since the last `mark`
                     (a range with --until is a backfill: it never moves the mark)
  mark               record the last `sessions` scan as processed
  init               create the vault skeleton (idempotent)
  setup [--vault PATH] [--remote URL]
                     save this machine's vault path and git remote; clone or create the vault
  sync [--quiet]     commit vault changes, pull --rebase, push (refuses to push secrets)

The vault path comes from, in order: $OBSIDIAN_MEMORY_VAULT, the plugin option `vault`
($CLAUDE_PLUGIN_OPTION_VAULT, set in hooks), or ~/.claude/obsidian-memory.json.
"""
import datetime as dt
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

CONFIG_FILE = Path.home() / ".claude" / "obsidian-memory.json"


def _load_config():
    """Merge the saved config with plugin options; persist options so Claude's own shell finds them."""
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    changed = False
    for key in ("vault", "remote"):
        opt = os.environ.get(f"CLAUDE_PLUGIN_OPTION_{key.upper()}", "").strip()
        if opt and cfg.get(key) != opt:
            cfg[key], changed = opt, True
    if changed:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


CONFIG = _load_config()
_vault = os.environ.get("OBSIDIAN_MEMORY_VAULT") or CONFIG.get("vault")
VAULT = Path(_vault).expanduser() if _vault else None
STATE = VAULT / ".memory-state.json" if VAULT else None
TRANSCRIPTS = Path.home() / ".claude" / "projects"

# Folder -> what lives there. Order is the index order.
FOLDERS = {
    "me": "Who the user is: role, background, goals, tastes",
    "feedback": "How the user wants Claude to work (rules with Why / How to apply)",
    "projects": "Ongoing work: goals, decisions, state, gotchas",
    "people": "People the user works with",
    "topics": "Concepts and knowledge worth keeping",
    "references": "Pointers to external systems, URLs, dashboards",
    "sources": "Summaries of files in raw/",
}
SPECIAL = {"index.md", "log.md"}
SKIP_DIRS = {".obsidian", ".git", ".trash", "raw", "archive"}
REQUIRED = ("summary", "updated")
STALE_DAYS = {"projects": 60, "references": 180}
MAX_PAGE_LINES = 150
MAX_PAGE_CHARS = 8000
SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}"
    r"|xox[bap]-[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY"
    # A literal value with lowercase and a digit; env var names like DEFAULT_ADMIN_* pass.
    r"|(?i:password|passwd|secret|api[_-]?key)\s*[:=]\s*[\"']?(?=\S*\d)(?=\S*[a-z])[^\s\"']{8,})"
)
LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
# SessionStart output over 10,000 chars gets cut to a 2,000-char preview, so stay under it.
CONTEXT_INDEX_CHARS = 6500
CONTEXT_PROJECT_CHARS = 2500
TODAY = dt.date.today().isoformat()


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(2)


def parse(path):
    """Return (frontmatter dict, body). Flat YAML only: key: value and key: [a, b]."""
    text = path.read_text(encoding="utf-8")
    meta, body = {}, text
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            body = text[end + 4 :].lstrip("\n")
            for line in text[4:end].splitlines():
                if ":" not in line or line.startswith((" ", "-")):
                    continue
                k, v = line.split(":", 1)
                v = v.strip().strip('"').strip("'")
                if v.startswith("[") and v.endswith("]"):
                    v = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
                meta[k.strip()] = v
    return meta, body


def write_meta(path, meta, body):
    lines = ["---"]
    for k, v in meta.items():
        lines.append(f"{k}: [{', '.join(v)}]" if isinstance(v, list) else f"{k}: {v}")
    path.write_text("\n".join(lines) + "\n---\n\n" + body.lstrip("\n"), encoding="utf-8")


def pages(include_archive=False):
    out = []
    for p in sorted(VAULT.rglob("*.md")):
        rel = p.relative_to(VAULT)
        top = rel.parts[0]
        if top in SKIP_DIRS and not (include_archive and top == "archive"):
            continue
        if len(rel.parts) == 1 and rel.name in SPECIAL:
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        out.append(p)
    return out


def folder_of(p):
    rel = p.relative_to(VAULT)
    return rel.parts[0] if len(rel.parts) > 1 else ""


def git(*args, timeout=60, check=False):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", *args], cwd=VAULT, capture_output=True, text=True,
                          timeout=timeout, env=env, check=check)


def _has_remote():
    return VAULT and (VAULT / ".git").exists() and bool(git("remote").stdout.strip())


def _rebuild_index_quietly():
    """index.md is generated, so after a pull rebuild it instead of trusting a merged copy."""
    before = (VAULT / "index.md").read_text(encoding="utf-8") if (VAULT / "index.md").exists() else ""
    _write_index()
    if (VAULT / "index.md").read_text(encoding="utf-8") != before:
        git("add", "index.md")
        git("commit", "-q", "-m", "chore(memory): rebuild index")


def _state():
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE and STATE.exists() else {}


def _save_state(state):
    STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---------- commands ----------

def cmd_setup(args):
    """Save this machine's config, then clone the vault from the remote or create it."""
    global VAULT, STATE
    cfg = dict(CONFIG)
    if "--vault" in args:
        cfg["vault"] = args[args.index("--vault") + 1]
    if "--remote" in args:
        cfg["remote"] = args[args.index("--remote") + 1]
    if not cfg.get("vault"):
        die("setup needs --vault PATH (or the plugin's `vault` option)")
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    VAULT = Path(cfg["vault"]).expanduser()
    STATE = VAULT / ".memory-state.json"
    remote = cfg.get("remote")
    if remote and not (VAULT / ".git").exists():
        if VAULT.exists() and any(VAULT.iterdir()):
            die(f"{VAULT} exists and is not a git repo; move it or pick another --vault")
        VAULT.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["git", "clone", "-q", remote, str(VAULT)], capture_output=True, text=True,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if r.returncode:
            die(f"clone failed: {r.stderr.strip()}")
        print(f"cloned {remote} -> {VAULT}")
    cmd_init([])
    if remote and not _has_remote():
        git("remote", "add", "origin", remote, check=True)
        print(f"remote origin = {remote}")


def cmd_sync(args):
    """Commit local changes, rebase onto the remote, push. Never pushes a page lint flags as a secret."""
    quiet = "--quiet" in args
    say = (lambda *_: None) if quiet else print
    if not VAULT or not (VAULT / ".git").exists():
        say("no vault git repo; run setup")
        return
    lock = VAULT / ".git" / "obsidian-memory-sync.lock"
    try:
        if lock.exists() and dt.datetime.now().timestamp() - lock.stat().st_mtime > 120:
            lock.unlink()
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except FileExistsError:
        say("another sync is running")
        return
    try:
        _sync(say)
    finally:
        lock.unlink(missing_ok=True)


def _sync(say):
    state = _state()
    try:
        if git("status", "--porcelain").stdout.strip():
            secrets = [l for l in _lint_errors() if "secret" in l]
            if secrets:
                state["sync_blocked"] = secrets
                _save_state(state)
                say("not syncing, a page looks like it holds a secret:\n" + "\n".join(secrets))
                return
            git("add", "-A", check=True)
            git("commit", "-q", "-m", f"chore(memory): sync from {platform.node()}", check=True)
        state.pop("sync_blocked", None)
        if _has_remote():
            branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            pull = git("pull", "-q", "--rebase", "origin", branch, timeout=30)
            if pull.returncode and "couldn't find remote ref" not in pull.stderr:
                git("rebase", "--abort")
                state["sync_conflict"] = pull.stderr.strip()[-500:] or "pull failed"
                _save_state(state)
                say("pull failed; local commits kept:\n" + state["sync_conflict"])
                return
            _rebuild_index_quietly()
            push = git("push", "-q", "-u", "origin", branch, timeout=30)
            if push.returncode:
                state["sync_conflict"] = push.stderr.strip()[-500:]
                _save_state(state)
                say("push failed:\n" + state["sync_conflict"])
                return
        state.pop("sync_conflict", None)
        say("synced")
    except (subprocess.SubprocessError, OSError) as e:
        state["sync_conflict"] = str(e)[:500]
        say(f"sync error: {e}")
    if STATE:
        _save_state(state)


def cmd_init(_):
    VAULT.mkdir(parents=True, exist_ok=True)
    for d in [*FOLDERS, "raw", "raw/assets", "archive"]:
        (VAULT / d).mkdir(exist_ok=True)
    log = VAULT / "log.md"
    if not log.exists():
        log.write_text("# Log\n\nAppend-only. One `## [date] op | title` entry per change.\n", encoding="utf-8")
    gi = VAULT / ".gitignore"
    if not gi.exists():
        gi.write_text(".obsidian/workspace*.json\n.trash/\n.memory-state.json\n", encoding="utf-8")
    ga = VAULT / ".gitattributes"
    rule = "*.md merge=union"
    if rule not in (ga.read_text(encoding="utf-8") if ga.exists() else ""):
        with ga.open("a", encoding="utf-8") as f:
            f.write(f"# Two devices editing one page keep both sides; maintenance tidies duplicates.\n{rule}\n")
    if not (VAULT / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=VAULT, check=True)
    cmd_index([])
    print(f"vault ready: {VAULT}")


def cmd_index(_):
    print(f"index.md: {_write_index()} pages")


def _write_index():
    groups = {f: [] for f in FOLDERS}
    loose = []
    for p in pages():
        meta, _ = parse(p)
        entry = f"- [[{p.stem}]] — {meta.get('summary', '(no summary)')}"
        (groups.get(folder_of(p), loose)).append(entry)
    n = sum(len(v) for v in groups.values()) + len(loose)
    out = [
        "# Index",
        "",
        f"Generated by vault.py from page frontmatter. Do not edit by hand. {n} pages, rebuilt {TODAY}.",
        "",
    ]
    for f, desc in FOLDERS.items():
        if groups[f]:
            out += [f"## {f}", f"_{desc}_", "", *groups[f], ""]
    if loose:
        out += ["## unfiled", "", *loose, ""]
    (VAULT / "index.md").write_text("\n".join(out), encoding="utf-8")
    return n


def cmd_search(args):
    if not args:
        die("search needs terms")
    terms = [t.lower() for t in args]
    scored = []
    for p in pages(include_archive=True):
        meta, body = parse(p)
        head = (p.stem + " " + str(meta.get("summary", "")) + " " + " ".join(meta.get("tags", []) or [])).lower()
        low = body.lower()
        score = sum(head.count(t) * 5 + low.count(t) for t in terms)
        if score:
            hits = [l.strip() for l in body.splitlines() if any(t in l.lower() for t in terms)][:3]
            scored.append((score, p, meta, hits))
    scored.sort(key=lambda x: -x[0])
    for score, p, meta, hits in scored[:12]:
        print(f"{p.relative_to(VAULT).as_posix()}  ({score}) — {meta.get('summary', '')}")
        for h in hits:
            print(f"    {h[:160]}")
    if not scored:
        print("no matches")


def _lint_errors():
    errors, _ = _lint()
    return errors


def cmd_lint(_):
    errors, warns = _lint()
    for e in errors:
        print("ERROR", e)
    for w in warns:
        print("WARN ", w)
    print(f"{len(pages(include_archive=True))} pages, {len(errors)} errors, {len(warns)} warnings")
    sys.exit(1 if errors else 0)


def _lint():
    errors, warns = [], []
    all_pages = pages(include_archive=True)
    names = {}
    for p in all_pages:
        names.setdefault(p.stem.lower(), []).append(p)
    for stem, ps in names.items():
        if len(ps) > 1:
            errors.append(f"duplicate page name '{stem}': " + ", ".join(x.relative_to(VAULT).as_posix() for x in ps))
    inbound = {p.stem.lower(): 0 for p in all_pages}
    raw = {p.stem.lower() for p in (VAULT / "raw").rglob("*") if p.is_file()} if (VAULT / "raw").exists() else set()
    for p in all_pages:
        rel = p.relative_to(VAULT).as_posix()
        meta, body = parse(p)
        if folder_of(p) not in FOLDERS and folder_of(p) != "archive":
            warns.append(f"{rel}: not in a known folder ({', '.join(FOLDERS)})")
        for k in REQUIRED:
            if not meta.get(k):
                errors.append(f"{rel}: missing frontmatter '{k}'")
        if SECRET_RE.search(body) or SECRET_RE.search(str(meta)):
            errors.append(f"{rel}: looks like it contains a secret; remove it")
        if body.count("\n") > MAX_PAGE_LINES or len(body) > MAX_PAGE_CHARS:
            warns.append(f"{rel}: {len(body)} chars, {body.count(chr(10))} lines; split or condense")
        for target in LINK_RE.findall(body):
            t = Path(target.strip()).stem.lower()
            if t in inbound:
                if t != p.stem.lower():
                    inbound[t] += 1
            elif t not in raw:
                warns.append(f"{rel}: broken link [[{target}]]")
        limit = STALE_DAYS.get(folder_of(p))
        upd = meta.get("updated")
        if limit and isinstance(upd, str):
            try:
                age = (dt.date.today() - dt.date.fromisoformat(upd[:10])).days
                if age > limit:
                    warns.append(f"{rel}: not updated in {age} days; verify, update or archive")
            except ValueError:
                errors.append(f"{rel}: 'updated' is not an ISO date")
    for p in all_pages:
        if folder_of(p) != "archive" and inbound[p.stem.lower()] == 0 and folder_of(p) != "me":
            warns.append(f"{p.relative_to(VAULT).as_posix()}: orphan (no inbound links)")
    return errors, warns


def cmd_log(args):
    if len(args) < 2:
        die("log needs OP TITLE")
    with (VAULT / "log.md").open("a", encoding="utf-8") as f:
        f.write(f"\n## [{TODAY}] {args[0]} | {' '.join(args[1:])}\n")
    print("logged")


def cmd_archive(args):
    if not args:
        die("archive needs a page name")
    name = Path(args[0]).stem.lower()
    match = [p for p in pages() if p.stem.lower() == name]
    if not match:
        die(f"no live page named {args[0]}")
    src = match[0]
    meta, body = parse(src)
    meta["status"] = "archived"
    meta["archived"] = TODAY
    meta["from"] = folder_of(src)
    dst = VAULT / "archive" / src.name
    dst.parent.mkdir(exist_ok=True)
    write_meta(dst, meta, body)
    src.unlink()
    cmd_index([])
    print(f"archived {src.relative_to(VAULT).as_posix()} -> archive/{src.name}")


def _text_of(content):
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if isinstance(b, dict) and b.get("type") == "text":
            parts.append(b.get("text", ""))
    return "\n".join(parts)


def _clip(s, n):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def cmd_sessions(args):
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    scan_at = dt.datetime.now().isoformat(timespec="seconds")
    since = None
    if "--since" in args:
        since = dt.datetime.fromisoformat(args[args.index("--since") + 1]).timestamp()
    elif state.get("last_maintain"):
        since = dt.datetime.fromisoformat(state["last_maintain"]).timestamp()
    else:
        since = (dt.datetime.now() - dt.timedelta(days=7)).timestamp()
    until = dt.datetime.fromisoformat(args[args.index("--until") + 1]).timestamp() if "--until" in args else None
    files = sorted(
        (f for f in TRANSCRIPTS.glob("*/*.jsonl") if f.stat().st_mtime > since),
        key=lambda f: f.stat().st_mtime,
    )
    budget, per_session = 80000, 7000
    if "--per-session" in args:
        per_session = int(args[args.index("--per-session") + 1])
        budget = max(budget, per_session * 4)
    last_shown = since
    out = []
    for f in files:
        title, cwd, turns = "", "", []
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            t = d.get("type")
            if t == "custom-title":
                title = d.get("customTitle") or d.get("title") or title
            if t not in ("user", "assistant") or d.get("isSidechain"):
                continue
            ts = d.get("timestamp", "")
            if ts:
                when = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                if when <= since or (until and when > until):
                    continue
            cwd = d.get("cwd") or cwd
            text = re.sub(r"\[Image: source: [^\]]*\]", "[image]", _text_of(d.get("message", {}).get("content")))
            if not text.strip() or text.lstrip().startswith("<"):
                continue
            who = "USER" if t == "user" else "CLAUDE"
            turns.append(f"{who}: {_clip(text, 700 if who == 'USER' else 500)}")
        if not turns:
            continue
        block = f"### {f.stem[:8]} {title} — {cwd}\n" + "\n".join(turns)
        if len(block) > per_session:
            block = block[:per_session] + "\n…(session truncated)"
        if budget - len(block) < 0:
            # Only mark up to the last session shown, so `mark` never skips unread ones.
            scan_at = dt.datetime.fromtimestamp(last_shown).isoformat(timespec="seconds")
            nxt = dt.datetime.fromtimestamp(last_shown).isoformat(timespec="seconds")
            out.append(f"…budget reached before all {len(files)} sessions. Continue with --since {nxt}"
                       + ("" if until else ", or `mark` then run `sessions` again."))
            break
        budget -= len(block)
        last_shown = f.stat().st_mtime
        out.append(block)
    print("\n\n".join(out) if out else "no new sessions")
    if until:
        return
    state["scan_at"] = scan_at
    STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def cmd_mark(_):
    """Record the last `sessions` scan as processed, so the next scan starts there."""
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    if not state.get("scan_at"):
        die("run `sessions` first")
    state["last_maintain"] = state.pop("scan_at")
    STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    print(f"marked sessions processed up to {state['last_maintain']}")


def _current_projects(cwd):
    """Project pages whose `repo` contains cwd."""
    found = []
    for p in pages():
        if folder_of(p) != "projects":
            continue
        meta, body = parse(p)
        repos = meta.get("repo") or []
        for r in [repos] if isinstance(repos, str) else repos:
            try:
                rp = Path(r).resolve()
            except OSError:
                continue
            if cwd == rp or rp in cwd.parents:
                found.append((p, body))
                break
    return found


def _startup_index(focus):
    """The index as it fits the SessionStart budget.

    Small vault: every page with its summary. Large vault: summaries for the
    focus pages (current project and its links), me/ and feedback/, in that
    order while they fit; bare names for the rest, so nothing is invisible.
    """
    cat = []
    for p in pages():
        meta, _ = parse(p)
        cat.append((folder_of(p), p.stem, meta.get("summary", "(no summary)")))
    order = {f: i for i, f in enumerate(FOLDERS)}
    cat.sort(key=lambda c: (order.get(c[0], len(order)), c[1]))
    line = lambda c: f"- {c[0] or 'unfiled'}/{c[1]} — {c[2]}"
    full = "\n".join(line(c) for c in cat)
    if len(full) <= CONTEXT_INDEX_CHARS:
        return f"## Index ({len(cat)} pages)\n" + full

    rank = lambda c: 0 if c[1].lower() in focus else 1 if c[0] == "me" else 2 if c[0] == "feedback" else 3
    detailed, used = set(), 0
    for c in sorted((c for c in cat if rank(c) < 3), key=rank):
        cost = len(line(c)) + 1
        if used + cost > CONTEXT_INDEX_CHARS * 0.65:
            break
        detailed.add(c[1])
        used += cost
    out = [f"## Index ({len(cat)} pages; summaries for the pages most likely to matter here, names for the rest)"]
    out += [line(c) for c in cat if c[1] in detailed]
    out += ["", "Other pages (read or `vault.py search` them when relevant):"]
    names = {}
    for c in cat:
        if c[1] not in detailed:
            names.setdefault(c[0] or "unfiled", []).append(c[1])
    budget = CONTEXT_INDEX_CHARS - used - 200
    rows = list(names.items())
    for i, (folder, stems) in enumerate(rows):
        row = f"- {folder}: " + ", ".join(stems)
        if len(row) > budget:
            kept = []
            for st in stems:
                if len(f"- {folder}: " + ", ".join(kept + [st])) + 40 > budget:
                    break
                kept.append(st)
            rest = f"…{len(stems) - len(kept)} more (see index.md)" if kept else f"{len(stems)} pages (see index.md)"
            row = f"- {folder}: " + ", ".join(kept + [rest])
        out.append(row)
        budget -= len(row) + 1
        if budget <= 0 and i < len(rows) - 1:
            out.append("- " + ", ".join(f for f, _ in rows[i + 1 :]) + ": see index.md")
            break
    return "\n".join(out)


def cmd_context(_):
    if not VAULT:
        print("obsidian-memory: no vault configured on this machine. Set the plugin's `vault` option "
              "or run `vault.py setup --vault PATH [--remote URL]` (see the obsidian-memory skill).")
        return
    if CONFIG.get("remote") and not (VAULT / ".git").exists():
        try:
            cmd_setup([])
        except SystemExit:
            pass
    if _has_remote():
        try:
            if git("pull", "-q", "--rebase", "--autostash", timeout=8).returncode:
                git("rebase", "--abort")
        except subprocess.SubprocessError:
            pass
    if not (VAULT / "index.md").exists():
        return
    hook = {}
    if not sys.stdin.isatty():
        try:
            hook = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            hook = {}
    cwd = Path(hook.get("cwd") or os.getcwd()).resolve()
    projects = _current_projects(cwd)
    focus = set()
    for p, body in projects:
        focus.add(p.stem.lower())
        focus.update(Path(t.strip()).stem.lower() for t in LINK_RE.findall(body))
    state = _state()
    warn = []
    if state.get("sync_conflict"):
        warn.append(f"WARNING: the vault failed to sync last time ({state['sync_conflict'][:200]}). "
                    "Run `vault.py sync`, resolve any git conflict in the vault, and tell the user.")
    if state.get("sync_blocked"):
        warn.append("WARNING: vault sync is blocked because a page looks like it holds a secret: "
                    + "; ".join(state["sync_blocked"]) + ". Remove it, then run `vault.py sync`.")
    out = [
        *warn,
        f"# Long-term memory (Obsidian vault at {VAULT.as_posix()})",
        "This vault is your long-term memory and replaces the built-in memory directory: never write "
        "MEMORY.md or memory files under ~/.claude/projects/. Follow the obsidian-memory skill: check the "
        "vault before answering questions about the user or past work, and save anything worth remembering to it.",
        "",
        _startup_index(focus),
    ]
    for p, body in projects:
        text = body.strip()
        if len(text) > CONTEXT_PROJECT_CHARS:
            text = text[:CONTEXT_PROJECT_CHARS] + f"\n…(read projects/{p.name} for the rest)"
        out += ["", f"## Current project page: {p.stem}", text]
    print("\n".join(out))


COMMANDS = {
    "setup": cmd_setup,
    "sync": cmd_sync,
    "init": cmd_init,
    "index": cmd_index,
    "search": cmd_search,
    "lint": cmd_lint,
    "log": cmd_log,
    "archive": cmd_archive,
    "sessions": cmd_sessions,
    "context": cmd_context,
    "mark": cmd_mark,
}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(2)
    if VAULT is None and sys.argv[1] not in ("setup", "context", "sync"):
        die("no vault configured: run `vault.py setup --vault PATH [--remote URL]`")
    COMMANDS[sys.argv[1]](sys.argv[2:])
