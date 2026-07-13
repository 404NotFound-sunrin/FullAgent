#!/usr/bin/env python3
"""Build semantic Obsidian navigation for the whole workspace.

Third-party and environment trees are excluded. Generated ``_obsidian.md``
maps and managed link blocks are deterministic and safe to refresh.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import quote


START = "<!-- OBSIDIAN_LINKS_START -->"
END = "<!-- OBSIDIAN_LINKS_END -->"
EXCLUDED_PARTS = {".git", ".venv", "venv", "node_modules", ".pytest_cache", "site-packages"}
PRIMARY_ORDER = [
    "task.md", "brainstorm.md", "plan.md", "architecture.md", "test-plan.md",
    "conversation.md", "questions.md", "answers.md", "visual_report.md",
    "codex-review.md", "review.md", "candidates.md", "judge.md", "shards.md",
    "report.md", "README.md", "AGENTS.md",
]
def is_document(path: Path) -> bool:
    return path.suffix.lower() == ".md" and not any(
        part in EXCLUDED_PARTS or part.endswith((".dist-info", ".egg-info"))
        for part in path.parts
    )


def rel_link(source: Path, target: Path, label: str) -> str:
    relative = os.path.relpath(target, source.parent).replace(os.sep, "/")
    return f"[{label}]({quote(relative, safe='/#._-')})"


def title(path: Path) -> str:
    if path.name == "_obsidian.md":
        return path.parent.name or "Workspace"
    return path.stem.replace("-", " ").replace("_", " ")


def replace_block(path: Path, links: list[tuple[str, Path]]) -> None:
    if path.name == "_obsidian.md" or not path.is_file():
        return
    unique: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for label, target in links:
        target = target.resolve()
        if target == path.resolve() or target in seen or not target.is_file():
            continue
        seen.add(target)
        unique.append((label, target))
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(
        rf"\n?{re.escape(START)}.*?{re.escape(END)}\n?",
        "\n",
        text,
        flags=re.DOTALL,
    ).rstrip()
    if not unique:
        path.write_text(text + "\n", encoding="utf-8")
        return
    lines = ["", "", START, "## Obsidian Navigation", ""]
    lines.extend(f"- {rel_link(path, target, label)}" for label, target in unique)
    lines.extend([END, ""])
    path.write_text(text + "\n".join(lines), encoding="utf-8")


def write_index(path: Path, heading: str, parent: Path | None, sections: list[tuple[str, list[Path]]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# {heading}", "", "Generated Obsidian navigation. Do not edit the managed structure manually.", ""]
    if parent and parent.is_file():
        lines.extend([f"- {rel_link(path, parent, 'Parent map')}", ""])
    for section, targets in sections:
        targets = [target for target in targets if target.is_file() and target.resolve() != path.resolve()]
        if not targets:
            continue
        lines.extend([f"## {section}", ""])
        lines.extend(f"- {rel_link(path, target, title(target))}" for target in targets)
        lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def ordered_docs(directory: Path, recursive: bool = False) -> list[Path]:
    docs = list(directory.rglob("*.md") if recursive else directory.glob("*.md"))
    docs = [p for p in docs if is_document(p) and p.name != "_obsidian.md"]
    rank = {name: index for index, name in enumerate(PRIMARY_ORDER)}
    return sorted(docs, key=lambda p: (rank.get(p.name, len(rank)), str(p)))


def state_paths(run: Path, root: Path) -> list[tuple[str, Path]]:
    state_file = run / "state.json"
    if not state_file.is_file():
        return []
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    result = []
    for label, key in (("Product repository", "repo"), ("Run worktree", "worktree")):
        raw = state.get(key)
        if not raw:
            continue
        target_root = Path(raw)
        candidates = [target_root / "_obsidian.md", target_root / "README.md"]
        target = next((p for p in candidates if p.is_file()), None)
        if target and root in target.resolve().parents:
            result.append((label, target))
    return result


def build_runs(root: Path, workspace_map: Path) -> dict[str, Path]:
    runs_root = root / "FullAgent" / "runs"
    collection = runs_root / "_obsidian.md"
    run_dirs = sorted(p for p in runs_root.iterdir() if p.is_dir()) if runs_root.is_dir() else []
    indexes: dict[str, Path] = {}
    run_names = {run.name for run in run_dirs}
    for run in run_dirs:
        index = run / "_obsidian.md"
        indexes[run.name] = index
        primary = ordered_docs(run)
        messages = sorted((run / "messages").glob("*.md")) if (run / "messages").is_dir() else []
        related = [target for _, target in state_paths(run, root)]
        brief_dir = root / "FullAgent" / "briefs" / run.name[:15]
        related.extend(ordered_docs(brief_dir) if brief_dir.is_dir() else [])
        family: list[Path] = []
        family_match = re.match(r"^(.*)-([cs]\d+)$", run.name)
        if family_match and family_match.group(1) in run_names:
            family.append(runs_root / family_match.group(1) / "_obsidian.md")
        family.extend(
            runs_root / name / "_obsidian.md"
            for name in sorted(run_names)
            if re.fullmatch(re.escape(run.name) + r"-[cs]\d+", name)
        )
        message_endpoints = messages[:1] + (messages[-1:] if len(messages) > 1 else [])
        write_index(index, f"Run · {run.name}", collection, [
            ("Run Artifacts", primary), ("Timeline Entry And Exit", message_endpoints),
            ("Arena Or Shard Family", family), ("Related Product Context", related),
        ])
        for position, doc in enumerate(primary):
            peers = []
            if position:
                peers.append(("Previous artifact", primary[position - 1]))
            if position + 1 < len(primary):
                peers.append(("Next artifact", primary[position + 1]))
            replace_block(doc, peers)
        for position, message in enumerate(messages):
            links = []
            if position:
                links.append(("Previous message", messages[position - 1]))
            if position + 1 < len(messages):
                links.append(("Next message", messages[position + 1]))
            replace_block(message, links)
    write_index(collection, "FullAgent Run History", workspace_map, [
        ("Runs", [indexes[name] for name in sorted(indexes, reverse=True)]),
    ])
    return indexes


def runs_for_path(root: Path, path: Path, run_indexes: dict[str, Path]) -> list[Path]:
    matches: list[Path] = []
    resolved = path.resolve()
    for name, index in run_indexes.items():
        state_file = index.parent / "state.json"
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
        candidates = [Path(raw).resolve() for key in ("repo", "worktree") if (raw := state.get(key))]
        if any(resolved == candidate or resolved in candidate.parents or candidate in resolved.parents for candidate in candidates):
            matches.append(index)
        elif resolved.name and resolved.name in name:
            matches.append(index)
    return list(dict.fromkeys(matches))


def build_briefs(root: Path, workspace_map: Path, run_indexes: dict[str, Path]) -> None:
    briefs_root = root / "FullAgent" / "briefs"
    collection = briefs_root / "_obsidian.md"
    indexes = []
    if briefs_root.is_dir():
        for brief_dir in sorted(p for p in briefs_root.iterdir() if p.is_dir()):
            index = brief_dir / "_obsidian.md"
            indexes.append(index)
            docs = ordered_docs(brief_dir)
            matching_runs = [idx for name, idx in run_indexes.items() if name.startswith(brief_dir.name)]
            write_index(index, f"Brief · {brief_dir.name}", collection, [
                ("Inputs", docs), ("Runs From This Brief", matching_runs),
            ])
            for position, doc in enumerate(docs):
                links = []
                if position:
                    links.append(("Previous input", docs[position - 1]))
                if position + 1 < len(docs):
                    links.append(("Next input", docs[position + 1]))
                replace_block(doc, links)
    write_index(collection, "Brief And Design History", workspace_map, [("Briefs", indexes)])


def leaf_worktrees(base: Path) -> list[Path]:
    if not base.is_dir():
        return []
    leaves = []
    for directory in base.rglob("*"):
        if not directory.is_dir() or any(part in EXCLUDED_PARTS for part in directory.parts):
            continue
        direct_docs = [p for p in directory.glob("*.md") if is_document(p) and p.name != "_obsidian.md"]
        if direct_docs:
            leaves.append(directory)
    return sorted(set(leaves))


def build_collection(root: Path, relative: str, heading: str, workspace_map: Path, run_indexes: dict[str, Path]) -> None:
    base = root / relative
    collection = base / "_obsidian.md"
    indexes = []
    for leaf in leaf_worktrees(base):
        index = leaf / "_obsidian.md"
        indexes.append(index)
        docs = ordered_docs(leaf, recursive=True)
        matching_runs = runs_for_path(root, leaf, run_indexes)
        write_index(index, f"{heading} · {leaf.name}", collection, [
            ("Documents", docs), ("Related Runs", matching_runs),
        ])
        for position, doc in enumerate(docs):
            links = []
            if position:
                links.append(("Previous document", docs[position - 1]))
            if position + 1 < len(docs):
                links.append(("Next document", docs[position + 1]))
            replace_block(doc, links)
    write_index(collection, heading, workspace_map, [("Entries", indexes)])


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    workspace_map = root / "DOCUMENTATION.md"
    run_indexes = build_runs(root, workspace_map)
    build_briefs(root, workspace_map, run_indexes)
    build_collection(root, "projects", "Product Repositories", workspace_map, run_indexes)
    build_collection(root, "worktrees", "Product Worktrees", workspace_map, run_indexes)
    build_collection(root, "FullAgent-worktrees", "Historical FullAgent Worktrees", workspace_map, run_indexes)
    print("Obsidian navigation refreshed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
