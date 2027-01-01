"""Check the overlap measurements without recordings or models."""

import random

from scripts.check_overlap import BACKCHANNEL, examine, measure, time_mask


def test_overlap_is_between_people_and_independent_of_word_order():
    rng = random.Random(20270101)
    for _ in range(1000):
        ref = []
        for _ in range(rng.randrange(35)):
            start = rng.randrange(99)
            ref.append((start, rng.randrange(start + 1, 101), rng.choice("ABCD"), "word", None))
        people = [len({s for a, b, s, *_ in ref if a <= t < b}) for t in range(100)]
        expected = [n >= 2 for n in people]
        counts = examine(ref)
        assert time_mask(ref)[:100].tolist() == expected
        assert counts["ms"] == sum(expected)
        assert counts["three_ms"] == sum(n >= 3 for n in people)
        assert counts["0_short"] == sum(v and (not i or not expected[i - 1]) for i, v in enumerate(expected))
        rng.shuffle(ref)
        assert examine(ref) == counts


def test_bout_boundaries_and_backchannel_label_are_independent_of_reply_word():
    ref = [(0, 600, "A", "yes", "inform"), (0, 100, "B", "hmm", BACKCHANNEL), (200, 300, "C", "we", None)]
    counts = examine(ref)
    assert counts["0_short"] == 2
    assert counts["100_long"] == counts["100_long_back"] == 1
    assert counts["reply"] == counts["back"] == counts["unlabelled"] == 1
    assert counts["both"] == 0


def test_reprocessing_a_cut_is_not_credit_for_recognizing_the_word():
    ref = [(0, 100, "A", "yes"), (50, 150, "B", "yes")]
    pieces = [(0, bytes(100 * 32)), (100, bytes(100 * 32))]
    truth = time_mask(ref)
    scores = measure(ref, [(0, 100, "yes", "asr")], pieces, {"live": truth})
    assert scores["heavy"] == scores["overlap"] == 2
    assert scores["overlap_hit"] == 1
    assert scores["live_packets"] == 1
    assert scores["live_covered"] == 0  # missed word's midpoint belongs to the next cut
    assert measure([ref[0], (51, 150, "B", "no")], [], pieces, {})["overlap"] == 0
