"""Les modèles que publie le service d'IA : leur description, et la liste gardée."""

import pytest

from src.mirai.shell import model_list


@pytest.mark.parametrize("item, description", [
    ({"id": "m", "info": {"meta": {"description": "Rapide"}}}, "Rapide"),
    ({"id": "m", "info": {"description": "Rapide"}}, "Rapide"),
    ({"id": "m", "description": "Rapide"}, "Rapide"),
    ({"id": "m", "summary": "Rapide"}, "Rapide"),
    ({"id": "m", "info": {"meta": {"description": "Précise"}}, "summary": "Vague"}, "Précise"),
    ({"id": "m", "name": "Modèle", "owned_by": "openai"}, ""),
    ({"id": "m", "info": None}, ""),
    ({"id": "m", "info": "vLLM", "summary": "Rapide"}, "Rapide"),
    ({"id": "m", "info": {"meta": ["vLLM"], "description": "Rapide"}}, "Rapide"),
], ids=["open-webui", "info", "item", "summary", "the-most-precise", "name-only", "none",
        "info-is-a-text", "meta-is-a-list"])
def test_a_description_is_what_the_service_says_of_the_model(item, description):
    assert model_list.description(item) == description


@pytest.mark.parametrize("item, label", [
    ({"description": "Rapide", "name": "Modèle"}, "Rapide"),
    ({"name": "Modèle", "owned_by": "openai"}, "Modèle"),
    ({"owned_by": "openai"}, "openai"),
    ({"id": "m"}, ""),
])
def test_a_label_falls_back_on_the_name_then_on_the_owner(item, label):
    assert model_list.label(item) == label


def test_a_list_received_elsewhere_is_known_for_its_address():
    lists = model_list.ModelLists()
    lists.remember("https://ia.example", ["modele"])
    assert lists.known("https://ia.example") == ["modele"]
    assert lists.known("https://autre.example") == []
