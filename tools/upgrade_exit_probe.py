#!/usr/bin/env python3
"""Build an updated legacy controller, retaining its local node and exit checks."""
import ast
from pathlib import Path
import sys


def upgrade(original, release):
    def section(text):
        tree = ast.parse(text)
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        start = next(n.lineno for n in functions if n.name == 'fetch')
        end = next(n.lineno for n in functions if n.name == 'verify_exit')
        names = [n.name for n in functions if start <= n.lineno < end]
        if names not in (['fetch'], ['fetch', '_probe_request'], ['fetch', '_probe_request', '_probe_address']):
            raise ValueError('Unexpected probe layout')
        lines = text.splitlines(keepends=True)
        return ''.join(lines[:start-1]), ''.join(lines[start-1:end-1]), ''.join(lines[end-1:])

    prefix, _, checks = section(original)
    result = prefix + section(release)[1] + checks
    compile(result, 'controller.py', 'exec')
    return result


if __name__ == '__main__':
    source = Path(__file__).resolve().parents[1] / 'src/host/controller.py'
    with Path(sys.argv[2]).open('x') as output:
        output.write(upgrade(Path(sys.argv[1]).read_text(), source.read_text()))
