"""LengthTarget: ratio or absolute word-count length specs (design §2.2)."""

import pytest

from doccondenser.domain.models import LengthKind, LengthTarget


class TestFromRatio:
    def test_accepts_known_ratios(self):
        for value in (5, 10, 20):
            target = LengthTarget.from_ratio(value)
            assert target.kind is LengthKind.RATIO
            assert target.value == value
            assert target.tag == f"{value}x"

    def test_rejects_unknown_ratio(self):
        with pytest.raises(ValueError):
            LengthTarget.from_ratio(7)


class TestFromWords:
    def test_accepts_word_counts(self):
        target = LengthTarget.from_words(300)
        assert target.kind is LengthKind.WORDS
        assert target.value == 300
        assert target.tag == "300w"

    @pytest.mark.parametrize("bad", (5, 19, 10001, 0, -1))
    def test_rejects_out_of_range(self, bad):
        with pytest.raises(ValueError):
            LengthTarget.from_words(bad)


class TestTargetWords:
    def test_ratio_target_divides(self):
        assert LengthTarget.from_ratio(10).target_words(500) == 50

    def test_ratio_target_has_floor(self):
        assert LengthTarget.from_ratio(20).target_words(100) == 10

    def test_ratio_target_rounds(self):
        assert LengthTarget.from_ratio(5).target_words(112) == 22

    def test_words_target_ignores_source_length(self):
        assert LengthTarget.from_words(300).target_words(10_000) == 300
