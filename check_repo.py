# -*- coding: utf-8 -*-
"""仓库自检：确认索引和磁盘上的插件真正对得上。

只跑这一条就行：
    python check_repo.py

三项检查（任一不通过 → 退出码非 0）：
  1. 每个 .plugin 能被 ast.parse，且 __id__/__name__/__version__ 齐全；
  2. extera-plugins.json 的条目数与磁盘上 .plugin 文件数一致，id/file 一一对应；
  3. 索引里每个 sha256 与 size 与磁盘实际字节一致。

故意不复用 build_index 的解析逻辑：这里独立再算一遍，
脚本写错时才能互相打脸，而不是一起错。
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

# Windows 控制台默认 GBK，print 中文/勾号会 UnicodeEncodeError —— 显式切 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

REPO_ROOT = Path(__file__).resolve().parent
PLUGINS_DIR = REPO_ROOT / "plugins"
INDEX_PATH = REPO_ROOT / "extera-plugins.json"

REQUIRED_CONSTANTS = ("__id__", "__name__", "__version__")


def read_constants(path: Path) -> Dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: Dict[str, Any] = {}
    for node in tree.body:
        pairs: List[Tuple[ast.expr, ast.expr]] = []
        if isinstance(node, ast.Assign):
            pairs = [(t, node.value) for t in node.targets]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            pairs = [(node.target, node.value)]
        for target, value in pairs:
            if isinstance(target, ast.Name) and target.id in REQUIRED_CONSTANTS:
                out[target.id] = ast.literal_eval(value)
    return out


def main() -> int:
    errors: List[str] = []
    notes: List[str] = []

    # --- 检查 1：插件文件本身 ---
    plugin_files = sorted(PLUGINS_DIR.rglob("*.plugin")) if PLUGINS_DIR.is_dir() else []
    if not plugin_files:
        errors.append(f"{PLUGINS_DIR} 下没有 .plugin 文件")

    on_disk: Dict[str, Dict[str, Any]] = {}
    for path in plugin_files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            consts = read_constants(path)
        except SyntaxError as exc:
            errors.append(f"[AST] {rel} 语法错误：{exc}")
            continue
        except ValueError as exc:
            errors.append(f"[AST] {rel} 常量不是字面量：{exc}")
            continue
        except UnicodeDecodeError as exc:
            errors.append(f"[AST] {rel} 不是 UTF-8：{exc}")
            continue

        missing = [k for k in REQUIRED_CONSTANTS if not consts.get(k)]
        if missing:
            errors.append(f"[AST] {rel} 缺少常量 {', '.join(missing)}")
            continue

        data = path.read_bytes()
        on_disk[rel] = {
            "id": str(consts["__id__"]),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
    notes.append(f"插件文件 {len(plugin_files)} 个，AST 通过 {len(on_disk)} 个")

    # --- 检查 2：索引存在且结构完整 ---
    if not INDEX_PATH.is_file():
        errors.append("extera-plugins.json 不存在，先运行 python build_index.py")
        catalog: Dict[str, Any] = {}
    else:
        raw = INDEX_PATH.read_bytes()
        if len(raw) > 1024 * 1024:
            errors.append(f"索引 {len(raw)} 字节，超过 1 MiB 上限")
        try:
            catalog = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"索引不是合法 UTF-8 JSON：{exc}")
            catalog = {}

    if catalog:
        if catalog.get("schema") != 1:
            errors.append(f"顶层 schema 应为 1，实际 {catalog.get('schema')!r}")
        if not str(catalog.get("name") or "").strip():
            errors.append("顶层 name 为空")
        entries = catalog.get("plugins")
        if not isinstance(entries, list):
            errors.append("顶层 plugins 不是数组")
            entries = []

        if len(entries) != len(on_disk):
            errors.append(
                f"索引条目数 {len(entries)} ≠ 磁盘插件数 {len(on_disk)}"
                "（新增/删除插件后忘了跑 build_index.py？）"
            )

        seen_ids: set[str] = set()
        seen_files: set[str] = set()
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                errors.append(f"索引第 {idx + 1} 项不是对象")
                continue
            tag = entry.get("id") or f"#{idx + 1}"
            for key in ("id", "name", "version", "file", "sha256", "size"):
                if entry.get(key) in (None, ""):
                    errors.append(f"索引项 {tag} 缺少字段 {key}")
            if tag in seen_ids:
                errors.append(f"索引里 id 重复：{tag}")
            seen_ids.add(tag)

            rel = entry.get("file")
            if not isinstance(rel, str) or rel not in on_disk:
                errors.append(f"索引项 {tag} 指向的文件不存在：{rel!r}")
                continue
            if rel in seen_files:
                errors.append(f"索引里 file 重复：{rel}")
            seen_files.add(rel)

            actual = on_disk[rel]
            if entry.get("id") != actual["id"]:
                errors.append(
                    f"索引项 {tag} 的 id 与文件常量不符：文件里是 {actual['id']!r}"
                )
            if entry.get("sha256") != actual["sha256"]:
                errors.append(
                    f"[sha256] {rel} 不一致：索引 {str(entry.get('sha256'))[:12]} "
                    f"≠ 磁盘 {actual['sha256'][:12]}"
                )
            if entry.get("size") != actual["size"]:
                errors.append(
                    f"[size] {rel} 不一致：索引 {entry.get('size')} ≠ 磁盘 {actual['size']}"
                )

        for rel in on_disk:
            if rel not in seen_files:
                errors.append(f"磁盘上的插件没进索引：{rel}")

    # --- 汇总 ---
    for note in notes:
        print(f"  · {note}")
    if errors:
        print(f"✗ 自检失败，{len(errors)} 个问题：", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    total = sum(e["size"] for e in on_disk.values())
    print(f"✓ 自检通过：{len(on_disk)} 个插件，索引 sha256/size 全部与磁盘一致（合计 {total} 字节）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
