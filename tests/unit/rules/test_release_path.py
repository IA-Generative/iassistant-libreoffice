"""Un paquet n'est attaché à une release GitHub que par
`scripts/attach-release-package.sh`, qui refuse une version développeur."""

import os

_WORKFLOWS = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", ".github", "workflows"))


def test_workflows_attach_a_package_through_the_checking_script_only():
    texts = {}
    for name in os.listdir(_WORKFLOWS):
        with open(os.path.join(_WORKFLOWS, name), encoding="utf-8") as fh:
            texts[name] = fh.read()
    assert [name for name, text in texts.items() if "gh release upload" in text] == []
    assert "scripts/attach-release-package.sh" in texts["release.yml"]
