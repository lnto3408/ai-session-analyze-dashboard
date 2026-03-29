#!/usr/bin/env python3
"""
Claude Code Session Analyzer v3
- Universal: works on any user/OS without hardcoded paths
- Discovers projects from ~/.claude/projects/ directory structure
- Reclassifies "home" sessions by CWD/file-path analysis
- Collects CLAUDE.md, skills, agents, hooks, memory, configs
- Outputs: ~/.claude/dashboard/session-analysis.json
"""

import json
import os
import glob
import sys
import platform
from collections import defaultdict, Counter
from datetime import datetime

CLAUDE_DIR = os.path.expanduser("~/.claude")
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")
HOME_DIR = os.path.expanduser("~")
HOME_PREFIX = HOME_DIR.replace(os.sep, "-")  # e.g. /Users/agent -> -Users-agent
OUTPUT_FILE = os.path.join(CLAUDE_DIR, "dashboard", "session-analysis.json")

# Populated by discover_projects()
KNOWN_PROJECTS = {}  # name -> absolute path


def discover_projects():
    """Discover project directories from ~/.claude/projects/ structure.

    Claude Code encodes project paths as directory names:
      /Users/agent/card-news-maker -> -Users-agent-card-news-maker
      /home/john/.config/nvim      -> -home-john--config-nvim

    We reverse this to find actual project paths.
    """
    projects = {}

    if not os.path.isdir(PROJECTS_DIR):
        return projects

    for entry in os.listdir(PROJECTS_DIR):
        full = os.path.join(PROJECTS_DIR, entry)
        if not os.path.isdir(full):
            continue

        # Strip the home prefix to get relative project path
        # e.g. "-Users-agent-card-news-maker" -> "card-news-maker"
        # e.g. "-Users-agent--config-nvim" -> "-config-nvim" (dotfile)
        rel = entry
        if rel.startswith(HOME_PREFIX + "-"):
            rel = rel[len(HOME_PREFIX) + 1:]
        elif rel == HOME_PREFIX:
            rel = ""
        else:
            # Doesn't match our home prefix, skip
            continue

        if not rel:
            name = "home"
            proj_path = HOME_DIR
        else:
            # Restore dotfile paths: leading "-" means "." in original path
            # e.g. "-openclaw-workspace" -> ".openclaw/workspace" is tricky
            # We try to resolve by checking actual filesystem paths
            proj_path = _resolve_project_path(rel)
            if proj_path and os.path.isdir(proj_path):
                # Derive display name from the relative path
                name = _path_to_name(rel)
            else:
                # Path doesn't exist on disk, use the encoded name as-is
                name = normalize_name(rel)
                proj_path = os.path.join(HOME_DIR, rel)

        projects[name] = proj_path

    return projects


def _resolve_project_path(rel_encoded):
    """Resolve an encoded relative path back to an actual filesystem path.

    Claude Code encodes paths by replacing / with - and . with -.
    e.g. ".openclaw/workspace" -> "-openclaw-workspace"

    We try multiple interpretations to find the actual path.
    """
    # Direct interpretation: just join with HOME_DIR
    candidate = os.path.join(HOME_DIR, rel_encoded)
    if os.path.isdir(candidate):
        return candidate

    # If starts with "-", it's a dotfile: try with "." prefix
    if rel_encoded.startswith("-"):
        dotpath = "." + rel_encoded[1:]
        candidate = os.path.join(HOME_DIR, dotpath)
        if os.path.isdir(candidate):
            return candidate

        # Try interpreting remaining "-" as "/" for nested dotfile paths
        # e.g. "-openclaw-workspace" could be ".openclaw/workspace"
        parts = rel_encoded[1:].split("-")
        for i in range(1, len(parts)):
            dotpath = "." + "-".join(parts[:i]) + "/" + "-".join(parts[i:])
            candidate = os.path.join(HOME_DIR, dotpath)
            if os.path.isdir(candidate):
                return candidate
            # Also try with dots restored in subpath
            dotpath = "." + "-".join(parts[:i]) + "/." + "-".join(parts[i:])
            candidate = os.path.join(HOME_DIR, dotpath)
            if os.path.isdir(candidate):
                return candidate

    return os.path.join(HOME_DIR, rel_encoded)


def _path_to_name(rel_encoded):
    """Convert encoded relative path to a readable display name."""
    # Try to find the actual path first
    proj_path = _resolve_project_path(rel_encoded)
    if proj_path and os.path.isdir(proj_path):
        rel_to_home = os.path.relpath(proj_path, HOME_DIR)
        return normalize_name(rel_to_home.replace(os.sep, "-"))
    return normalize_name(rel_encoded)


def detect_project_from_paths(cwds, file_paths):
    """Given a set of cwds and file paths from a session, determine the most likely project."""
    project_hits = Counter()

    for path in list(cwds) + list(file_paths):
        path = path.rstrip("/")
        if not path.startswith(HOME_DIR):
            continue
        rel = path[len(HOME_DIR) + 1:]  # strip ~/

        # Direct project match
        for proj_name, proj_path in KNOWN_PROJECTS.items():
            if proj_path == HOME_DIR:
                continue
            proj_rel = os.path.relpath(proj_path, HOME_DIR)
            if rel == proj_rel or rel.startswith(proj_rel + "/"):
                project_hits[proj_name] += 1

    if project_hits:
        return project_hits.most_common(1)[0][0]
    return None


def normalize_name(name):
    """Normalize project name: strip dots, convert underscores to hyphens."""
    name = name.lstrip(".")
    name = name.replace("_", "-")
    if not name:
        return "home"
    return name


def parse_project_name(dir_name):
    """Convert directory name to readable project name using dynamic home prefix."""
    name = dir_name
    if name.startswith(HOME_PREFIX + "-"):
        name = name[len(HOME_PREFIX) + 1:]
    elif name == HOME_PREFIX:
        name = ""
    name = name.lstrip("-")
    if not name:
        return "home"

    # Check if this resolves to a known project
    proj_path = _resolve_project_path(name if not dir_name[len(HOME_PREFIX):].startswith("-") else dir_name[len(HOME_PREFIX) + 1:])
    if proj_path and os.path.isdir(proj_path):
        rel = os.path.relpath(proj_path, HOME_DIR)
        return normalize_name(rel.replace(os.sep, "-"))

    return normalize_name(name)


def get_all_project_dirs():
    """Get all known project directories as (name, path) pairs for scanning."""
    dirs = []
    for name, path in KNOWN_PROJECTS.items():
        if os.path.isdir(path):
            dirs.append((name, path))
    return dirs


def analyze_session_file(filepath, project_name):
    """Extract token usage, tool calls, and CWD data from a session JSONL file."""
    session_data = {
        "project": project_name,
        "session_id": os.path.basename(filepath).replace(".jsonl", ""),
        "file_size_mb": round(os.path.getsize(filepath) / (1024 * 1024), 2),
        "tokens": {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0},
        "models": defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}),
        "tool_calls": defaultdict(int),
        "tool_types": {"builtin": 0, "mcp": 0, "agent": 0},
        "hourly_tokens": defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}),
        "daily_hourly_tokens": defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}),
        "message_count": 0,
        "user_messages": 0,
        "assistant_messages": 0,
        "first_timestamp": None,
        "last_timestamp": None,
        "duration_minutes": 0,
        "cwds": set(),
        "file_paths": set(),
        "first_prompt": "",
    }

    try:
        with open(filepath, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                msg_type = obj.get("type", "")
                timestamp = obj.get("timestamp", "")
                cwd = obj.get("cwd", "")

                if cwd and cwd != HOME_DIR:
                    session_data["cwds"].add(cwd)

                if timestamp:
                    if session_data["first_timestamp"] is None:
                        session_data["first_timestamp"] = timestamp
                    session_data["last_timestamp"] = timestamp

                if msg_type == "user":
                    session_data["user_messages"] += 1
                    session_data["message_count"] += 1
                    # Capture first user prompt
                    if not session_data["first_prompt"]:
                        msg = obj.get("message", {})
                        if isinstance(msg, dict):
                            content = msg.get("content", "")
                            if isinstance(content, list):
                                for block in content:
                                    if isinstance(block, dict) and block.get("type") == "text":
                                        session_data["first_prompt"] = block.get("text", "")[:120]
                                        break
                            elif isinstance(content, str):
                                session_data["first_prompt"] = content[:120]

                elif msg_type == "assistant":
                    session_data["assistant_messages"] += 1
                    session_data["message_count"] += 1

                    message = obj.get("message", {})
                    if isinstance(message, dict):
                        usage = message.get("usage", {})
                        model = message.get("model", "unknown")

                        input_t = usage.get("input_tokens", 0)
                        output_t = usage.get("output_tokens", 0)
                        cache_read = usage.get("cache_read_input_tokens", 0)
                        cache_creation = usage.get("cache_creation_input_tokens", 0)

                        session_data["tokens"]["input"] += input_t
                        session_data["tokens"]["output"] += output_t
                        session_data["tokens"]["cache_read"] += cache_read
                        session_data["tokens"]["cache_creation"] += cache_creation

                        session_data["models"][model]["input"] += input_t
                        session_data["models"][model]["output"] += output_t
                        session_data["models"][model]["cache_read"] += cache_read
                        session_data["models"][model]["cache_creation"] += cache_creation

                        # Hourly token aggregation
                        if timestamp:
                            try:
                                ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                                hour_key = str(ts.hour)
                                session_data["hourly_tokens"][hour_key]["input"] += input_t
                                session_data["hourly_tokens"][hour_key]["output"] += output_t
                                session_data["hourly_tokens"][hour_key]["cache_read"] += cache_read
                                session_data["hourly_tokens"][hour_key]["cache_creation"] += cache_creation
                                # date+hour key for timeline
                                dh_key = ts.strftime("%Y-%m-%d %H")
                                session_data["daily_hourly_tokens"][dh_key]["input"] += input_t
                                session_data["daily_hourly_tokens"][dh_key]["output"] += output_t
                                session_data["daily_hourly_tokens"][dh_key]["cache_read"] += cache_read
                                session_data["daily_hourly_tokens"][dh_key]["cache_creation"] += cache_creation
                            except:
                                pass

                        content = message.get("content", [])
                        if isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "tool_use":
                                    tool_name = block.get("name", "unknown")
                                    session_data["tool_calls"][tool_name] += 1

                                    if tool_name.startswith("mcp__"):
                                        session_data["tool_types"]["mcp"] += 1
                                    elif tool_name == "Agent":
                                        session_data["tool_types"]["agent"] += 1
                                    else:
                                        session_data["tool_types"]["builtin"] += 1

                                    # Collect file paths for project detection
                                    inp = block.get("input", {})
                                    if isinstance(inp, dict):
                                        for key in ("file_path", "path", "cwd"):
                                            val = inp.get(key, "")
                                            if val and isinstance(val, str) and val.startswith("/"):
                                                session_data["file_paths"].add(val)

    except Exception as e:
        print(f"  Error reading {filepath}: {e}", file=sys.stderr)

    # Calculate duration
    if session_data["first_timestamp"] and session_data["last_timestamp"]:
        try:
            t1 = datetime.fromisoformat(session_data["first_timestamp"].replace("Z", "+00:00"))
            t2 = datetime.fromisoformat(session_data["last_timestamp"].replace("Z", "+00:00"))
            session_data["duration_minutes"] = round((t2 - t1).total_seconds() / 60, 1)
        except:
            pass

    # Convert sets and defaultdicts
    session_data["cwds"] = list(session_data["cwds"])
    session_data["file_paths"] = list(session_data["file_paths"])[:20]
    session_data["models"] = {k: dict(v) for k, v in session_data["models"].items()}
    session_data["tool_calls"] = dict(session_data["tool_calls"])
    session_data["hourly_tokens"] = {k: dict(v) for k, v in session_data["hourly_tokens"].items()}
    session_data["daily_hourly_tokens"] = {k: dict(v) for k, v in session_data["daily_hourly_tokens"].items()}

    return session_data


def get_file_meta(filepath):
    """Get detailed file metadata (cross-platform)."""
    stat = os.stat(filepath)
    with open(filepath, "r") as f:
        content = f.read()
    lines = content.count("\n") + 1
    headings = [l.strip() for l in content.split("\n") if l.strip().startswith("#")]

    # st_birthtime is macOS-only; fall back to st_ctime on other platforms
    try:
        created = datetime.fromtimestamp(stat.st_birthtime).isoformat()
    except AttributeError:
        created = datetime.fromtimestamp(stat.st_ctime).isoformat()

    return {
        "path": filepath,
        "size_bytes": stat.st_size,
        "lines": lines,
        "content": content,
        "created": created,
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "accessed": datetime.fromtimestamp(stat.st_atime).isoformat(),
        "headings": headings[:20],
    }


def collect_claude_md_files():
    """Find and read all CLAUDE.md files from known projects."""
    claude_mds = {}

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        if proj_name == "home":
            continue
        md_path = os.path.join(proj_path, "CLAUDE.md")
        if os.path.isfile(md_path):
            try:
                meta = get_file_meta(md_path)
                meta["project"] = proj_name
                claude_mds[proj_name] = meta
            except:
                pass

    return claude_mds


def collect_skills():
    """Find all skill files across known projects."""
    skills = []

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        skills_dir = os.path.join(proj_path, ".claude", "skills")
        if not os.path.isdir(skills_dir):
            continue

        for skill_dir in os.listdir(skills_dir):
            skill_path = os.path.join(skills_dir, skill_dir, "SKILL.md")
            if os.path.isfile(skill_path):
                try:
                    meta = get_file_meta(skill_path)
                    content = meta["content"]
                    name = skill_dir
                    description = ""
                    user_invocable = True
                    for line in content.split("\n")[:20]:
                        if line.strip().startswith("description:"):
                            description = line.split(":", 1)[1].strip().strip('"')
                        if "user_invocable: false" in line.lower() or "userinvocable: false" in line.lower():
                            user_invocable = False

                    skills.append({
                        "name": name,
                        "project": proj_name,
                        "path": skill_path,
                        "description": description,
                        "user_invocable": user_invocable,
                        "size_bytes": meta["size_bytes"],
                        "lines": meta["lines"],
                        "created": meta["created"],
                        "modified": meta["modified"],
                        "content": content,
                    })
                except:
                    pass
    return skills


def collect_agents():
    """Find all custom agent configs across known projects."""
    agents = []

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        agents_dir = os.path.join(proj_path, ".claude", "agents")
        if not os.path.isdir(agents_dir):
            continue

        for agent_file in glob.glob(os.path.join(agents_dir, "*.md")):
            try:
                meta = get_file_meta(agent_file)
                name = os.path.basename(agent_file).replace(".md", "")
                model = ""
                description = ""
                for line in meta["content"].split("\n")[:15]:
                    if line.strip().startswith("model:"):
                        model = line.split(":", 1)[1].strip().strip('"')
                    if line.strip().startswith("description:"):
                        description = line.split(":", 1)[1].strip().strip('"')

                agents.append({
                    "name": name,
                    "project": proj_name,
                    "path": agent_file,
                    "model": model,
                    "description": description,
                    "size_bytes": meta["size_bytes"],
                    "lines": meta["lines"],
                    "created": meta["created"],
                    "modified": meta["modified"],
                    "content": meta["content"],
                })
            except:
                pass
    return agents


def collect_hooks():
    """Find all custom hook scripts across known projects."""
    hooks = []

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        hooks_dir = os.path.join(proj_path, ".claude", "hooks")
        if not os.path.isdir(hooks_dir):
            continue

        for hook_file in glob.glob(os.path.join(hooks_dir, "*")):
            if os.path.isfile(hook_file):
                try:
                    stat = os.stat(hook_file)
                    with open(hook_file, "r") as f:
                        content = f.read()
                    hooks.append({
                        "name": os.path.basename(hook_file),
                        "project": proj_name,
                        "path": hook_file,
                        "size_bytes": stat.st_size,
                        "content": content[:1000],
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    })
                except:
                    pass
    return hooks


def collect_project_trees():
    """Build a file tree of each project's .claude/ structure + CLAUDE.md."""
    trees = {}

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        if proj_name == "home":
            continue
        if not os.path.isdir(proj_path):
            continue

        tree_files = []

        # Check root-level config files
        for fname in ["CLAUDE.md", "CLAUDE.local.md"]:
            fp = os.path.join(proj_path, fname)
            if os.path.isfile(fp):
                stat = os.stat(fp)
                with open(fp) as f:
                    lines = sum(1 for _ in f)
                tree_files.append({
                    "path": fname,
                    "type": "claude-md" if fname == "CLAUDE.md" else "claude-local-md",
                    "size": stat.st_size,
                    "lines": lines,
                    "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                })

        # Scan .claude/ directory
        claude_dir = os.path.join(proj_path, ".claude")
        if os.path.isdir(claude_dir):
            for root, dirs, files in os.walk(claude_dir):
                depth = root.replace(claude_dir, "").count(os.sep)
                if depth > 3:
                    continue
                dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "cache")]

                for fname in sorted(files):
                    fp = os.path.join(root, fname)
                    rel = os.path.join(".claude", os.path.relpath(fp, claude_dir))
                    try:
                        stat = os.stat(fp)
                        lines = 0
                        if fname.endswith((".md", ".json", ".sh", ".py", ".js")):
                            with open(fp) as f:
                                lines = sum(1 for _ in f)

                        ftype = "file"
                        parent_dir = os.path.basename(os.path.dirname(fp))
                        if parent_dir == "commands" or (parent_dir == ".claude" and fname.endswith(".md") and fname not in ("CLAUDE.md",)):
                            ftype = "command"
                        elif parent_dir == "rules":
                            ftype = "rule"
                        elif parent_dir == "agents":
                            ftype = "agent"
                        elif fname == "SKILL.md":
                            ftype = "skill"
                        elif fname == "settings.json":
                            ftype = "settings"
                        elif fname == "settings.local.json":
                            ftype = "settings-local"
                        elif parent_dir == "hooks" or fname.endswith(".sh"):
                            ftype = "hook"

                        tree_files.append({
                            "path": rel,
                            "type": ftype,
                            "size": stat.st_size,
                            "lines": lines,
                            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        })
                    except:
                        pass

        if tree_files:
            trees[proj_name] = tree_files

    return trees


def collect_memory_files():
    """Find all memory files in .claude/projects/*/memory/."""
    memories = {}
    for pdir in glob.glob(os.path.join(PROJECTS_DIR, "*", "memory")):
        proj_dir_name = os.path.basename(os.path.dirname(pdir))
        proj_name = parse_project_name(proj_dir_name)

        mem_files = []
        for mf in glob.glob(os.path.join(pdir, "*.md")):
            try:
                stat = os.stat(mf)
                with open(mf, "r") as f:
                    content = f.read()
                mem_files.append({
                    "name": os.path.basename(mf),
                    "path": mf,
                    "size_bytes": stat.st_size,
                    "lines": content.count("\n") + 1,
                    "content": content,
                    "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                })
            except:
                pass

        if mem_files:
            memories[proj_name] = mem_files

    return memories


def collect_project_configs():
    """Collect .claude/settings.json and .claude/rules/ per project."""
    configs = {}

    for proj_name, proj_path in KNOWN_PROJECTS.items():
        if proj_name == "home":
            continue
        if not os.path.isdir(proj_path):
            continue

        project_config = {}

        settings_path = os.path.join(proj_path, ".claude", "settings.json")
        if os.path.isfile(settings_path):
            try:
                with open(settings_path, "r") as f:
                    project_config["settings"] = json.load(f)
            except:
                pass

        rules_dir = os.path.join(proj_path, ".claude", "rules")
        if os.path.isdir(rules_dir):
            rules = {}
            for rf in glob.glob(os.path.join(rules_dir, "*.md")):
                try:
                    with open(rf, "r") as f:
                        rules[os.path.basename(rf)] = f.read()
                except:
                    pass
            if rules:
                project_config["rules"] = rules

        if project_config:
            configs[proj_name] = project_config

    return configs


def main():
    global KNOWN_PROJECTS
    print("Claude Code Session Analyzer v3")
    print("=" * 50)
    print(f"Home: {HOME_DIR}")
    print(f"Prefix: {HOME_PREFIX}")

    # Discover projects from ~/.claude/projects/
    KNOWN_PROJECTS = discover_projects()
    print(f"Discovered {len(KNOWN_PROJECTS)} projects")
    for name, path in sorted(KNOWN_PROJECTS.items()):
        print(f"  {name}: {path}")

    # Collect metadata
    claude_mds = collect_claude_md_files()
    print(f"\nFound {len(claude_mds)} CLAUDE.md files")

    project_configs = collect_project_configs()
    print(f"Found {len(project_configs)} project configs")

    skills = collect_skills()
    print(f"Found {len(skills)} skills")

    custom_agents = collect_agents()
    print(f"Found {len(custom_agents)} custom agents")

    hooks = collect_hooks()
    print(f"Found {len(hooks)} hook scripts")

    memory_files = collect_memory_files()
    total_mem = sum(len(v) for v in memory_files.values())
    print(f"Found {total_mem} memory files across {len(memory_files)} projects")

    project_trees = collect_project_trees()
    print(f"Found {len(project_trees)} project trees")

    all_sessions = []
    raw_project_sessions = defaultdict(list)

    # Scan all project directories matching our home prefix
    project_dirs = glob.glob(os.path.join(PROJECTS_DIR, HOME_PREFIX + "*"))

    for pdir in sorted(project_dirs):
        if not os.path.isdir(pdir):
            continue

        dir_name = os.path.basename(pdir)
        project_name = parse_project_name(dir_name)
        session_files = glob.glob(os.path.join(pdir, "*.jsonl"))

        if not session_files:
            continue

        print(f"\nProject dir: {project_name} ({len(session_files)} sessions)")

        for sf in sorted(session_files, key=os.path.getmtime, reverse=True):
            fsize = os.path.getsize(sf) / 1024 / 1024
            print(f"  Analyzing: {os.path.basename(sf)} ({fsize:.1f}MB)")
            sd = analyze_session_file(sf, project_name)
            raw_project_sessions[project_name].append(sd)

    # Reclassify "home" sessions
    print(f"\n{'=' * 50}")
    print("Reclassifying 'home' sessions by CWD analysis...")
    reclassified = 0

    if "home" in raw_project_sessions:
        remaining_home = []
        for sd in raw_project_sessions["home"]:
            detected = detect_project_from_paths(set(sd["cwds"]), set(sd["file_paths"]))
            if detected and detected != "home":
                sd["project"] = detected
                sd["reclassified_from"] = "home"
                raw_project_sessions[detected].append(sd)
                reclassified += 1
                print(f"  {sd['session_id'][:8]} -> {detected} (cwds: {sd['cwds'][:2]})")
            else:
                remaining_home.append(sd)

        raw_project_sessions["home"] = remaining_home
        print(f"Reclassified {reclassified} sessions from 'home'")
        print(f"Remaining in 'home': {len(remaining_home)} sessions")

    # Build project summaries
    project_summaries = {}

    for project_name, sessions in sorted(raw_project_sessions.items()):
        if not sessions:
            continue

        summary = {
            "name": project_name,
            "session_count": len(sessions),
            "total_tokens": {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0},
            "total_tool_calls": defaultdict(int),
            "total_tool_types": {"builtin": 0, "mcp": 0, "agent": 0},
            "total_messages": 0,
            "total_user_messages": 0,
            "total_file_size_mb": 0,
            "models": defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}),
            "sessions": [],
            "has_claude_md": project_name in claude_mds,
            "has_config": project_name in project_configs,
        }

        for sd in sessions:
            sd["project"] = project_name
            all_sessions.append(sd)
            summary["sessions"].append(sd["session_id"])

            for k in ["input", "output", "cache_read", "cache_creation"]:
                summary["total_tokens"][k] += sd["tokens"][k]
            for tool, count in sd["tool_calls"].items():
                summary["total_tool_calls"][tool] += count
            for tt in ["builtin", "mcp", "agent"]:
                summary["total_tool_types"][tt] += sd["tool_types"][tt]
            summary["total_messages"] += sd["message_count"]
            summary["total_user_messages"] += sd["user_messages"]
            summary["total_file_size_mb"] += sd["file_size_mb"]
            for model, tokens in sd["models"].items():
                for k in ["input", "output", "cache_read", "cache_creation"]:
                    summary["models"][model][k] += tokens[k]

        summary["total_tool_calls"] = dict(summary["total_tool_calls"])
        summary["models"] = {k: dict(v) for k, v in summary["models"].items()}

        total_t = summary["total_tokens"]
        total_all = total_t["input"] + total_t["output"] + total_t["cache_read"] + total_t["cache_creation"]
        print(f"\n  {project_name}: {total_all:,} tokens, {len(sessions)} sessions, {sum(summary['total_tool_calls'].values()):,} tool calls")

        project_summaries[project_name] = summary

    # Load stats-cache
    stats_cache = {}
    stats_path = os.path.join(CLAUDE_DIR, "stats-cache.json")
    if os.path.exists(stats_path):
        with open(stats_path) as f:
            stats_cache = json.load(f)

    # Build output
    output = {
        "generated_at": datetime.now().isoformat(),
        "projects": project_summaries,
        "sessions": all_sessions,
        "stats_cache": stats_cache,
        "claude_mds": claude_mds,
        "project_configs": project_configs,
        "skills": skills,
        "custom_agents": custom_agents,
        "hooks": hooks,
        "memory_files": memory_files,
        "project_trees": project_trees,
        "summary": {
            "total_projects": len(project_summaries),
            "total_sessions": len(all_sessions),
            "total_tokens": {
                "input": sum(p["total_tokens"]["input"] for p in project_summaries.values()),
                "output": sum(p["total_tokens"]["output"] for p in project_summaries.values()),
                "cache_read": sum(p["total_tokens"]["cache_read"] for p in project_summaries.values()),
                "cache_creation": sum(p["total_tokens"]["cache_creation"] for p in project_summaries.values()),
            },
        },
    }

    total = output["summary"]["total_tokens"]
    grand_total = sum(total.values())
    output["summary"]["grand_total_tokens"] = grand_total

    # Aggregate hourly tokens across all sessions
    hourly_tokens_all = defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0})
    daily_hourly_all = defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0})
    for s in all_sessions:
        for h, t in s.get("hourly_tokens", {}).items():
            for k in ["input", "output", "cache_read", "cache_creation"]:
                hourly_tokens_all[h][k] += t.get(k, 0)
        for dh, t in s.get("daily_hourly_tokens", {}).items():
            for k in ["input", "output", "cache_read", "cache_creation"]:
                daily_hourly_all[dh][k] += t.get(k, 0)
    output["summary"]["hourly_tokens"] = {k: dict(v) for k, v in hourly_tokens_all.items()}
    output["summary"]["daily_hourly_tokens"] = {k: dict(v) for k, v in sorted(daily_hourly_all.items())}

    with open(OUTPUT_FILE, "w") as f:
        json.dump(output, f, indent=2, default=str)

    print(f"\n{'=' * 50}")
    print(f"Total: {len(project_summaries)} projects, {len(all_sessions)} sessions")
    print(f"Grand total tokens: {grand_total:,}")
    print(f"Output: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
