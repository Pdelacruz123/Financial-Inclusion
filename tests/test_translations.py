"""Every text the dashboard shows has a Spanish translation with the same placeholders.

Does not need the database or internet: it reads src/dashboard.py.
"""

import ast
import string
import sys
from pathlib import Path

SRC =Path(__file__).resolve().parent.parent / "src"
DASHBOARD = SRC / "dashboard.py"
sys.path.insert(0, str(SRC))
import dashboard  # noqa: E402

SPANISH = dashboard.SPANISH


def tr_arguments():
    """The first argument of every tr(...) call in the dashboard source."""
    tree = ast.parse(DASHBOARD.read_text(encoding="utf-8"))
    return [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr"
    ]


def shown_texts():
    """Texts written as tr("...") plus the label dictionaries that tr() translates at run time."""
    literals = {arg.value for arg in tr_arguments() if isinstance(arg, ast.Constant)}
    dictionaries = [
        dashboard.FINDEX_GROUPS,
        dashboard.SUPPLY_INDICATORS,
        dashboard.CONTEXT_INDICATORS,
        dashboard.INDICATOR_NOTES,
    ]
    return literals | {text for labels in dictionaries for text in labels.values()}


def placeholders(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_tr_is_never_given_an_f_string():
    # tr(f"{n} countries") would look up a different key for every n; write tr("{n} countries").format(n=n).
    assert not [arg.lineno for arg in tr_arguments() if isinstance(arg, ast.JoinedStr)]


def test_every_text_has_a_spanish_translation():
    missing = sorted(shown_texts() - set(SPANISH))
    assert not missing, f"Add to SPANISH in src/dashboard.py: {missing}"


def test_translations_keep_the_placeholders():
    wrong = [english for english, spanish in SPANISH.items() if placeholders(english) != placeholders(spanish)]
    assert not wrong, f"Placeholders differ in: {wrong}"
