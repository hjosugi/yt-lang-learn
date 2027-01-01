"""Short English turns that literal translation tends to get wrong in conversation."""

import re

# Only match a complete utterance. Never replace a substring of a longer sentence.
_REPLIES = {
    "i see": "なるほど。",
    "i get it": "なるほどね。",
    "that makes sense": "なるほどね。",
    "that explains it": "そういうことか。",
    "i can see why": "それなら納得だね。",
    "fair enough": "まあ、そうだね。",
    "no worries": "気にしないで。",
    "my bad": "ごめん、私のミス。",
    "you got this": "君ならできるよ！",
    "you've got this": "君ならできるよ！",
    "fingers crossed": "うまくいきますように。",
    "hang on a sec": "ちょっと待って。",
    "give me a sec": "ちょっと待って。",
    "gimme a sec": "ちょっと待って。",
    "give me a second": "ちょっと待って。",
    "gimme a second": "ちょっと待って。",
    "be right back": "すぐ戻るね。",
    "i'll be right back": "すぐ戻るね。",
    "here we go again": "また始まったよ。",
    "you're kidding": "うそでしょ？",
    "you've got to be kidding me": "うそでしょ？",
    "that's wild": "それはすごいね。",
    "that's nuts": "それはやばいね。",
    "that cracked me up": "それ、めっちゃ笑った。",
    "i'm cracking up": "笑いが止まらない。",
    "that's hilarious": "めっちゃ面白い！",
    "never mind": "やっぱりいいや。",
    "i dunno": "分かんない。",
    "dunno": "分かんない。",
}
_QUESTIONS = {
    "are you kidding me": "冗談でしょ？",
    "you know what i mean": "言いたいこと分かる？",
    "ya know what i mean": "言いたいこと分かる？",
}

# A short answer alone often has multiple plausible meanings. Require evidence in
# the immediately preceding turn. Conflicting cues leave the choice to the model.
_SENSE_PATTERNS = [
    (
        r"(?:another|one more) round",
        [
            (
                r"beers?|wine|drinks?|(?:at|to|in) (?:the |a )?bar|pub|cocktails?|whisk(?:e)?y|bartender",
                "もう一杯？",
            ),
            (r"match|game|rematch|play again|(?:won|lost) (?:again|this one|that one)", "もう一戦？"),
        ],
    ),
    (
        r"(?:how|so|that(?:'s| is)(?: so| really)?) sweet",
        [
            (r"cake|candy|sugar|syrup|taste|chocolate|dessert|honey|cookies?", "すごく甘い！"),
            (
                r"flowers?|gifts?|present|surprise|thoughtful|helped|cute|adorable|puppy|kitten",
                "わあ、すてき！",
            ),
        ],
    ),
    (
        r"i(?:'m| am) down",
        [
            (r"wanna|want to|join us|up for|let's|how about|you in", "いいよ、やろう！"),
            (r"health|hp|revive|respawn|knocked|got shot|enemy", "ダウンした！"),
            (r"sad|depressed|mood|feeling low", "落ち込んでる。"),
        ],
    ),
    (
        r"(?:i'm dying|that killed me|i'm dead)",
        [
            (r"jokes?|laugh(?:ed|ing)?|funny|hilarious|comedy|meme", "笑い死にしそう！"),
        ],
    ),
    (
        r"(?:i'm|we're|i am|we are) (?:so |totally |absolutely )?cooked",
        [
            (
                r"boss|enemy|enemies|game|hp|seconds? left|time left|lose|lost|no ammo|out of ammo|round|respawn",
                "もう詰んだ。",
            ),
        ],
    ),
    (
        r"(?:it|that) crashed",
        [
            (r"pc|computer|desktop|windows|game|app|software|program|froze", "落ちちゃった。"),
            (r"car|truck|driver|drove|driving|road|highway", "衝突した。"),
        ],
    ),
    (
        r"(?:no )?(?:i'm|i am) good",
        [
            (
                r"would you like|want some|need any|more coffee|another drink|can i get you",
                "ううん、大丈夫。",
            ),
            (r"how are you|how's it going|how are things", "元気だよ。"),
        ],
    ),
]
_SENSES = [
    (re.compile(turn), [(re.compile(r"\b(?:" + cue + r")\b"), tr) for cue, tr in choices])
    for turn, choices in _SENSE_PATTERNS
]


def reply(text: str, previous: str) -> str | None:
    raw = text.strip().replace("’", "'").casefold()
    key = " ".join(raw.rstrip(".!?").replace(",", " ").split())
    if key in _QUESTIONS:
        return _QUESTIONS[key]
    if raw.endswith("?") and re.fullmatch(r"you (?:did|do|are|were|have)", key):
        return "そうなの？"
    if not raw.endswith("?") and key in _REPLIES:
        return _REPLIES[key]
    if raw.endswith("?") and not key.endswith(" round"):
        return None
    if previous:
        previous = previous.casefold().replace("’", "'")
        for turn, choices in _SENSES:
            if turn.fullmatch(key):
                matches = [tr for cue, tr in choices if cue.search(previous)]
                return matches[0] if len(matches) == 1 else None
    return None


# "Got you a gift" is often translated as receiving one. Restrict the rewrite
# to concrete objects, avoiding "got you a little worried" and "got you back".
_GIFT = re.compile(
    r"(I|we|he|she|they|you) got (me|you|him|her|us|them) "
    r"((?:a|an|some|two|three|\d+) (?:new |birthday |christmas )?"
    r"(?:flowers?|roses?|presents?|gifts?|tickets?|drinks?|coffee|tea|water|food|snacks?|sandwich(?:es)?))([.!]*)",
    re.I,
)


def _expand(text: str) -> str:
    if m := _GIFT.fullmatch(text):
        return f"{m[1]} prepared {m[3]} for {m[2]}{m[4]}"
    text = re.sub(r"\bi dunno\b", "I don't know", text, flags=re.I)
    text = re.sub(r"\b(should|could|would)a\b", r"\1 have", text, flags=re.I)
    return re.sub(r"^lemme\s+", "Let me ", text, flags=re.I)


def model_input(text: str) -> str:
    """Expand spoken forms only for inference. The learner still sees the original."""
    return " | ".join(_expand(turn) for turn in text.split(" | "))
