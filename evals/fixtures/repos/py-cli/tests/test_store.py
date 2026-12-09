from bookmarks.store import Bookmark, Store


def test_missing_file_is_empty(tmp_path):
    assert Store(tmp_path / "none.json").load() == []


def test_add_assigns_increasing_ids_and_persists(tmp_path):
    store = Store(tmp_path / "b.json")
    first = store.add("https://a.example", "A", ["x", "x", "y"])
    second = store.add("https://b.example")
    assert (first.id, second.id) == (1, 2)
    assert first.tags == ["x", "y"]
    assert Store(tmp_path / "b.json").load() == [first, second]


def test_remove(tmp_path):
    store = Store(tmp_path / "b.json")
    store.add("https://a.example")
    assert store.remove(1) is True
    assert store.remove(1) is False
    assert store.load() == []


def test_unicode_is_kept(tmp_path):
    store = Store(tmp_path / "b.json")
    store.add("https://example.com", "Café ☕")
    assert "Café ☕" in (tmp_path / "b.json").read_text(encoding="utf-8")
    assert store.load()[0] == Bookmark(1, "https://example.com", "Café ☕", [])
