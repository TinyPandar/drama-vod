#!/usr/bin/env python3
"""核对一个格式化提交只动了排版：比较两个提交之间改过的 .java / .py 文件。

- .java：去掉所有空白、import 行排序之后，两边内容必须一样（排版器只会改空白和 import 顺序）。
- .py：两边语法树必须一样；docstring 按 inspect.cleandoc 规整缩进、去掉行尾空白后再比
  （ruff format 会规整 docstring 的缩进）。注释不在语法树里，靠 ruff format 本身的保证。
- --allow-import-changes：给「ruff check --fix」这类只改 import 的提交用。语法树里去掉 import 语句再比，
  另外列出被删掉 / 新增的导入名，人工确认。

用法：python3 scripts/check_format_only.py <base> <head> [--allow-import-changes]
全部一致返回 0；有不一致的文件返回 1；新增 / 删除文件或无法解析也算不一致。
"""

import argparse
import ast
import inspect
import re
import shutil  # 反向验证门禁用，随后撤销：ruff check 应报 F401
import subprocess
import sys


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def changed_files(base, head):
    out = git("diff", "--name-status", "--no-renames", base, head, "--", "*.java", "*.py").decode()
    return [line.split("\t", 1) for line in out.splitlines() if line]


def java_key(text):
    imports, body = [], []
    for line in text.splitlines():
        (imports if re.match(r"\s*import\s", line) else body).append(re.sub(r"\s+", "", line))
    return sorted(imports), "".join(body)


class _Normalize(ast.NodeTransformer):
    def __init__(self, drop_imports):
        self.drop_imports = drop_imports
        self.imports = []

    def generic_visit(self, node):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                cleaned = "\n".join(line.rstrip() for line in inspect.cleandoc(value.value).splitlines())
                body[0].value = ast.Constant(cleaned.strip())
        return super().generic_visit(node)

    def visit_Import(self, node):
        if not self.drop_imports:
            return node
        self.imports += [(None, a.name, a.asname) for a in node.names]
        return None

    def visit_ImportFrom(self, node):
        if not self.drop_imports:
            return node
        self.imports += [(node.module, a.name, a.asname) for a in node.names]
        return None


def python_key(text, drop_imports):
    norm = _Normalize(drop_imports)
    tree = norm.visit(ast.parse(text))
    return ast.dump(tree, include_attributes=False), sorted(norm.imports, key=str)


def describe_imports(items):
    return ", ".join(
        f"{module + '.' if module else ''}{name}{' as ' + alias if alias else ''}" for module, name, alias in items
    )


def compare(path, old, new, allow_import_changes):
    """返回 (是否只有排版变化, 附加说明)。"""
    if path.endswith(".java"):
        return java_key(old) == java_key(new), ""
    old_tree, old_imports = python_key(old, allow_import_changes)
    new_tree, new_imports = python_key(new, allow_import_changes)
    removed = [i for i in old_imports if i not in new_imports]
    added = [i for i in new_imports if i not in old_imports]
    note = ""
    if removed or added:
        note = f"  删掉的导入：[{describe_imports(removed)}]  新增的导入：[{describe_imports(added)}]"
    return old_tree == new_tree, note


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("head")
    ap.add_argument("--allow-import-changes", action="store_true")
    args = ap.parse_args()
    files = changed_files(args.base, args.head)
    bad = 0
    for status, path in files:
        if status != "M":
            print(f"DIFF  {path}: 文件被新增或删除（{status}）")
            bad += 1
            continue
        old = git("show", f"{args.base}:{path}").decode("utf-8")
        new = git("show", f"{args.head}:{path}").decode("utf-8")
        try:
            same, note = compare(path, old, new, args.allow_import_changes)
        except SyntaxError as e:
            print(f"DIFF  {path}: 无法解析：{e}")
            bad += 1
            continue
        print(f"{'same' if same else 'DIFF'}  {path}{note}")
        bad += 0 if same else 1
    print(f"{len(files)} 个文件，{len(files) - bad} 个只有排版变化，{bad} 个不一致")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
