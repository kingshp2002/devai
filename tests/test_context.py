"""Context optimization: dedupe, symbol extraction, dependency expansion, budget."""

from __future__ import annotations

import pytest

from devai.rag.context import ContextBuilder, ContextItem, dedupe_items
from devai.rag.retriever import RetrievalResult
from devai.rag.store import Hit
from devai.utils.tokens import estimate_tokens


class FakeRetriever:
    def __init__(self, hits):
        self.hits = list(hits)
        self.queries: list[str] = []

    def search(self, query, *, limit=None, path_prefix=""):
        self.queries.append(query)
        return RetrievalResult(query, self.hits[: limit or len(self.hits)], "fake")


def _hit(path, start, end, content, *, score=0.8, symbol="", kind="function"):
    return Hit(
        path=path,
        start_line=start,
        end_line=end,
        symbol=symbol,
        kind=kind,
        content=content,
        score=score,
    )


@pytest.fixture()
def project(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "shop" / "models.py").write_text(
        'class Product:\n    """A product."""\n\n    name = ""\n\n'
        "    def price(self):\n        return 10\n",
        encoding="utf-8",
    )
    (tmp_path / "shop" / "views.py").write_text(
        "from .models import Product\n\n\ndef list_products():\n    return Product.objects.all()\n",
        encoding="utf-8",
    )
    (tmp_path / "shop" / "urls.py").write_text(
        "from .views import list_products\n\nurlpatterns = [list_products]\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_views.py").write_text(
        "from shop.views import list_products\n", encoding="utf-8"
    )
    return tmp_path


def test_empty_query_returns_empty_bundle(project):
    bundle = ContextBuilder(FakeRetriever([]), project).build("   ")
    assert bundle.items == []
    assert bundle.text() == ""


def test_bundle_formats_citations_and_tracks_tokens(project):
    content = "def list_products():\n    return []\n"
    retriever = FakeRetriever([_hit("shop/views.py", 4, 5, content, symbol="list_products")])
    bundle = ContextBuilder(retriever, project, budget_tokens=400).build("list products")

    assert bundle.files[0] == "shop/views.py"
    assert "--- shop/views.py:4-5 (function, list_products" in bundle.text()
    # Budget accounting includes the citation headers, not just the bodies.
    assert bundle.tokens <= 400
    assert estimate_tokens(bundle.text()) <= 400


def test_overlapping_and_duplicate_chunks_are_removed(project):
    text = "a = 1\nb = 2\n"
    items = [
        ContextItem("app.py", 1, 5, "", "code", text, 0.5),
        ContextItem("app.py", 3, 7, "", "code", text, 0.9),  # same text + overlap
        ContextItem("app.py", 20, 25, "", "code", "other body", 0.4),
        ContextItem("b.py", 1, 2, "", "code", text, 0.3),  # duplicate text elsewhere
    ]
    kept, dropped = dedupe_items(items)
    assert dropped >= 2
    assert len(kept) <= 2
    assert any(item.text == "other body" for item in kept)


def test_per_file_cap_limits_chunks(project):
    retriever = FakeRetriever(
        [_hit("shop/views.py", 1, 2, f"body {i}", score=0.9 - i / 100) for i in range(5)]
    )
    bundle = ContextBuilder(retriever, project, budget_tokens=800, max_per_file=2).build("views")
    assert len([item for item in bundle.items if item.path == "shop/views.py"]) <= 2
    assert bundle.dropped >= 1


def test_import_graph_adds_dependency_signatures(project):
    retriever = FakeRetriever(
        [
            _hit(
                "shop/views.py",
                4,
                5,
                "from .models import Product\n\n\ndef list_products():\n    return None\n",
                score=0.95,
                symbol="list_products",
            )
        ]
    )
    bundle = ContextBuilder(retriever, project, budget_tokens=900).build("change list_products")
    reasons = {item.path: item.reason for item in bundle.items}
    assert "shop/views.py" in reasons
    assert "shop/models.py" in reasons
    models_item = next(item for item in bundle.items if item.path == "shop/models.py")
    assert "import graph neighbour" in models_item.reason
    assert "class Product" in models_item.text


def test_named_symbol_is_extracted_instead_of_whole_file(project):
    retriever = FakeRetriever([])
    bundle = ContextBuilder(retriever, project, budget_tokens=900).build(
        "make Product in shop/models.py cheaper"
    )
    symbols = [item.symbol for item in bundle.items]
    assert "Product" in symbols
    product = next(item for item in bundle.items if item.symbol == "Product")
    # The class body, not the whole file (which also has urls/models neighbours).
    assert product.text.lstrip().startswith("class Product")
    assert "def price" in product.text


def test_budget_is_respected_even_with_huge_hits(project):
    huge = "x = 1\n" * 5000
    retriever = FakeRetriever([_hit("shop/models.py", 1, 5000, huge, score=0.9)])
    bundle = ContextBuilder(retriever, project, budget_tokens=300).build("models")
    assert bundle.tokens <= 300
    assert bundle.items


def test_retrieval_failure_does_not_break_context(project):
    class Broken:
        def search(self, *args, **kwargs):
            raise RuntimeError("index missing")

    bundle = ContextBuilder(Broken(), project, budget_tokens=300).build("anything")
    assert bundle.items == []
