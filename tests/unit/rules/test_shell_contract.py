"""Contrat de la façade : la façade réelle et le faux des tests offrent au
moteur exactement ce que `ShellServices` décrit, avec les mêmes paramètres.

Un faux qui s'écarte du contrat laisse passer des tests contre un code qui
n'existe pas ; une méthode de la façade hors contrat est un accès du moteur à
la coquille que le contrat ne dit pas.
"""

import inspect

import pytest

from tests.stubs.uno_stubs import install

install()

from src.mirai.core.shell_facade import MainJobShell, ShellServices  # noqa: E402
from tests.stubs.fake_shell import FakeShell  # noqa: E402

VALUE = "valeur"


def _signature(function):
    signature = inspect.signature(function)
    return str(signature.replace(
        parameters=[p.replace(annotation=p.empty) for p in signature.parameters.values()],
        return_annotation=signature.empty))


def _public(members):
    return {name: _signature(member) if inspect.isfunction(member) else VALUE
            for name, member in members.items() if not name.startswith("_")}


CONTRACT = _public(vars(ShellServices))


def _offered(shell):
    offered = _public(vars(type(shell)))
    offered.update({name: VALUE for name in vars(shell) if CONTRACT.get(name) == VALUE})
    return offered


@pytest.mark.parametrize("shell", [MainJobShell(None), FakeShell()],
                         ids=["MainJobShell", "FakeShell"])
def test_the_shell_offers_exactly_the_contract_with_its_parameters(shell):
    assert _offered(shell) == CONTRACT
