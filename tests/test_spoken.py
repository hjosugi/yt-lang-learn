"""The viewer sees the source unmodified, with a short translation on its own clock."""

import random
from types import SimpleNamespace

import pytest

from ytll import localmt, spoken
from ytll.text import Unit


@pytest.mark.parametrize(
    "before,line,expected",
    [
        ("Should we get some beers?", "Another round?", "もう一杯？"),
        ("We won the match!", "Another round?", "もう一戦？"),
        ("Would you like more coffee?", "I’m good.", "ううん、大丈夫。"),
        ("How's it going?", "I'm good.", "元気だよ。"),
        ("You wanna try this?", "I’m down!", "いいよ、やろう！"),
        ("Can you revive me?", "I'm down!", "ダウンした！"),
        ("I bought you a gift.", "That's really sweet.", "わあ、すてき！"),
        ("Try the dessert.", "That's really sweet.", "すごく甘い！"),
        ("We're out of ammo.", "We're so cooked.", "もう詰んだ。"),
        ("That meme again.", "I'm dying!", "笑い死にしそう！"),
        ("I just adopted a puppy.", "You did?", "そうなの？"),
        ("", "Are you kidding me?", "冗談でしょ？"),
    ],
)
def test_contextual_replies(before, line, expected):
    prev = Unit(0, 1400, before)
    current = Unit(1800, 2500, line)
    model = localmt.Japanese()
    model.translate = lambda _: pytest.fail("These complete expressions need no inference")
    assert model.nearby([current], prev) == [(current, expected)]


@pytest.mark.parametrize(
    "before,line",
    [
        ("It's a game about beer.", "Another round?"),
        ("I lost my keys.", "Another round?"),
        ("I can beat this game.", "You can?"),
        ("Check your health bar.", "Another round?"),
        ("They served the cake.", "How sweet is it?"),
        ("I have a gift.", "How sweet?"),
        ("Wanna play?", "I'm down to my last dollar."),
        ("How are you?", "I'm good at this."),
        ("I lost my keys.", "I see them."),
        ("", "You did it!"),
        ("", "My bad habit is back."),
        ("", "You got this from me."),
        ("", "Another round?"),
        ("", ""),
    ],
)
def test_uncertain_or_partial_expressions_stay_with_model(before, line):
    assert spoken.reply(line, before) is None


@pytest.mark.parametrize(
    "line,expanded",
    [
        ("I got you some flowers.", "I prepared some flowers for you."),
        ("She got me two tickets!", "She prepared two tickets for me!"),
        ("Hello. | I got him a drink.", "Hello. | I prepared a drink for him."),
        ("I dunno why. | Lemme see.", "I don't know why. | Let me see."),
        ("We shoulda left.", "We should have left."),
    ],
)
def test_model_input_preserves_who_is_giving_to_whom_and_expands_each_turn(line, expanded):
    assert spoken.model_input(line) == expanded


@pytest.mark.parametrize(
    "line",
    ["I got you.", "I got you a little worried.", "I got some flowers from you.", "I got you a drink?"],
)
def test_no_rewrite_of_a_different_meaning(line):
    assert spoken.model_input(line) == line


def test_neighbours_obey_time_and_do_not_leak_across_batches():
    model = localmt.Japanese()
    model._infer = lambda units: [(u, "モデル") for u in units]
    current = Unit(4000, 4700, "Another round?")
    for end, text, tr in [
        (1500, "At the pub.", "もう一杯？"),
        (1499, "At the pub.", "モデル"),
        (3800, "We won the game.", "もう一戦？"),
        (4001, "We won the game.", "モデル"),
    ]:
        assert model.nearby([current], Unit(0, end, text)) == [(current, tr)]
    # A following line should not displace the preceding question at a batch boundary.
    other = Unit(4800, 5900, "The music stopped.")
    assert model.nearby([current, other], Unit(3000, 3800, "Some wine?")) == [
        (current, "もう一杯？"),
        (other, "モデル"),
    ]


def test_an_alternate_beam_retains_both_sides_without_a_second_inference():
    model = localmt.Japanese()
    model.source = SimpleNamespace(encode=lambda s, out_type: [s])
    model.target = SimpleNamespace(decode=lambda tokens: tokens[0])
    calls = []

    def infer(batch, **kwargs):
        calls.append(batch)
        assert kwargs["num_hypotheses"] == kwargs["beam_size"] == 3
        return [SimpleNamespace(hypotheses=[["先の文だけ"], ["先の文だけ｜⁇"], ["分からないよ｜私も"]])]

    model.model = SimpleNamespace(translate_batch=infer)
    a = Unit(0, 1000, "I dunno why.")
    b = Unit(1000, 2200, "Me neither.")
    assert model.nearby([a, b]) == [(a, "分からないよ"), (b, "私も")]
    assert calls == [[["I don't know why. | Me neither.", "</s>"]]]
    assert a.text == "I dunno why."
    assert model.nearby([b], a) == [(b, "私も")]
    assert len(calls) == 1


def test_missing_divider_or_more_than_one_never_assigns_both_words_to_one_speaker():
    rng = random.Random(20270101)
    model = localmt.Japanese()

    def translate(batch):
        return [
            (
                u,
                rng.choice(["左", "左||右", "左|", "|右", "左|⁇", "左｜右"])
                if " | " in u.text
                else {"Left.": "左", "Right.": "右"}[u.text],
            )
            for u in batch
        ]

    model.translate = translate
    lines = [Unit(i * 1000, i * 1000 + 950, ("Left.", "Right.", "My bad.")[i % 3]) for i in range(1200)]
    assert model.nearby([]) == []
    expected = {"Left.": "左", "Right.": "右", "My bad.": "ごめん、私のミス。"}
    for _ in range(24):
        at = rng.randrange(len(lines))
        batch = lines[at : at + rng.randint(1, 400)]
        assert model.nearby(batch, lines[at - 1] if at else None) == [(u, expected[u.text]) for u in batch]
