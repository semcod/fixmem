"""Bounded Python write-destination analysis without importing the project."""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

MAX_BRANCHES = 8
CWD = "$cwd"  # Reserved state key, never a Python identifier.
Bindings = dict[str, tuple[str, bool]]
WRITE_CALLS = {
    "open", "write_text", "write_bytes", "mkdir", "makedirs", "unlink",
    "remove", "rmtree", "rename", "replace", "touch", "truncate",
    "copy", "copyfile", "copy2", "copytree", "move",
}


def _qualified(expr: ast.AST) -> str:
    """Resolve plain dotted names only, without formatting arbitrary expressions."""
    parts = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name):
        return ""
    return ".".join([expr.id, *reversed(parts)])


def _resolve_imports(tree: ast.Module) -> None:
    """Expand unambiguous module-level standard library imports without loading them."""
    modules = {"pathlib", "os", "os.path", "shutil", "io", "builtins"}
    aliases = {}
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for item in statement.names:
                if item.asname and item.name in modules:
                    aliases[item.asname] = item.name, statement.lineno
        elif isinstance(statement, ast.ImportFrom) and not statement.level and statement.module in modules:
            for item in statement.names:
                if item.name != "*":
                    aliases[item.asname or item.name] = statement.module + "." + item.name, statement.lineno
    if not aliases:
        return
    bound = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            bound[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound[node.id] += 1
        elif isinstance(node, ast.arg):
            bound[node.arg] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound[node.name] += 1
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar, ast.MatchMapping)):
            bound[node.rest if isinstance(node, ast.MatchMapping) else node.name] += 1

    class Expand(ast.NodeTransformer):
        def visit_Name(self, node):
            if node.id not in aliases or bound[node.id] != 1 or not isinstance(node.ctx, ast.Load):
                return node
            name, line = aliases[node.id]
            if node.lineno < line:
                return node
            base, *parts = name.split(".")
            expanded = ast.Name(id=base, ctx=ast.Load())
            for part in parts:
                expanded = ast.Attribute(value=expanded, attr=part, ctx=ast.Load())
            return ast.copy_location(expanded, node)

    Expand().visit(tree)


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _literal(node, bindings):
    """Fold simple literal expressions without importing code or reading the environment."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if len(node.value) <= 4096 else None
    if isinstance(node, ast.Name):
        return bindings.get(node.id, (None, False))[0]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for item in node.values:
            if isinstance(item, ast.FormattedValue):
                if item.conversion != -1 or item.format_spec is not None:
                    return None
                item = item.value
            part = _literal(item, bindings)
            if part is None:
                return None
            parts.append(part)
        return "".join(parts) if sum(map(len, parts)) <= 4096 else None
    if isinstance(node, ast.Call) and _qualified(node.func) in {"os.getenv", "os.environ.get"}:
        # A literal fallback is conditional. Never query the host environment.
        default = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
        return _literal(node.args[1] if len(node.args) == 2 else default, bindings)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left, right = _literal(node.left, bindings), _literal(node.right, bindings)
        if left is not None and right is not None and len(left) + len(right) < 4096:
            return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Call) and _call_name(node) in {"Path", "PurePath", "joinpath", "join"}:
        args = node.args
        if (_call_name(node) in {"Path", "PurePath"}
                and _qualified(node.func) not in {"Path", "PurePath", "pathlib.Path", "pathlib.PurePath"}):
            return None
        if _call_name(node) == "joinpath" and isinstance(node.func, ast.Attribute):
            args = [node.func.value, *args]
        if _call_name(node) == "join" and _qualified(node.func) != "os.path.join":
            return None
        if len(args) > 128:
            return None
        parts = [_literal(arg, bindings) for arg in args]
        if parts and all(parts) and sum(map(len, parts)) <= 4096:
            return str(Path(*parts))
    return None


def _destination(node, bindings):
    name = _call_name(node)
    if name not in WRITE_CALLS:
        return None
    receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
    path = _literal(receiver, bindings)
    keywords = {kw.arg: kw.value for kw in node.keywords}
    if any(key in keywords for key in ("dir_fd", "dst_dir_fd", "opener", None)):
        return None
    if name == "open" and receiver is not None and _qualified(receiver) == "os":
        flags = keywords.get("flags", node.args[1] if len(node.args) > 1 else None)
        if flags is None or not any(
            isinstance(child, ast.Attribute) and _qualified(child.value) == "os"
            and child.attr in {"O_WRONLY", "O_RDWR", "O_APPEND", "O_CREAT", "O_TRUNC"}
            for child in ast.walk(flags)
        ):
            return None
    elif name == "open":
        offset = 0 if path is not None else 1
        mode = keywords.get("mode", node.args[offset] if len(node.args) > offset else None)
        mode = _literal(mode, bindings) or ""
        if not re.fullmatch(r"[rwaxbt+]{1,4}", mode) or not any(flag in mode for flag in "wax+"):
            return None
    if name in {"copy", "copyfile", "copy2", "copytree", "move"}:
        if receiver is not None and _qualified(receiver) != "shutil":
            return None
        offset = 1
        target = keywords.get("dst")
    elif name in {"replace", "rename"}:
        # str.replace and Path.replace have unrelated argument conventions.
        if path is None and receiver is not None and _qualified(receiver) != "os":
            return None
        if path is not None and len(node.args) > 1:
            return None
        offset = 0 if path is not None else 1
        target = keywords.get("dst", keywords.get("target"))
    elif path is not None:
        return receiver
    elif name in {"write_bytes", "write_text", "touch"}:
        return None
    else:
        if receiver is not None and _qualified(receiver) not in {"os", "shutil", "io", "builtins"}:
            return None
        offset = 0
        target = keywords.get("file", keywords.get("path", keywords.get("name")))
    return node.args[offset] if len(node.args) > offset else target


def _uses_default(expr: ast.AST, bindings: Bindings) -> bool:
    return any((isinstance(item, ast.Name) and bindings.get(item.id, (None, False))[1]) or
               (isinstance(item, ast.Call) and _qualified(item.func) in {"os.getenv", "os.environ.get"})
               for item in ast.walk(expr))


def _merge(states: list[Bindings]) -> list[Bindings]:
    """Never cross-product independently assigned names from different branches."""
    unique = []
    for state in states:
        if state not in unique:
            unique.append(state)
    if len(unique) <= MAX_BRANCHES:
        return unique
    return [{name: value for name, value in unique[0].items()
             if all(other.get(name) == value for other in unique[1:])}]


def _bound_names(tree: ast.AST):
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            yield node.id, node.lineno
        elif isinstance(node, (ast.arg, ast.alias)):
            name = node.arg if isinstance(node, ast.arg) else node.asname or node.name.split(".")[0]
            yield name, node.lineno
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name, node.lineno
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            yield node.name, node.lineno
        elif isinstance(node, ast.MatchMapping) and node.rest:
            yield node.rest, node.lineno
        if node is not tree and isinstance(node, (
                ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _last_stores(tree):
    result = {}
    for name, line in _bound_names(tree):
        result[name] = max(line, result.get(name, 0))
    return result


class _EnoughFindings(Exception):
    pass


class _Visitor(ast.NodeVisitor):
    def __init__(self, tree, record, checkpoint):
        self.states: list[Bindings] = [{CWD: (".", False)}]
        self.record = record
        self.checkpoint = checkpoint
        self.nodes = 0
        self.guarded = 0
        self.last_store = _last_stores(tree)

    def visit(self, node):
        if self.checkpoint is not None:
            self.nodes += 1
            if self.nodes % 512 == 0:
                self.checkpoint()
        return super().visit(node)

    def _block(self, statements):
        for statement in statements:
            if not self.states:
                break
            self.visit(statement)

    def _forget(self, name):
        for state in self.states:
            state.pop(name, None)

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self._forget(node.id)

    def visit_alias(self, node):
        self._forget(node.asname or node.name.split(".")[0])

    def visit_Assign(self, node):
        if isinstance(node.value, ast.IfExp):
            value = node.value
            self.visit_If(ast.If(test=value.test, body=[ast.Assign(targets=node.targets, value=value.body)],
                                 orelse=[ast.Assign(targets=node.targets, value=value.orelse)]))
            return
        self.visit(node.value)
        for target in node.targets:
            if not isinstance(target, ast.Name):
                self.visit(target)
                continue
            for state in self.states:
                value = _literal(node.value, state)
                if value is None:
                    state.pop(target.id, None)
                else:
                    state[target.id] = value, _uses_default(node.value, state)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit_Assign(ast.Assign(targets=[node.target], value=node.value))

    visit_NamedExpr = visit_AnnAssign

    def visit_AugAssign(self, node):
        if isinstance(node.target, ast.Name) and isinstance(node.op, (ast.Div, ast.Add)):
            value = ast.BinOp(left=ast.Name(id=node.target.id, ctx=ast.Load()), op=node.op, right=node.value)
            self.visit_Assign(ast.Assign(targets=[node.target], value=value))
        else:
            self.generic_visit(node)

    def visit_If(self, node):
        self.visit(node.test)
        if isinstance(node.test, ast.Constant):
            self._block(node.body if node.test.value else node.orelse)
            return
        initial = self.states
        self.guarded += 1
        self.states = [state.copy() for state in initial]
        self._block(node.body)
        taken = self.states
        self.states = initial
        self._block(node.orelse)
        self.states = _merge(taken + self.states)
        self.guarded -= 1

    def visit_IfExp(self, node):
        self.visit_If(ast.If(test=node.test, body=[node.body], orelse=[node.orelse]))

    def visit_BoolOp(self, node):
        original_depth = self.guarded
        exits = []
        for i, expr in enumerate(node.values):
            self.visit(expr)
            if i == len(node.values) - 1:
                break
            if isinstance(expr, ast.Constant):
                if bool(expr.value) == isinstance(node.op, ast.Or):
                    break
            else:
                exits = _merge(exits + [state.copy() for state in self.states])
                self.guarded += 1
        self.guarded = original_depth
        self.states = _merge(exits + self.states)

    def visit_Return(self, node):
        self.generic_visit(node)
        self.states = []

    visit_Raise = visit_Return
    visit_Break = visit_Return
    visit_Continue = visit_Return

    def visit_FunctionDef(self, node):
        # A local, parameter or subsequently reassigned global cannot safely
        # inherit a value from the environment at the point of definition.
        parent = self.states
        local = _last_stores(node)
        self.states = [{name: value for name, value in state.items()
                        if name not in local and self.last_store.get(name, 0) < node.lineno}
                       for state in parent]
        previous_stores, self.last_store = self.last_store, local
        if isinstance(node, ast.Lambda):
            self.visit(node.body)
        else:
            self._block(node.body)
        self.states = parent
        self.last_store = previous_stores
        if not isinstance(node, ast.Lambda):
            self._forget(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def _uncertain(self, node, blocks):
        # Loops, exceptions and pattern matching can skip or repeat stores.
        # Only count writes we can resolve independently within each arm.
        for name, _ in _bound_names(node):
            self._forget(name)
        if any(isinstance(expr, ast.Call) and _qualified(expr.func) in {"os.chdir", "os.fchdir"}
               for expr in ast.walk(node)):
            self._forget(CWD)
        initial = self.states
        self.guarded += 1
        for block in blocks:
            self.states = [state.copy() for state in initial]
            self._block(block)
        self.states = initial
        self.guarded -= 1

    def visit_For(self, node):
        self.visit(node.iter)
        self._uncertain(node, (node.body, node.orelse))

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self.visit(node.test)
        if isinstance(node.test, ast.Constant) and not node.test.value:
            self._block(node.orelse)
            return
        self._uncertain(node, (node.body, node.orelse))

    def visit_Try(self, node):
        self._uncertain(node, [node.body, *(arm.body for arm in node.handlers), node.orelse])
        self._block(node.finalbody)

    visit_TryStar = visit_Try

    def visit_Match(self, node):
        self.visit(node.subject)
        self._uncertain(node, (arm.body for arm in node.cases))

    def visit_ListComp(self, node):
        parent = self.states
        self.states = [state.copy() for state in parent]
        self.guarded += 1
        for generator in node.generators:
            self.visit(generator)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self.guarded -= 1
        self.states = parent

    visit_DictComp = visit_ListComp
    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_Call(self, node):
        function = _qualified(node.func)
        if function in {"os.chdir", "os.fchdir"}:
            self.generic_visit(node)
            for state in self.states:
                target = node.args[0] if node.args else None
                directory = _literal(target, state)
                if function == "os.chdir" and directory and CWD in state:
                    cwd, default = state[CWD]
                    state[CWD] = str(Path(cwd) / directory), default or _uses_default(target, state)
                else:
                    state.pop(CWD, None)
            return
        destinations = {}
        unknown = False
        for state in self.states:
            expr = _destination(node, state)
            value = _literal(expr, state)
            if value and CWD in state:
                cwd, default = state[CWD]
                value = str(Path(cwd) / value)
                destinations[value] = destinations.get(value, False) or default or _uses_default(expr, state)
            else:
                unknown = True
        conditional = bool(self.guarded or unknown or len(destinations) > 1)
        for value, uses_default in destinations.items():
            if not self.record(node.lineno, _call_name(node), value, uses_default, conditional):
                raise _EnoughFindings
        self.generic_visit(node)


def inspect(relative: str, text: str, record: Callable[[int, str, str, bool, bool], bool],
            *, checkpoint: Callable[[], None] | None = None) -> None:
    try:
        tree = ast.parse(text, filename=relative)
        if checkpoint is not None:
            checkpoint()
        _resolve_imports(tree)
        _Visitor(tree, record, checkpoint).visit(tree)
    except _EnoughFindings:
        pass


def _worker(output_limit: int, headroom: int) -> int:
    """Read one UTF-8 source on stdin. The project is never imported or executed."""
    import json
    import os
    import resource
    import sys
    import time

    # The interpreter maps shared libraries before the first source byte is
    # read. Limit subsequent address-space growth using its actual footprint.
    # Reserve one quarter of the remaining budget for the parent and buffers.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with open("/proc/self/statm", "rb") as stream:
        virtual, resident = map(int, stream.read().split()[:2])
    page_size = os.sysconf("SC_PAGE_SIZE")
    allowance = headroom * 3 // 4 - resident * page_size
    if allowance < 2 << 20:
        return 80
    ceiling = virtual * page_size + allowance
    for existing in resource.getrlimit(resource.RLIMIT_AS):
        if existing >= 0:
            ceiling = min(ceiling, existing)
    resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))

    def send(*row):
        nonlocal output_limit
        encoded = json.dumps(row, separators=(",", ":")).encode("ascii") + b"\n"
        output_limit -= len(encoded)
        if output_limit < 0:
            raise MemoryError
        sys.stdout.buffer.write(encoded)
        return True

    try:
        inspect("<source>", sys.stdin.buffer.read().decode("utf-8"), send)
        send("done", time.process_time())
    except MemoryError:
        return 80
    except (SyntaxError, RecursionError, ValueError, OverflowError):
        return 2
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_worker(int(sys.argv[1]), int(sys.argv[2])))
