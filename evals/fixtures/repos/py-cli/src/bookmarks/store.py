"""Bookmarks stored as a JSON array in one file."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Bookmark:
    id: int
    url: str
    title: str = ""
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[Bookmark]:
        """All bookmarks in id order; a missing file is an empty store."""
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return sorted((Bookmark(**item) for item in raw), key=lambda b: b.id)

    def save(self, bookmarks: list[Bookmark]) -> None:
        data = [b.to_dict() for b in sorted(bookmarks, key=lambda b: b.id)]
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def add(self, url: str, title: str = "", tags: list[str] | None = None) -> Bookmark:
        bookmarks = self.load()
        next_id = max((b.id for b in bookmarks), default=0) + 1
        bookmark = Bookmark(id=next_id, url=url, title=title, tags=sorted(set(tags or [])))
        self.save([*bookmarks, bookmark])
        return bookmark

    def remove(self, bookmark_id: int) -> bool:
        bookmarks = self.load()
        kept = [b for b in bookmarks if b.id != bookmark_id]
        if len(kept) == len(bookmarks):
            return False
        self.save(kept)
        return True
