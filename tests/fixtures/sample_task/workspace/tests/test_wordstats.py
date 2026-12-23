from wordstats import top_words, words


def test_words_splits_on_any_whitespace():
    assert words("a  b\tc\nd") == ["a", "b", "c", "d"]


def test_words_ignores_case():
    assert words("The the THE") == ["the", "the", "the"]


def test_top_words_breaks_ties_alphabetically():
    assert top_words("b a c a b", 3) == [("a", 2), ("b", 2), ("c", 1)]


def test_top_words_empty():
    assert top_words("", 5) == []
