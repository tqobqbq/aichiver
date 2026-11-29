"""Synthetic structural invariants; no corpus or prior reference terms."""

from aichiver.extract.primitives.lexical import grapheme_spans

from aichiver.learning.topic.term_proposals import prepare_text, propose, sparse_lexical_tokens


def test_unseen_quoted_japanese_title_is_kept_whole_with_provenance():
    text = prepare_text("紹介『星雲図書館の夜』を掲載。別の作品「月灯りの航海日誌」も紹介。")
    proposals = {item.term: item for item in propose(text)}
    for title in ("星雲図書館の夜", "月灯りの航海日誌"):
        item = proposals[title]
        assert item.source == "paired_quote"
        assert text[item.start:item.end] == title


def test_closed_short_line_is_a_phrase_hint_not_an_icu_completeness_claim():
    items = {item.term: item for item in propose("銀河郵便局の忘れもの\n紹介記事")}
    assert items["銀河郵便局の忘れもの"].source == "bounded_phrase"
    assert items["銀河郵便局の忘れもの"].priority < 1.0


def test_quoted_title_preserves_its_internal_punctuation():
    items = {item.term: item for item in propose('新刊「こんにちは、銀河！」と "quiet forest: a journey"。')}
    assert items["こんにちは、銀河!"].source == "paired_quote"
    assert items["quiet forest: a journey"].source == "paired_quote"


def test_ordinary_proposals_do_not_cross_punctuation_symbols_or_newlines():
    text = "青葉、白雲。silver,garden\nmoon river + winter valley"
    for item in propose(text):
        assert not any(char in item.term for char in ("、", "。", ",", "\n", "+"))
    assert "moon river" in {item.term for item in propose(text)}


def test_latin_compounds_and_words_stay_atomic():
    text = prepare_text("well-known starlight中文galaxy don't evergreen")
    items = propose(text)
    for word in ("well-known", "starlight", "galaxy", "don't", "evergreen"):
        start, end = text.index(word), text.index(word) + len(word)
        assert word in {item.term for item in items}
        for item in items:
            if item.start < end and item.end > start:
                assert item.start <= start and item.end >= end
    by_term = {item.term: item for item in items}
    assert by_term["well-known"].source == "latin_compound"
    assert by_term["don't"].source == "latin_compound"


def test_no_arbitrary_katakana_character_windows():
    terms = {item.term for item in propose("スターライトを紹介。")}
    assert "ターラ" not in terms
    assert "ライ" not in terms
    assert "を" not in terms
    assert any("スター" in term for term in terms)


def test_unmatched_or_cross_line_quotes_do_not_claim_closed_provenance():
    for text in ("紹介「空の郵便局", "『空の\n郵便局』", "『空の\u2028郵便局』", "「空の郵便局』"):
        assert not any(item.source == "paired_quote" for item in propose(text))


def test_nested_quotes_and_apostrophes_are_not_confused():
    text = """新刊『「星の道」外伝』と "don't follow the comet"。"""
    items = {item.term: item for item in propose(text)}
    assert items["星の道"].source == "paired_quote"
    assert items["「星の道」外伝"].source == "paired_quote"
    assert items["don't follow the comet"].source == "paired_quote"


def test_unicode_offsets_and_configurable_length_limits():
    text = prepare_text("『𠀀の船と猫』 ก้าขา e\u0301clair 『abcdefghijk』")
    boundaries = {0, len(text)}
    for start, end in grapheme_spans(text):
        boundaries.update((start, end))
    for item in propose(text, max_graphemes=8, max_bytes=24):
        assert item.start in boundaries and item.end in boundaries
        assert text[item.start:item.end] == item.term
        assert len(tuple(grapheme_spans(item.term))) <= 8
        assert len(item.term.encode("utf-8")) <= 24
        assert item.term != "abcdefghijk"


def test_small_budget_preserves_quoted_spans_and_is_deterministic():
    text = " ".join(f"word{index}" for index in range(30)) + " 『星霧博物館の休日』"
    items = propose(text, limit=8)
    assert items == propose(text, limit=8)
    assert len(items) == len({item.term for item in items}) == 8
    assert any(item.term == "星霧博物館の休日" and item.source == "paired_quote" for item in items)
    assert all(0 < item.priority <= 1 for item in items)
    assert propose(text, limit=0) == []


def test_long_tokens_are_rejected_without_being_truncated_into_candidates():
    word = "a" * 40
    assert propose(word, max_graphemes=32) == []
    assert propose("『" + word + "』", max_graphemes=32) == []


def test_domain_words_share_boundaries_with_keyword_evidence():
    tokens = sparse_lexical_tokens("unknown well-known known", confirmed_terms=("known",))
    assert tokens.count("__dom__known") == 1
    assert "__dom__𠀀" not in sparse_lexical_tokens("𠀀︀記事", confirmed_terms=("𠀀",))


def test_mixed_script_sections_keep_icu_words_and_domain_offsets():
    thai = "ภาษาไทยเป็นภาษาที่มีคำศัพท์หลายรูปแบบ"
    text = prepare_text("日本語の記事 " + thai + " 別のニュース")
    known = "ภาษาไทย"
    tokens = sparse_lexical_tokens(text, confirmed_terms=(known,))
    assert "__dom__" + known in tokens
    assert set(sparse_lexical_tokens(prepare_text(thai))) <= set(tokens)
    items = {p.term: p for p in propose(text, confirmed_terms=(known,))}
    assert items[known].source == "domain_term"
    assert "ไทย" not in items
    assert all(text[p.start:p.end] == p.term for p in items.values())


def test_unsegmented_run_can_propose_and_then_reuse_a_domain_word():
    text = "한국어문장을형태소없이분리합니다"
    term = "형태소"
    items = {p.term: p for p in propose(text)}
    assert items[term].source == "unsegmented_span"
    assert text[items[term].start:items[term].end] == term
    assert "__dom__" + term in sparse_lexical_tokens(text, confirmed_terms=(term,))
