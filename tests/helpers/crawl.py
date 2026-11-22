"""No-op collaborators for tests that isolate crawl scheduling."""

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_vocabulary_page_features


def extract_page_features(document, **terms):
    vocabulary = KeywordMatcherSnapshot.from_terms(version="test", **terms)
    return extract_vocabulary_page_features(document, vocabulary)


class HeldLeadership:
    def assert_held(self) -> None:
        pass


class IdleLane:
    def run_next_due(self, db):
        return None
