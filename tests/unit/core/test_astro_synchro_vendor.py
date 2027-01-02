"""La macro de synchro Astro est une copie : sa source vit ailleurs."""

import hashlib
import os
import re

_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "src", "mirai", "vendor", "astro_synchro.py"))
_MARK = b"# --- d\xc3\xa9but de la copie ---\n"


def _header_and_copy():
    with open(_PATH, "rb") as fh:
        header, _, copy = fh.read().partition(_MARK)
    return header.decode("utf-8"), copy


def test_the_copy_is_the_source_it_names_byte_for_byte():
    """Une retouche faite ici, au lieu de l'être dans la source, se voit."""
    header, copy = _header_and_copy()
    declared = re.search(r"sha256 de la source : ([0-9a-f]{64})", header).group(1)
    assert hashlib.sha256(copy).hexdigest() == declared


def test_the_header_names_the_commit_it_comes_from():
    header, _ = _header_and_copy()
    assert re.search(r"Source : astree-tr-dn, commit [0-9a-f]{40}\n", header)


def test_the_copy_loads_without_libreoffice_and_offers_what_the_plugin_calls():
    from src.mirai.vendor import astro_synchro as vendor

    assert callable(vendor.synchroniser) and callable(vendor.ClasseurUno)
    assert vendor.REGLAGES == "Astro"
    # Un réglage : son onglet, son rang compté de 1, sa colonne comptée de 0.
    assert vendor.ADRESSE == ("Astro · technique", 4, 1)
    assert callable(vendor.Reglages)


def test_the_copy_names_no_host():
    """Le dépôt est public : l'adresse d'Astro vient du poste ou du DM."""
    _, copy = _header_and_copy()
    assert re.findall(rb"https?://[A-Za-z0-9]", copy) == []
