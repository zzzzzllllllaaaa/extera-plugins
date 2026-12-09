# -*- coding: utf-8 -*-
"""生成 exteraGram 插件仓库索引 extera-plugins.json。

用法：
    python build_index.py            # 扫描 plugins/**/*.plugin 并写索引
    python build_index.py --check    # 只校验，不写盘（等价于 check_repo.py）

索引格式（官方 Git 仓库规范）：
    顶层  schema=1 / name / plugins[]
    每项  id / name / version / file / sha256 / size
          + description / author / category（取自插件文件里的常量）

元数据来源：对 .plugin 做 ast.parse，只读顶层赋值常量，
不 import、不执行插件代码（插件里 import 的是 app 内的 SDK 模块，机器上跑不起来）。
sha256 与 size 一律现场从磁盘字节算，绝不手写。
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

# Windows 控制台默认 GBK，print 中文/勾号会 UnicodeEncodeError —— 显式切 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

REPO_ROOT = Path(__file__).resolve().parent
PLUGINS_DIR = REPO_ROOT / "plugins"
INDEX_PATH = REPO_ROOT / "extera-plugins.json"

# 仓库展示名（中文）
REPO_NAME = "猪网插件集"
REPO_DESCRIPTION = "自用 exteraGram 插件集：中文说明、无第三方依赖、源码直读。"

# 插件文件里必须存在的常量
REQUIRED_CONSTANTS = ("__id__", "__name__", "__version__")

# 只读取这些顶层常量（其余常量如 DEFAULT_RULES 不关心）
WANTED_CONSTANTS = (
    "__id__",
    "__name__",
    "__description__",
    "__author__",
    "__version__",
    "__icon__",
    "__app_version__",
    "__sdk_version__",
    "__requirements__",
    "__category__",
)


def extract_constants(path: Path) -> Dict[str, Any]:
    """ast 解析插件文件，返回顶层赋值里以 __ 开头的字符串/列表常量。"""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    found: Dict[str, Any] = {}
    for node in tree.body:
        targets: List[ast.expr] = []
        value: ast.expr | None = None

        if isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value

        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            name = target.id
            if name not in WANTED_CONSTANTS:
                continue
            try:
                found[name] = ast.literal_eval(value)
            except (ValueError, TypeError, SyntaxError) as exc:
                raise ValueError(
                    f"{path}: 常量 {name} 不是可静态求值的字面量（{exc}）"
                ) from exc

    return found


def sha256_of(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def discover_plugins() -> List[Path]:
    if not PLUGINS_DIR.is_dir():
        raise SystemExit(f"找不到插件目录：{PLUGINS_DIR}")
    return sorted(PLUGINS_DIR.rglob("*.plugin"))


def build_catalog() -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    problems: List[str] = []

    for path in discover_plugins():
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            consts = extract_constants(path)
        except (SyntaxError, ValueError) as exc:
            problems.append(f"{rel}: 解析失败 —— {exc}")
            continue

        missing = [k for k in REQUIRED_CONSTANTS if not consts.get(k)]
        if missing:
            problems.append(f"{rel}: 缺少必需常量 {', '.join(missing)}")
            continue

        digest, size = sha256_of(path)
        entry: Dict[str, Any] = {
            "id": str(consts["__id__"]),
            "name": str(consts["__name__"]),
            "version": str(consts["__version__"]),
            "file": rel,
            "sha256": digest,
            "size": size,
        }
        if consts.get("__description__"):
            entry["description"] = str(consts["__description__"]).strip()
        if consts.get("__author__"):
            entry["author"] = str(consts["__author__"])
        category = consts.get("__category__")
        if isinstance(category, (list, tuple)) and category:
            entry["category"] = [str(c) for c in category]
        entries.append(entry)

    if problems:
        raise SystemExit("插件有问题，索引未生成：\n  " + "\n  ".join(problems))

    if not entries:
        raise SystemExit(f"{PLUGINS_DIR} 下没有找到任何 .plugin 文件")

    ids = [e["id"] for e in entries]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise SystemExit(f"插件 id 重复：{', '.join(dup)}")

    return {
        "schema": 1,
        "name": REPO_NAME,
        "description": REPO_DESCRIPTION,
        "plugins": entries,
    }


def dump_index(catalog: Dict[str, Any]) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def write_index(catalog: Dict[str, Any]) -> None:
    # 显式 newline="\n"：Windows 上 write_text/text 模式默认会把 \n 翻成 \r\n，
    # 那样工作区字节与 git blob 不一致（sha256 是按字节算的，差一个 CR 就废）。
    with INDEX_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(dump_index(catalog))


def main(argv: List[str]) -> int:
    check_only = "--check" in argv

    catalog = build_catalog()
    expected = dump_index(catalog)
    if len(expected.encode("utf-8")) > 1024 * 1024:
        raise SystemExit("索引超过 1 MiB 上限")

    if check_only:
        if not INDEX_PATH.is_file():
            print("✗ 索引不存在，请先运行 python build_index.py", file=sys.stderr)
            return 1
        current = INDEX_PATH.read_text(encoding="utf-8")  # 通用换行，CRLF 也能对
        if current != expected:
            print("✗ extera-plugins.json 已过期，请重新运行 python build_index.py", file=sys.stderr)
            return 1
        print(f"✓ 索引与磁盘一致（{len(catalog['plugins'])} 个插件）")
        return 0

    write_index(catalog)
    print(f"✓ 已生成 {INDEX_PATH.name}：{len(catalog['plugins'])} 个插件")
    for entry in catalog["plugins"]:
        print(
            f"  - {entry['id']:<14} {entry['name']:<12} v{entry['version']:<8}"
            f" {entry['size']:>7} B  {entry['sha256'][:12]}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
