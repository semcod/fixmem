"""Small, non-evaluating recognizers for literal script destinations."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import PurePosixPath

_NAME = re.compile(r"[A-Za-z_]\w*")
_VAR = re.compile(r"\$(?:\{([a-zA-Z_]\w*)\}|([a-zA-Z_]\w*))")
_JS_TOKEN = re.compile(
    r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60|//.*|/\*|\*/|[\w$]+|[^\s])'''
)
_JS_OPS = {
    "mkdir", "writeFile", "appendFile", "createWriteStream", "copyFile", "rename",
    "unlink", "rmdir", "rm", "truncate",
}
_MAX_LENGTH = 4096


def _expand(value: str, values: dict[str, str]) -> str | None:
    if len(value) > _MAX_LENGTH:
        return None
    if "$" not in value:
        return value
    if value.count("$") > 32:
        return None
    value = _VAR.sub(lambda match: values.get(match[1] or match[2], "$"), value)
    return value if len(value) <= _MAX_LENGTH and "$" not in value else None


def _shell_command(words: list[str], bindings: dict[str, str]) -> Iterator[tuple[str, str]]:
    if len(words) == 1 and "=" in words[0]:
        name, _, raw = words[0].partition("=")
        if _NAME.fullmatch(name):
            value = _expand(raw, bindings)
            if value and not any(token in value for token in ("\x60", "(", ")")):
                bindings[name] = value
            else:
                bindings.pop(name, None)
        return
    if not words:
        return
    command = words[0]
    if command not in {"mkdir", "touch", "rm", "rmdir", "cp", "mv"}:
        return
    operands = []
    options = True
    args = iter(words[1:])
    for raw in args:
        if options and raw == "--":
            options = False
        elif options and raw.startswith("-"):
            if raw in {"-t", "--target-directory"} and command in {"cp", "mv"}:
                target = _expand(next(args, ""), bindings)
                if target:
                    yield command, target
                return
            if raw in {"-m", "--mode"} and command == "mkdir" or raw in {"-r", "-d", "-t", "--reference", "--date"} and command == "touch":
                next(args, None)
            elif raw.startswith("--target-directory="):
                return
        else:
            operands.append(_expand(raw, bindings))
    if command in {"cp", "mv"}:
        operands = operands[-1:] if len(operands) >= 2 else []
    for path in operands:
        if path:
            yield command, path


def shell_writes(text: str) -> Iterator[tuple[int, str, str]]:
    """Only expand earlier literal assignments. Ignore command substitution and changed working directories."""
    bindings: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > _MAX_LENGTH or "$(" in line or "\x60" in line:
            continue
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";|&<>")
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:
            continue
        words = []
        args = iter(tokens + [";"])
        for word in args:
            if word in {">", ">>", "<"}:
                operand = next(args, "")
                if word != "<" and operand not in {"&", ";"}:
                    destination = _expand(operand, bindings)
                    if destination:
                        yield number, "redirect", destination
                continue
            if word in {";", "|", "||", "&&", "&"}:
                if words and words[0] in {"cd", "pushd", "popd"}:
                    return
                for operation, path in _shell_command(words, bindings):
                    yield number, operation, path
                words = []
            else:
                words.append(word)


def _js_path(tokens: list[str], index: int, bindings: dict[str, str], depth: int = 0):
    if index >= len(tokens) or depth > 4:
        return None, index
    token = tokens[index]
    if tokens[index:index + 4] == ["path", ".", "join", "("]:
        offset = index + 4
        parts = []
        while offset < len(tokens) and len(parts) < 32:
            value, offset = _js_path(tokens, offset, bindings, depth + 1)
            if value is None or offset >= len(tokens):
                return None, index
            parts.append(value)
            if tokens[offset] == ")":
                if sum(map(len, parts)) > _MAX_LENGTH or any(p.startswith("/") for p in parts):
                    return None, index
                return str(PurePosixPath(*parts)), offset + 1
            if tokens[offset] != ",":
                return None, index
            offset += 1
        return None, index
    if len(token) >= 2 and token[0] in "'\"\x60" and token[0] == token[-1] and "\\" not in token:
        value = token[1:-1]
        if token.startswith("\x60"):
            value = _expand(value, bindings)
        return value, index + 1
    return bindings.get(token), index + 1


def javascript_writes(text: str) -> Iterator[tuple[int, str, str]]:
    """Recognize common Node filesystem calls without reading string payloads as code."""
    bindings: dict[str, str] = {}
    comment = False
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > _MAX_LENGTH:
            continue
        tokens = []
        for match in _JS_TOKEN.finditer(line):
            token = match[0]
            if comment:
                comment = token != "*/"
            elif token == "/*":
                comment = True
            elif token.startswith("//"):
                break
            else:
                tokens.append(token)
        for i, token in enumerate(tokens):
            if token in {"const", "let", "var"} and tokens[i + 2:i + 3] == ["="]:
                name = tokens[i + 1]
                value, end = _js_path(tokens, i + 3, bindings)
                if value and (end == len(tokens) or tokens[end] == ";"):
                    bindings[name] = value
                else:
                    bindings.pop(name, None)
            elif token in bindings and tokens[i + 1:i + 2] == ["="] and (
                    not i or tokens[i - 1] not in {"const", "let", "var"}):
                bindings.pop(token)
            operation = token.removesuffix("Sync")
            if operation not in _JS_OPS or tokens[i + 1:i + 2] != ["("]:
                continue
            if i and tokens[i - 1] == "." and (i < 2 or tokens[i - 2] not in {"fs", "promises", "fsp"}):
                continue
            start = i + 2
            if operation in {"copyFile", "rename"}:
                _, separator = _js_path(tokens, start, bindings)
                if tokens[separator:separator + 1] != [","]:
                    continue
                start = separator + 1
            path, end = _js_path(tokens, start, bindings)
            if path and end < len(tokens) and tokens[end] in {",", ")"}:
                yield number, operation, path


def make_writes(text: str) -> Iterator[tuple[int, str, str]]:
    """Fold simple literal Make variables and $@ for recipe lines only."""
    values: dict[str, str] = {}
    target = ""
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > _MAX_LENGTH or line.count("$") > 32:
            continue
        expanded = re.sub(r"\$\(([A-Za-z_]\w*)\)", lambda m: values.get(m[1], "$"), line)
        if "\t" == line[:1]:
            if "$(" in expanded or "$$" in expanded:
                continue
            recipe = expanded.lstrip("\t @+-").replace("$@", target or "$")
            for _, operation, path in shell_writes(recipe):
                yield number, operation, path
            continue
        variable = re.fullmatch(r"([A-Za-z_]\w*)\s*:?=\s*([\w./-]+)\s*", expanded)
        if variable:
            values[variable[1]] = variable[2]
        elif assignment := re.match(r"([A-Za-z_]\w*)\s*[:?+!]?=", expanded):
            values.pop(assignment[1], None)
        rule = re.fullmatch(r"([\w./-]+)\s*:[^=]*", expanded)
        target = rule[1] if rule else ""
