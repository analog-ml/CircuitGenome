"""Every function in the package documents its parameters and what it returns.

A docstring is where a function says what it does (the Sphinx API pages are
built from them), so each one names every parameter in a ``:param name:``
line and, when the function returns or yields a value, says what in a
``:returns:`` (or ``:yields:``) line.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: The folders whose Python files are held to the rule.
CHECKED_DIRS = ("circuitgenome",)


def _own_nodes(function: ast.AST):
    """Walk a function's own body, without entering the functions, lambdas
    and classes defined inside it.

    :param function: a function definition.
    :yields: each node of its body.
    """
    stack = list(function.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
                                 ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def missing_fields(source: str) -> list[tuple[int, str, list[str]]]:
    """Find the functions whose docstring leaves a parameter or the result out.

    Every function counts: private, nested, dunder and property ones too.
    ``self`` and ``cls`` need no line, and neither does what ``__init__``
    returns.  A bare ``return`` and ``return None`` return nothing.

    :param source: a Python file's text.
    :returns: ``(line number, function name, what is missing)`` for each such
        function, in line order; what is missing is ``"a docstring"``, or the
        field lines the docstring lacks.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        docstring = ast.get_docstring(node)
        if not docstring:
            found.append((node.lineno, node.name, ["a docstring"]))
            continue
        arguments = node.args
        names = [a.arg for a in arguments.posonlyargs + arguments.args + arguments.kwonlyargs
                 if a.arg not in ("self", "cls")]
        names += [a.arg for a in (arguments.vararg, arguments.kwarg) if a is not None]
        missing = [f":param {name}:" for name in names if f":param {name}:" not in docstring]
        body = list(_own_nodes(node))
        yields = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in body)
        returns = any(isinstance(n, ast.Return) and n.value is not None
                      and not (isinstance(n.value, ast.Constant) and n.value.value is None)
                      for n in body)
        if node.name != "__init__":
            if yields and ":yields:" not in docstring and ":returns:" not in docstring:
                missing.append(":yields:")
            elif returns and not yields and ":returns:" not in docstring:
                missing.append(":returns:")
        if missing:
            found.append((node.lineno, node.name, missing))
    return sorted(found)


def test_the_check_tells_a_complete_docstring_from_an_incomplete_one():
    """The rule flags a missing docstring, parameter line or result line, and
    nothing else."""
    source = '''
def complete(a, *rest, key=None, **options):
    """Sum.

    :param a: first.
    :param rest: more.
    :param key: a key.
    :param options: the rest.
    :returns: the sum.
    """
    return a

def bare(a):
    return a

def no_param_line(a, b):
    """Add.

    :param a: first.
    :returns: the sum.
    """
    return a + b

def no_result_line(a):
    """Give it back.

    :param a: a value.
    """
    return a

def generator(items):
    """Walk.

    :param items: the items.
    """
    yield from items

class Thing:
    def __init__(self, a):
        """Keep ``a``.

        :param a: a value.
        """
        self.a = a

    def reset(self):
        """Forget ``a``."""
        self.a = None
        return

    def helper(self):
        """Wrap a nested function.

        :returns: the nested function's result.
        """
        def nested(x):
            """Double.

            :param x: a number.
            :returns: twice ``x``.
            """
            return 2 * x
        return nested(self.a)
'''
    assert [(name, missing) for _line, name, missing in missing_fields(source)] == [
        ("bare", ["a docstring"]),
        ("no_param_line", [":param b:"]),
        ("no_result_line", [":returns:"]),
        ("generator", [":yields:"]),
    ]


def test_every_function_documents_its_parameters_and_its_result():
    """No function under :data:`CHECKED_DIRS` leaves a parameter or its
    result out of its docstring."""
    offenders = []
    for folder in CHECKED_DIRS:
        for path in sorted((ROOT / folder).rglob("*.py")):
            for line, name, missing in missing_fields(path.read_text(encoding="utf-8")):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{line} {name}: "
                                 f"missing {', '.join(missing)}")
    assert not offenders, (
        "Functions whose docstring is incomplete:\n" + "\n".join(offenders))
