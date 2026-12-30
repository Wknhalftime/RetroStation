"""The embedding service with a fake model (issue #314): BGE-M3 is never downloaded or loaded.

``sentence_transformers`` itself is replaced, so not even its import (which pulls in torch)
happens, and the module's lazy singleton is reset around every test.
"""

from __future__ import annotations

import sys
from types import ModuleType

import numpy as np
import pytest

from backend.services import embedding_service


class RecordingModel:
    """Stands in for ``SentenceTransformer``: each text's vector is its length and first letter."""

    loaded: list[str] = []

    def __init__(self, name: str) -> None:
        type(self).loaded.append(name)
        self.encoded: list[tuple[list[str], bool]] = []

    def encode(self, texts: list[str], *, normalize_embeddings: bool) -> np.ndarray:
        self.encoded.append((list(texts), normalize_embeddings))
        return np.array([[len(text), ord(text[0])] for text in texts], dtype=np.float32)


@pytest.fixture
def loaded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The model names loaded so far; the service starts with no model."""
    names: list[str] = []
    monkeypatch.setattr(RecordingModel, "loaded", names)
    library = ModuleType("sentence_transformers")
    monkeypatch.setattr(library, "SentenceTransformer", RecordingModel, raising=False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", library)
    monkeypatch.setattr(embedding_service, "_model", None)
    return names


def test_no_texts_need_no_model(loaded: list[str]) -> None:
    assert embedding_service.get_embeddings([]) == []
    assert loaded == []


def test_the_first_texts_load_bge_m3_and_later_ones_reuse_it(loaded: list[str]) -> None:
    embedding_service.get_embeddings(["prince"])
    embedding_service.get_embeddings(["abba"])
    assert loaded == ["BAAI/bge-m3"]


def test_vectors_are_normalized_plain_lists_in_the_order_of_the_texts(loaded: list[str]) -> None:
    vectors = embedding_service.get_embeddings(["prince", "abba"])

    assert vectors == [[6.0, 112.0], [4.0, 97.0]]
    assert all(type(vector) is list and type(vector[0]) is float for vector in vectors)
    model = embedding_service._model
    assert isinstance(model, RecordingModel)
    assert model.encoded == [(["prince", "abba"], True)]


def test_a_model_that_fails_to_load_is_tried_again_next_time(
    loaded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    library = sys.modules["sentence_transformers"]

    def refuse(name: str) -> RecordingModel:
        raise OSError(f"cannot load {name}")

    with monkeypatch.context() as broken:
        broken.setattr(library, "SentenceTransformer", refuse)
        with pytest.raises(OSError, match="cannot load"):
            embedding_service.get_embeddings(["prince"])

    assert embedding_service.get_embeddings(["prince"]) == [[6.0, 112.0]]
    assert loaded == ["BAAI/bge-m3"]
