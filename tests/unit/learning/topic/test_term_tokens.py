from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import FrozenInstanceError

import pytest

from aichiver.learning.topic.term_tokens import (
    TermOccurrence,
    TokenizationParameters,
    TokenizedText,
    tokenize_text,
)


def _tokenized(
    text: str,
    *,
    params: TokenizationParameters | None = None,
    tracked_terms: Iterable[str] = (),
) -> TokenizedText:
    result = tokenize_text(
        text, params=params or TokenizationParameters(), tracked_terms=tracked_terms
    )
    return TokenizedText(units=result.units, occurrences=tuple(result.occurrences))


def _terms(result: TokenizedText) -> set[str]:
    return {occurrence.term for occurrence in result.occurrences}


def _ends(result: TokenizedText, term: str) -> list[int]:
    return [
        occurrence.end_unit
        for occurrence in result.occurrences
        if occurrence.term == term
    ]


@pytest.mark.parametrize(
    ("text", "term", "units"),
    [
        ("Maria-sama ga Miteru", "maria-sama ga miteru", 17),
        ("マリア様がみてる", "マリア様がみてる", 8),
        ("マリみて", "マリみて", 4),
        ("ネコ雲ぽよエンジン", "ネコ雲ぽよエンジン", 9),
        ("Qwen喵Cloud-v9β", "qwen喵cloud-v9β", 13),
        ("flibberquonkizer", "flibberquonkizer", 16),
    ],
)
def test_discovers_complete_names_and_preserves_internal_particles(
    text: str, term: str, units: int
) -> None:
    result = _tokenized(text)

    assert result.units == units
    assert _ends(result, term) == [units]


def test_repeated_words_keep_their_positions_on_one_text_clock() -> None:
    text = "猫狗 fox fox"
    result = _tokenized(text)

    assert result.units == 8
    assert _ends(result, "猫狗") == [2]
    assert _ends(result, "fox") == [5, 8]


def test_nfkc_casefold_expansion_and_composition_determine_units() -> None:
    result = _tokenized("Ｓtraße e\u0301lan")

    assert result == _tokenized("strasse élan")
    assert result.units == 11
    assert _ends(result, "strasse") == [7]
    assert _ends(result, "élan") == [11]
    assert "strasse élan" in _terms(result)


def test_horizontal_whitespace_is_collapsed_without_changing_positions() -> None:
    result = _tokenized(" \talpha\u00a0 \u3000beta\t ")

    assert result == _tokenized("alpha beta")
    assert result.units == 9
    assert _ends(result, "alpha beta") == [9]


@pytest.mark.parametrize(
    "boundary",
    ["\n", "\r\n", "\u2028", ",", "，", ".", "。", "!", "?"],
)
def test_newlines_and_hard_punctuation_prevent_cross_boundary_candidates(
    boundary: str,
) -> None:
    result = _tokenized(f"alpha{boundary}beta")

    assert result.units == 9
    assert _terms(result) == {"alpha", "beta"}
    assert _ends(result, "alpha") == [5]
    assert _ends(result, "beta") == [9]


@pytest.mark.parametrize(
    ("connector", "normalized_connector"),
    [
        ("-", "-"),
        ("‐", "‐"),
        ("‑", "‐"),  # NFKC maps the non-breaking hyphen to a hyphen.
        ("'", "'"),
        ("’", "’"),
        ("_", "_"),
        ("·", "·"),
        ("・", "・"),
    ],
)
def test_internal_connectors_remain_in_complete_candidates(
    connector: str, normalized_connector: str
) -> None:
    result = _tokenized(f"alpha{connector}beta")

    assert result.units == 9
    assert _ends(result, f"alpha{normalized_connector}beta") == [9]


def test_edge_connectors_do_not_become_part_of_terms() -> None:
    result = _tokenized("-alpha beta-")

    assert {"alpha", "beta"}.issubset(_terms(result))
    assert all(
        not term.startswith("-") and not term.endswith("-")
        for term in _terms(result)
    )


def test_cjk_windows_keep_variation_selectors_attached_to_their_base() -> None:
    params = TokenizationParameters(
        max_phrase_words=1, min_cjk_graphemes=2, max_cjk_graphemes=2
    )
    result = _tokenized("甲\ufe00乙丙", params=params)

    assert result.units == 3
    assert _ends(result, "甲\ufe00乙") == [2]
    assert _ends(result, "乙丙") == [3]
    assert "甲\ufe00乙丙" not in _terms(result)
    assert all("\ufe00" not in term or "甲\ufe00" in term for term in _terms(result))


def test_word_length_limits_count_graphemes_instead_of_codepoints() -> None:
    params = TokenizationParameters(
        max_term_graphemes=2,
        max_phrase_words=1,
        min_word_graphemes=2,
        min_cjk_graphemes=2,
        max_cjk_graphemes=2,
    )
    text = "q\u0301q\u0301"
    result = _tokenized(text, params=params)

    assert result.units == 2
    assert _ends(result, text) == [2]


def test_emoji_and_zwj_sequences_do_not_enter_terms_or_advance_units() -> None:
    result = _tokenized("猫狗 👩‍🔬 fox 🙂 fox")

    assert result.units == 8
    assert _ends(result, "fox") == [5, 8]
    assert all(
        not any(character in term for character in "👩‍🔬🙂")
        for term in _terms(result)
    )
    assert _tokenized("👩‍🔬 🙂") == TokenizedText(units=0, occurrences=())


def test_numbers_and_nfkc_expansions_advance_only_whole_graphemes() -> None:
    # Full-width digits become "12", Roman IV becomes "iv"; the keycap is one
    # grapheme containing a number, while the scientist emoji contains no L/N.
    result = _tokenized("１２ Ⅳ 👩‍🔬 3️⃣")

    assert result.units == 5


def test_phrase_word_limit_applies_independently_of_term_length() -> None:
    text = "aa bb cc dd ee ff"
    result = _tokenized(text)
    restricted = _tokenized(
        text, params=TokenizationParameters(max_phrase_words=2)
    )

    assert result.units == restricted.units == 12
    assert {"aa bb cc dd ee", "bb cc dd ee ff"}.issubset(_terms(result))
    assert text not in _terms(result)
    assert "aa bb" in _terms(restricted)
    assert "aa bb cc" not in _terms(restricted)
    assert all(len(term.split()) <= 2 for term in _terms(restricted))


def test_single_phrase_word_limit_still_allows_an_internal_connector() -> None:
    params = TokenizationParameters(max_phrase_words=1)
    connected = _tokenized("alpha-beta", params=params)
    spaced = _tokenized("alpha beta", params=params)

    assert connected.units == spaced.units == 9
    assert _ends(connected, "alpha-beta") == [9]
    assert _terms(spaced) == {"alpha", "beta"}


@pytest.mark.parametrize(("text", "units"), [("a bb", 3), ("a猫", 2)])
def test_minimum_word_length_does_not_discard_phrases_or_mixed_names(
    text: str, units: int
) -> None:
    result = _tokenized(text, params=TokenizationParameters(min_word_graphemes=5))

    assert result.units == units
    assert result.occurrences == (TermOccurrence(term=text, end_unit=units),)


@pytest.mark.parametrize("text", ["alpha--beta", "alpha -beta"])
def test_repeated_or_space_adjacent_connectors_do_not_bridge_words(text: str) -> None:
    result = _tokenized(text)

    assert result.units == 9
    assert _terms(result) == {"alpha", "beta"}
    assert _ends(result, "alpha") == [5]
    assert _ends(result, "beta") == [9]


def test_tighter_candidate_limits_leave_units_and_surviving_positions_unchanged() -> None:
    text = "猫狗 fox fox flibberquonkizer マリみて"
    result = _tokenized(text)
    restricted = _tokenized(
        text,
        params=TokenizationParameters(
            max_term_graphemes=4,
            max_phrase_words=1,
            min_word_graphemes=3,
            min_cjk_graphemes=2,
            max_cjk_graphemes=2,
        ),
    )

    assert result.units == restricted.units == 28
    assert _ends(result, "fox") == _ends(restricted, "fox") == [5, 8]
    assert _terms(restricted) < _terms(result)


def test_long_english_word_is_skipped_whole_without_shortening_the_clock() -> None:
    result = _tokenized(
        "flibberquonkizer fox",
        params=TokenizationParameters(max_term_graphemes=8, max_cjk_graphemes=8),
    )

    assert result.units == 19
    assert result.occurrences == (TermOccurrence(term="fox", end_unit=19),)


@pytest.mark.parametrize(
    "grapheme",
    [
        # 256 code points, but only 511 UTF-8 bytes.
        pytest.param("q" + "\u0301" * 255, id="codepoint-limit"),
        # 172 code points, but 514 UTF-8 bytes.
        pytest.param("q" + "\u20dd" * 171, id="byte-limit"),
    ],
)
def test_oversized_combining_grapheme_is_skipped_without_losing_following_words(
    grapheme: str,
) -> None:
    result = _tokenized(
        grapheme + " fox", params=TokenizationParameters(min_word_graphemes=1)
    )

    assert result.units == 4
    assert result.occurrences == (TermOccurrence(term="fox", end_unit=4),)


def test_pure_english_names_do_not_generate_arbitrary_substrings() -> None:
    result = _tokenized("flibberquonkizer bytecrumbs")

    assert _terms(result) == {
        "flibberquonkizer",
        "bytecrumbs",
        "flibberquonkizer bytecrumbs",
    }


def test_cjk_window_limits_do_not_truncate_the_text_clock() -> None:
    text = "甲乙丙丁戊己庚辛壬癸子丑寅"
    result = _tokenized(text)

    assert result.units == 13
    assert _ends(result, "甲乙") == [2]
    assert _ends(result, text[1:]) == [13]
    assert text not in _terms(result)
    assert all(2 <= len(term) <= 12 for term in _terms(result))


def test_han_extension_g_uses_cjk_windows_instead_of_one_alphabetic_word() -> None:
    text = "\U00030000\U00030001\U00030002"
    result = _tokenized(
        text,
        params=TokenizationParameters(min_cjk_graphemes=2, max_cjk_graphemes=2),
    )

    assert result.units == 3
    assert result.occurrences == (
        TermOccurrence(term="\U00030000\U00030001", end_unit=2),
        TermOccurrence(term="\U00030001\U00030002", end_unit=3),
    )


def test_complete_mixed_names_use_the_term_bound_beyond_the_cjk_window_bound() -> None:
    allowed = "q" * 31 + "猫"
    oversized = "q" * 32 + "猫"
    result = _tokenized(allowed)
    oversized_result = _tokenized(oversized)

    assert result.units == 32
    assert _ends(result, allowed) == [32]
    assert oversized_result.units == 33
    assert oversized not in _terms(oversized_result)


def test_shared_generation_branches_deduplicate_spans_without_losing_repetitions() -> None:
    text = "マリみて マリみて Qwen喵Cloud-v9β"
    result = _tokenized(text)
    occurrences = [(item.term, item.end_unit) for item in result.occurrences]
    ends = [item.end_unit for item in result.occurrences]

    assert _ends(result, "マリみて") == [4, 8]
    assert _ends(result, "qwen喵cloud-v9β") == [21]
    assert len(occurrences) == len(set(occurrences))
    assert ends == sorted(ends)
    assert result == _tokenized(text)


@pytest.mark.parametrize("text", ["", " \t\n", ".,!?。", "👩‍🔬"])
def test_text_without_letter_or_number_graphemes_has_no_units_or_terms(
    text: str,
) -> None:
    assert _tokenized(text) == TokenizedText(units=0, occurrences=())


@pytest.mark.parametrize(
    ("term", "units"),
    [
        pytest.param("q" * 33, 33, id="term-grapheme-limit"),
        pytest.param("aa bb cc dd ee ff", 12, id="phrase-word-limit"),
        pytest.param("甲乙丙丁戊己庚辛壬癸子丑寅", 13, id="cjk-window-limit"),
        pytest.param("alpha, beta", 9, id="hard-punctuation"),
        pytest.param("alpha--beta", 9, id="repeated-connector"),
        pytest.param("c++", 1, id="trailing-punctuation"),
        pytest.param("a", 1, id="minimum-word-length"),
        pytest.param("猫", 1, id="minimum-cjk-length"),
    ],
)
def test_tracked_terms_are_counted_outside_automatic_discovery_limits(
    term: str, units: int
) -> None:
    text = f"{term}\n{term}"
    automatic = _tokenized(text)
    result = _tokenized(text, tracked_terms=(term,))

    assert result.units == automatic.units == 2 * units
    assert term not in _terms(automatic)
    assert _ends(result, term) == [units, 2 * units]


@pytest.mark.parametrize(
    ("text", "term", "ends"),
    [
        ("a a a a a a", "a a", [2, 3, 4, 5, 6]),
        ("甲甲甲", "甲甲", [2, 3]),
        ("a-a-a", "a-a", [2, 3]),
    ],
)
def test_tracked_matches_deduplicate_automatic_hits_without_losing_overlaps(
    text: str, term: str, ends: list[int]
) -> None:
    automatic = _tokenized(text)
    result = _tokenized(text, tracked_terms=(term, term.upper(), f" {term} "))

    assert _ends(result, term) == _ends(automatic, term) == ends
    assert Counter(result.occurrences) == Counter(automatic.occurrences)


@pytest.mark.parametrize(
    ("text", "term", "ends"),
    [
        ("甲" * 14, "甲" * 13, [13, 14]),
        pytest.param(
            "\U00030000" * 14,
            "\U00030000" * 13,
            [13, 14],
            id="han-extension-g",
        ),
        ("aa aa aa aa aa aa aa", "aa aa aa aa aa aa", [12, 14]),
        ("aa! aa! aa", "aa! aa", [4, 6]),
    ],
)
def test_tracked_only_terms_count_every_overlapping_occurrence(
    text: str, term: str, ends: list[int]
) -> None:
    automatic = _tokenized(text)
    result = _tokenized(text, tracked_terms=(term,))

    assert result.units == automatic.units
    assert term not in _terms(automatic)
    assert _ends(result, term) == ends


@pytest.mark.parametrize(
    ("embedded", "term", "units"),
    [
        ("qwa猫", "a猫", 6),
        ("中abc", "中a", 6),
        ("q12猫", "12猫", 7),
        ("中123", "中12", 7),
    ],
)
def test_tracked_terms_cannot_cut_latin_or_numeric_atoms(
    embedded: str, term: str, units: int
) -> None:
    text = f"{embedded}\n{term}"
    automatic = _tokenized(text)
    result = _tokenized(text, tracked_terms=(term,))

    assert result.units == automatic.units == units
    assert _ends(result, term) == _ends(automatic, term) == [units]
    assert Counter(result.occurrences) == Counter(automatic.occurrences)


def test_candidate_matching_uses_the_same_icu_graphemes_after_non_bmp_text() -> None:
    text = "𠀀👩‍🔬Qwen喵Cloud-v9β\n甲\ufe00乙"
    result = _tokenized(text, tracked_terms=("Qwen喵Cloud-v9β", "甲\ufe00乙", "甲"))

    assert "qwen喵cloud-v9β" in _terms(result)
    assert "甲\ufe00乙" in _terms(result)
    assert "甲" not in _terms(result)


def test_tracked_vocabulary_changes_leave_all_automatic_counts_unchanged() -> None:
    long_term = "z" * 33
    text = f"qwa猫 a猫 中abc 中a alpha, beta 甲甲甲\n{long_term}"
    automatic = _tokenized(text)
    automatic_terms = _terms(automatic)
    vocabularies = (
        (),
        ("a猫", "中a"),
        tuple(sorted(automatic_terms)),
        ("alpha, beta", long_term, "unseen", *sorted(automatic_terms)),
    )

    for vocabulary in vocabularies:
        result = _tokenized(text, tracked_terms=vocabulary)
        automatic_occurrences = Counter(
            occurrence
            for occurrence in result.occurrences
            if occurrence.term in automatic_terms
        )

        assert result.units == automatic.units
        assert automatic_occurrences == Counter(automatic.occurrences)
        ends = [occurrence.end_unit for occurrence in result.occurrences]
        assert ends == sorted(ends)


def test_tracked_terms_share_normalization_and_deduplicate_an_iterable_vocabulary() -> None:
    raw_term = "Ｓtraße\t" + "Ｘ" * 30
    term = "strasse " + "x" * 30
    result = _tokenized(
        f" \t{raw_term}\n{term}",
        tracked_terms=iter((raw_term, term, term.upper(), f" {term} ")),
    )

    assert result.units == 74
    assert _ends(result, term) == [37, 74]


def test_tracked_and_automatic_occurrences_merge_in_effective_unit_order() -> None:
    result = _tokenized(
        "alpha, beta\nfox\nalpha, beta", tracked_terms=("alpha, beta",)
    )

    assert result.units == 21
    assert _ends(result, "alpha, beta") == [9, 21]
    assert _ends(result, "fox") == [12]
    ends = [occurrence.end_unit for occurrence in result.occurrences]
    assert ends == sorted(ends)


@pytest.mark.parametrize(
    "boundary", ["\n", "\r\n", "\r", "\v", "\f", "\x85", "\u2028", "\u2029"]
)
def test_tracked_terms_never_cross_line_breaks(boundary: str) -> None:
    result = _tokenized(
        f"alpha{boundary}beta\nalpha beta", tracked_terms=("alpha beta",)
    )

    assert result.units == 18
    assert _ends(result, "alpha beta") == [18]


def test_multiline_tracked_terms_are_rejected_without_rewriting_them() -> None:
    with pytest.raises(ValueError, match="line breaks"):
        _tokenized("alpha, beta", tracked_terms=("alpha,\nbeta",))


@pytest.mark.parametrize(
    ("text", "partial", "complete", "units", "end"),
    [
        ("甲\ufe00乙", "甲", "甲\ufe00", 2, 1),
        ("alpha👩‍🔬beta", "alpha👩", "alpha👩‍🔬beta", 9, 9),
    ],
)
def test_tracked_terms_require_complete_graphemes(
    text: str, partial: str, complete: str, units: int, end: int
) -> None:
    result = _tokenized(text, tracked_terms=(partial, complete))

    assert result.units == units
    assert partial not in _terms(result)
    assert _ends(result, complete) == [end]


@pytest.mark.parametrize("text", ["++ ++", "👩‍🔬 🙂"])
def test_pure_symbol_tracked_terms_do_not_create_exposure_or_occurrences(
    text: str,
) -> None:
    assert _tokenized(
        text, tracked_terms=("++", "👩‍🔬", "🙂")
    ) == TokenizedText(units=0, occurrences=())


def test_pure_symbol_tracked_terms_do_not_reuse_a_previous_words_clock() -> None:
    text = "fox ++ ++"
    result = _tokenized(text, tracked_terms=("++",))

    assert result == _tokenized(text)
    assert result.occurrences == (TermOccurrence("fox", 3),)


@pytest.mark.parametrize(
    ("value", "attribute", "replacement"),
    [
        (TokenizationParameters(), "max_term_graphemes", 8),
        (TermOccurrence(term="fox", end_unit=3), "term", "cat"),
        (
            TokenizedText(units=3, occurrences=(TermOccurrence("fox", 3),)),
            "units",
            4,
        ),
    ],
)
def test_tokenization_values_are_immutable(
    value: object, attribute: str, replacement: object
) -> None:
    with pytest.raises(FrozenInstanceError):
        setattr(value, attribute, replacement)


def test_tokenized_text_consumes_a_custom_iterable_only_when_advanced() -> None:
    expected = (TermOccurrence("fox", 3), TermOccurrence("cat", 6))
    consumed: list[TermOccurrence] = []

    class Source:
        def __iter__(self):
            for occurrence in expected:
                consumed.append(occurrence)
                yield occurrence

    result = TokenizedText(units=6, occurrences=Source())
    iterator = iter(result.occurrences)
    assert consumed == []

    assert next(iterator) == expected[0]
    assert consumed == [expected[0]]
    assert tuple(iterator) == expected[1:]
    assert consumed == list(expected)


def test_occurrences_are_lazy_and_repeatable_without_repreparing_text(monkeypatch) -> None:
    from aichiver.learning.topic import term_tokens

    atom_calls = []
    emitted = []
    atoms = term_tokens._atoms
    occurrences = term_tokens._occurrences

    def prepare(text):
        atom_calls.append(text)
        return atoms(text)

    def generate(*args):
        for occurrence in occurrences(*args):
            emitted.append(occurrence)
            yield occurrence

    monkeypatch.setattr(term_tokens, "_atoms", prepare)
    monkeypatch.setattr(term_tokens, "_occurrences", generate)
    tokenized = tokenize_text("Fox cat", tracked_terms=("fox cat",))
    assert emitted == []
    first = iter(tokenized.occurrences)
    assert next(first) == TermOccurrence("fox", 3)
    assert len(emitted) < 3
    remaining = tuple(first)
    second = tuple(tokenized.occurrences)
    assert second == (TermOccurrence("fox", 3), *remaining)
    assert atom_calls == ["fox cat"]
    assert len(emitted) == 6
