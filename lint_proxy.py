# -*- coding: utf-8 -*-
"""硬 lint：禁止「继承代理类」——这一类写法会在插件导入期直接崩掉整个插件。

为什么必须挡在仓库里（不是风格洁癖）：
    exteraGram 的 Python 插件跑在 Chaquopy 上。Chaquopy 的代理类在
    `product/runtime/src/main/python/java/proxy.pxi` 里这样造：

        class ProxyClass(JavaClass):
            def __new__(metacls, cls_name, bases, cls_dict):
                if cls_name == PROXY_BASE_NAME:          # PROXY_BASE_NAME = "_chaquopy_proxy"
                    return type.__new__(metacls, cls_name, bases, cls_dict)
                if not (bases and bases[0].__name__ == PROXY_BASE_NAME):
                    raise TypeError(f"{metacls.proxy_func} must be used first in class bases")

    也就是说：`dynamic_proxy(Iface)` 生成的是一个**名叫 `_chaquopy_proxy` 的基类**；
    而 "SDK 里已经写好、名字叫 NotificationCenterDelegate 的那个类" 是它的**子类**，
    别人的类再去继承它，bases[0].__name__ 就不是 `_chaquopy_proxy` 了 → 导入期
    `TypeError: dynamic_proxy must be used first in class bases`，插件页红字、插件压根不加载。

规则（任一命中 → 退出码 1）：
  1. ClassDef 的任一基类是本文件里「用 dynamic_proxy(...)/static_proxy(...) 造出来的代理类」
     （含 `Base = dynamic_proxy(...)` 这种先赋给名字的写法）；
  2. ClassDef 的任一基类是 SDK 的已知代理类（含 import 别名、模块属性形式）；
  3. 一个类里 dynamic_proxy(...)/static_proxy(...) 出现在 bases[0] 之外的任何位置
     （同样会以 bases[0] 不是 `_chaquopy_proxy` 失败）。

用法：
    python lint_proxy.py                # 扫 plugins/**/*.plugin（默认）
    python lint_proxy.py a.plugin b.plugin
退出码：0 干净；1 有违规；2 参数/IO 错。

纯标准库、只做静态 ast 分析，不执行插件代码。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

REPO_ROOT = Path(__file__).resolve().parent
PLUGINS_DIR = REPO_ROOT / "plugins"

PROXY_FACTORIES = {"dynamic_proxy", "static_proxy"}

# SDK 里已知的「代理类」：它们自己是 dynamic_proxy(...) 的子类，禁止再被继承。
# 出处：client_utils.py:148 RequestCallback · client_utils.py:731 NotificationCenterDelegate
#       android_utils.py:40 OnClickListener · android_utils.py:52 OnLongClickListener
SDK_PROXY_CLASSES = {
    "NotificationCenterDelegate",
    "RequestCallback",
    "OnClickListener",
    "OnLongClickListener",
}


def _is_proxy_call(node: ast.AST) -> bool:
    """是不是 dynamic_proxy(...) / static_proxy(...)（含 java.dynamic_proxy(...)）。"""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in PROXY_FACTORIES
    if isinstance(func, ast.Attribute):
        return func.attr in PROXY_FACTORIES
    return False


def _base_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ast.unparse(node)


def collect_proxy_names(tree: ast.Module) -> Tuple[Set[str], Dict[str, str]]:
    """返回 (本文件内的代理类名集合, import 别名 → 规范名)。"""
    local: Set[str] = set()
    aliases: Dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in SDK_PROXY_CLASSES:
                    aliases[alias.asname or alias.name] = alias.name

    for node in tree.body:
        # Base = dynamic_proxy(...) —— 先赋给名字再拿来当基类，同样算代理类
        if isinstance(node, ast.Assign) and _is_proxy_call(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    local.add(target.id)

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.bases and _is_proxy_call(node.bases[0]):
            local.add(node.name)

    return local, aliases


def check_tree(tree: ast.Module, rel: str) -> List[str]:
    problems: List[str] = []
    local_proxies, aliases = collect_proxy_names(tree)

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for index, base in enumerate(node.bases):
            base_repr = ast.unparse(base)
            name = _base_name(base)

            if _is_proxy_call(base):
                if index != 0:
                    problems.append(
                        f"{rel}:{node.lineno} 类 {node.name} 违规基类 {base_repr}"
                        "（dynamic_proxy/static_proxy 必须放在 bases[0]，否则 bases[0] 不是 _chaquopy_proxy）"
                    )
                continue

            if name in local_proxies:
                problems.append(
                    f"{rel}:{node.lineno} 类 {node.name} 违规基类 {base_repr}"
                    f"（本文件里的代理类 {name} 不能再被继承）"
                )
                continue

            canonical = aliases.get(name) or (name if name in SDK_PROXY_CLASSES else None)
            if canonical:
                problems.append(
                    f"{rel}:{node.lineno} 类 {node.name} 违规基类 {base_repr}"
                    f"（SDK 代理类 {canonical} 禁止继承：请直接写 "
                    f"dynamic_proxy(<对应 Java 接口>)）"
                )

    return problems


def check_file(path: Path) -> List[str]:
    rel = path.name
    try:
        rel = path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        pass
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"{rel} 读取失败：{exc}"]
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [f"{rel}:{exc.lineno} 语法错误：{exc.msg}"]
    return check_tree(tree, rel)


def main(argv: List[str]) -> int:
    if argv:
        paths = [Path(a) for a in argv]
    else:
        if not PLUGINS_DIR.is_dir():
            print(f"找不到插件目录：{PLUGINS_DIR}", file=sys.stderr)
            return 2
        paths = sorted(PLUGINS_DIR.rglob("*.plugin"))

    if not paths:
        print("没有可检查的文件", file=sys.stderr)
        return 2

    problems: List[str] = []
    for path in paths:
        if not path.is_file():
            print(f"不是文件：{path}", file=sys.stderr)
            return 2
        problems.extend(check_file(path))

    if problems:
        for line in problems:
            print(f"✗ {line}")
        print(f"✗ lint_proxy：{len(paths)} 个文件里有 {len(problems)} 处「继承代理类」写法，导入期必崩")
        return 1

    print(f"✓ lint_proxy 通过：{len(paths)} 个文件，没有继承代理类、没有把代理基类放到 bases[0] 之外")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
