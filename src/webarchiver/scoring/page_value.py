from __future__ import annotations

from webarchiver.db.enums import PageType


def page_priority(page_type: PageType) -> int:
    priorities = {
        PageType.THREAD: 100,
        PageType.ARTICLE: 95,
        PageType.AUTHOR: 70,
        PageType.TAG: 65,
        PageType.LISTING: 60,
        PageType.ARCHIVE: 50,
        PageType.HOME: 40,
        PageType.SEARCH: 0,
        PageType.OTHER: 20,
    }
    return priorities.get(page_type, 20)
