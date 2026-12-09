"""源码树 Wiki 生成器 —— 把代码库变成 AI 能读懂的结构化上下文。

目的（对应用户需求第 3 条）：
  把本项目 + 声明为依赖的开源项目源码，扫成一份「代码树 wiki」：
    · 有哪些模块、每个模块公开什么函数/类
    · 函数签名、参数、返回、文档字符串
    · 模块之间的依赖关系（谁 import 谁）
  再把这份 wiki 喂给 AI，作为「生成测试代码」的输入上下文。

硬边界：
  · 本模块只读源码，从不写任何真值文件（frozen / knowledge / expected / issues）
  · 产物只写 wiki/code_tree.{json,md}，和 reports/ai_tests/ 下的草稿
  · AI 生成的测试代码是**草稿**，必须落盘为独立文件、标注待人工审核，
    不能直接进 tests/test_all.py 或覆盖任何既有测试

为什么不让 AI 直接读整棵源码树：
  · 上下文太大，免费 API 的 token 限制扛不住
  · 噪声多，AI 容易被无关代码带偏
  · wiki 是确定性脚本抽出来的，稳定、可复现、可 diff
"""
from __future__ import annotations

import ast
import json
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# 生成的产物目录（相对 ROOT）。不进真值路径。
WIKI_DIR = ROOT / "wiki"

# 扫描时跳过的目录：构建产物、缓存、第三方依赖、报告、web 构建目录。
SKIP_DIRS = {
    "__pycache__", ".git", "node_modules", ".venv", "venv",
    "build", "build_web", "build_esp_fixed", "build_esp_defect",
    "build_good", "build_defect", "reports", "reports_web",
    "wiki", ".pytest_cache", "datasheets",
}
# 只记录这些源码类型的结构；其余文件只记路径和行数。
SOURCE_SUFFIXES = {".py"}


def _skip(path: Path, root: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return True
    return any(part in SKIP_DIRS for part in rel.parts)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _doc(node: ast.AST) -> str:
    return (ast.get_docstring(node) or "").strip()


def _ann(arg: ast.arg, default: ast.expr | None = None) -> str:
    """渲染单个参数：名字: 类型 = 默认值。

    参数类型必须带上——AI 生成测试时最容易犯的错就是照着函数名瞎猜参数类型
    （例如把 Observation 对象当成 dict 传），签名里没有注解就只能靠猜。
    """
    text = arg.arg
    if arg.annotation is not None:
        try:
            text += ": " + ast.unparse(arg.annotation)
        except Exception:  # noqa: BLE001
            pass
    if default is not None:
        try:
            text += " = " + ast.unparse(default)
        except Exception:  # noqa: BLE001
            text += " = ..."
    return text


def _arg_sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    a = fn.args
    # defaults 对齐到 args 尾部
    pos = list(a.posonlyargs) + list(a.args)
    defaults: list[ast.expr | None] = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    parts: list[str] = []
    for arg, dflt in zip(pos, defaults):
        parts.append(_ann(arg, dflt))
    if a.vararg:
        parts.append("*" + _ann(a.vararg))
    elif a.kwonlyargs:
        parts.append("*")
    for arg, dflt in zip(a.kwonlyargs, a.kw_defaults):
        parts.append(_ann(arg, dflt))
    if a.kwarg:
        parts.append("**" + _ann(a.kwarg))
    return ", ".join(parts)


def _returns(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    ann = fn.returns
    if ann is None:
        return ""
    try:
        return ast.unparse(ann)
    except Exception:  # noqa: BLE001 - 老版本 ast 可能没有 unparse
        return str(type(ann).__name__)


def _imports(tree: ast.Module) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(node.module)
    return sorted(set(out))


def parse_py_module(path: Path, root: Path) -> dict[str, Any]:
    """用 ast 解析一个 Python 文件，抽出公开 API。解析失败不阻断，标记 error。"""
    rel = str(path.relative_to(root)).replace("\\", "/")
    try:
        tree = ast.parse(_read_text(path), filename=str(path))
    except (SyntaxError, ValueError) as exc:
        return {"path": rel, "error": f"AST 解析失败: {exc}"}

    functions: list[dict[str, Any]] = []
    classes: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_") and node.name != "__init__":
                continue
            functions.append({
                "name": node.name,
                "signature": f"({_arg_sig(node)}) -> {_returns(node)}".strip(),
                "doc": _doc(node)[:400],
                "line": node.lineno,
            })
        elif isinstance(node, ast.ClassDef):
            methods = []
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if m.name.startswith("_") and m.name != "__init__":
                        continue
                    methods.append({
                        "name": m.name,
                        "signature": f"({_arg_sig(m)}) -> {_returns(m)}".strip(),
                        "doc": _doc(m)[:300],
                        "line": m.lineno,
                    })
            classes.append({
                "name": node.name,
                "doc": _doc(node)[:400],
                "line": node.lineno,
                "methods": methods,
            })

    return {
        "path": rel,
        "module_doc": _doc(tree)[:600],
        "functions": functions,
        "classes": classes,
        "imports": _imports(tree),
        "lines": len(_read_text(path).splitlines()),
    }


def scan_tree(root: Path, label: str | None = None) -> dict[str, Any]:
    """扫描一棵源码树，返回结构化 wiki 数据。"""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"源码目录不存在: {root}")
    modules: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or _skip(path, root):
            continue
        if path.suffix.lower() in SOURCE_SUFFIXES:
            modules.append(parse_py_module(path, root))
        else:
            rel = str(path.relative_to(root)).replace("\\", "/")
            try:
                line_count = len(_read_text(path).splitlines())
            except OSError:
                line_count = 0
            files.append({"path": rel, "lines": line_count})

    # 依赖图：本项目内部 import 关系（只保留指向本树模块的边）
    module_paths = {m["path"].replace(".py", "").replace("/", ".") for m in modules}
    deps: dict[str, list[str]] = {}
    for m in modules:
        edges = []
        for imp in m.get("imports", []):
            for mp in module_paths:
                if imp == mp or imp.startswith(mp + "."):
                    edges.append(mp)
        if edges:
            deps[m["path"]] = sorted(set(edges))

    return {
        "label": label or root.name,
        "root": str(root),
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "module_count": len(modules),
        "file_count": len(files),
        "modules": modules,
        "files": files,
        "internal_deps": deps,
    }


def render_md(trees: list[dict[str, Any]], source_label: str) -> str:
    """把 wiki 数据渲染成给 AI 看 Markdown（紧凑，控制 token）。"""
    L = [
        "# 源码树 Wiki（AI 上下文，自动生成）",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 来源：{source_label}",
        "- 说明：本文件由 `pincontract.wiki` 用 AST 确定性抽取，**不含真值**。",
        "  它是 AI 生成测试代码的上下文，不是判定依据。",
        "",
    ]
    for t in trees:
        L += [f"## 项目：{t['label']}", "", f"- 根目录：`{t['root']}`",
              f"- Python 模块：{t['module_count']}　其他文件：{t['file_count']}", ""]
        for m in t["modules"]:
            L.append(f"### `{m['path']}`")
            L.append("")
            if m.get("error"):
                L.append(f"> {m['error']}")
                L.append("")
                continue
            if m.get("module_doc"):
                L.append(m["module_doc"].split("\n")[0])
                L.append("")
            for fn in m["functions"]:
                L.append(f"- `def {fn['name']}{fn['signature']}` — L{fn['line']}")
                if fn["doc"]:
                    L.append(f"    {fn['doc'].split(chr(10))[0]}")
            for cls in m["classes"]:
                L.append(f"- `class {cls['name']}` — L{cls['line']}")
                if cls["doc"]:
                    L.append(f"    {cls['doc'].split(chr(10))[0]}")
                for meth in cls["methods"]:
                    L.append(f"    - `.{meth['name']}{meth['signature']}` — L{meth['line']}")
            L.append("")
        if t.get("internal_deps"):
            L.append("**内部依赖（import）：**")
            L.append("")
            for src, dests in sorted(t["internal_deps"].items()):
                L.append(f"- `{src}` → {', '.join('`' + d + '`' for d in dests)}")
            L.append("")
    return "\n".join(L) + "\n"


def build_wiki(
    roots: list[Path],
    out_dir: Path | None = None,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """扫描多个源码树，写 wiki/code_tree.json 与 wiki/code_tree.md。"""
    out_dir = Path(out_dir) if out_dir else WIKI_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    trees = []
    for i, root in enumerate(roots):
        label = labels[i] if labels and i < len(labels) else None
        trees.append(scan_tree(Path(root), label))

    label_text = " + ".join(t["label"] for t in trees)
    data = {
        "schema": "pincontract.wiki/1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_label": label_text,
        "trees": trees,
    }
    jpath = out_dir / "code_tree.json"
    mpath = out_dir / "code_tree.md"
    jpath.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    mpath.write_text(render_md(trees, label_text), encoding="utf-8")
    return {
        "json": jpath,
        "md": mpath,
        "trees": trees,
        "module_count": sum(t["module_count"] for t in trees),
    }


def context_for_ai(out_dir: Path | None = None, max_chars: int = 14000) -> str:
    """给 AI 生成测试代码用的紧凑上下文。优先用已生成的 wiki。"""
    out_dir = Path(out_dir) if out_dir else WIKI_DIR
    mdpath = out_dir / "code_tree.md"
    if not mdpath.is_file():
        return ""
    text = mdpath.read_text(encoding="utf-8")
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n\n…（wiki 已截断，完整版见 wiki/code_tree.md）\n"
