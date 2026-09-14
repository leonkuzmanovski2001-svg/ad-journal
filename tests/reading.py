"""Reading a configuration or source file without its comments.

A check that searches a file for a string is satisfied by a comment
mentioning that string. This project has made that mistake twice:

* Round five: a Dockerfile check asserted its flags appeared anywhere
  in the file, and a comment explaining the flags satisfied it.
* Round seven: a compose check asserted `log_error_verbosity=terse`
  appeared in the service block, and the comment explaining that very
  setting satisfied it -- so a mutant that changed the setting to
  `default` survived a full run.

The second was written by the person who fixed the first, three rounds
later, with a longer and more careful comment. That is the shape of it:
**the better the comment, the more reliably it satisfies a check that
reads comments.**

So the rule, and this module is it: any check reading a configuration
or build file parses structure with comments stripped, and carries a
control proving it reads past them.

Spans are blanked rather than deleted, so every offset, indent and
adjacency in the remaining text is exactly what it was -- a stripper
that reflows the text answers questions about a file nobody has. The
first version of this joined Python tokens with spaces, turned `f()`
into `f ( )`, and reported five findings that were all its own fault.
"""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path


def without_comments(path: Path) -> str:
    """The file with comments and docstrings blanked, layout preserved.

    For a Python file, comments and the docstring of every module,
    class and function. For anything else -- YAML, Dockerfile, ini,
    .env -- everything from an unquoted `#` to end of line.

    Enforced by tests/test_reading_past_comments.py.
    """
    source = path.read_text(encoding="utf-8")
    if path.suffix != ".py":
        return "".join(_strip_hash_comment(line) for line in source.splitlines(True))

    characters = list(source)
    lines = source.splitlines(keepends=True)

    def blank(start_row: int, start_col: int, end_row: int, end_col: int) -> None:
        begin = sum(len(lines[i]) for i in range(start_row - 1)) + start_col
        finish = sum(len(lines[i]) for i in range(end_row - 1)) + end_col
        for index in range(begin, min(finish, len(characters))):
            if characters[index] != "\n":
                characters[index] = " "

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            blank(*token.start, *token.end)

    for node in ast.walk(ast.parse(source)):
        if not isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            blank(
                first.lineno, first.col_offset, first.end_lineno, first.end_col_offset
            )

    return "".join(characters)


def _strip_hash_comment(line: str) -> str:
    """Everything up to an unquoted `#`, keeping the line's length.

    Quoted, because a compose value or a password default may contain a
    `#` that is not a comment.
    """
    quote: str | None = None
    for index, character in enumerate(line):
        if quote:
            if character == quote:
                quote = None
            continue
        if character in "'\"":
            quote = character
            continue
        if character == "#":
            tail = line[index:]
            return line[:index] + " " * len(tail.rstrip("\n")) + (
                "\n" if tail.endswith("\n") else ""
            )
    return line


def command_arguments(block: str) -> list[str]:
    """The items of a YAML `command:` list, comments stripped.

    Kept here rather than in one test module because more than one
    check needs "what does this service actually run" and each writing
    its own is how two copies of a rule become two rules.
    """
    arguments: list[str] = []
    inside = False
    for raw in block.splitlines():
        line = _strip_hash_comment(raw)
        stripped = line.strip()
        if stripped == "command:":
            inside = True
            continue
        if inside:
            if stripped.startswith("- "):
                arguments.append(stripped[2:].strip())
                continue
            if stripped and not stripped.startswith("-"):
                break
    return arguments
