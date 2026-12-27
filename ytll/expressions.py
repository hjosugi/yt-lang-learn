"""Listening cues, not phonetic transcriptions. No assertion about the audio of a given speaker."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate


@dataclass(frozen=True)
class Expression:
    forms: str
    meaning: str
    hint: str

    @property
    def name(self) -> str:
        return self.forms.split("|")[0]


# A sound can have multiple spellings. Group these together across videos.
PHRASES = [
    Expression(
        "you know|y'know|ya know|yknow",
        "ほら、あのさ／わかるでしょ",
        "you が短くなり、y'know と続くことがある。前後の間にも注目。",
    ),
    Expression(
        "I guess", "たぶん〜かな／まあ、そうかも", "I は短く、guess の g と最後の s を手がかりにする。"
    ),
    Expression("I mean", "というか、つまり", "言い直す直前の短い I と、長めに伸びる mean に注目。"),
    Expression(
        "I don't know|I dunno|I dont know|dunno",
        "わからない／どうだろう",
        "don't の t が弱まり I dunno のようにつながることがある。",
    ),
    Expression(
        "what do you mean|whaddaya mean|what d'you mean",
        "どういうこと？",
        "what do you はひと続きになりやすい。強い mean からさかのぼって聞く。",
    ),
    Expression(
        "do you know|d'you know",
        "〜を知ってる？",
        "do you が d'you のように縮むことがある。know の直前を聞く。",
    ),
    Expression("kind of|kinda", "ちょっと／〜みたいな", "of が弱くなり、kinda のように聞こえることがある。"),
    Expression(
        "sort of|sorta", "いわば／どちらかというと", "sort の後に弱い母音だけが残ると、sorta に近くなる。"
    ),
    Expression(
        "going to|gonna",
        "〜するつもり／〜しそう",
        "動詞の前では gonna になることがある。行き先を表す to と区別して聞く。",
    ),
    Expression("want to|wanna", "〜したい", "want と to の t が重なって弱まると wanna に近くなる。"),
    Expression(
        "got to|gotta",
        "〜しなきゃ／〜する機会があった",
        "got to が短い gotta になることがある。意味は前後の時制で判断。",
    ),
    Expression(
        "have to|hafta", "〜しなければ", "have の v が後ろの t の影響で f のように聞こえることがある。"
    ),
    Expression("let me|lemme", "ちょっと〜させて", "let の t が弱まり、lemme とまとまることがある。"),
    Expression(
        "give me|gimme",
        "〜をちょうだい／〜させて",
        "give と me の間の v が弱まり、gimme に近くなることがある。",
    ),
    Expression(
        "a little bit|a lil bit|a lil' bit",
        "ほんの少し",
        "little の t が北米の発音では軽く弾く音になることがある。最後の bit も聞く。",
    ),
    Expression("a lot of|a lotta", "たくさんの", "lot と of がつながって lotta のように聞こえることがある。"),
    Expression(
        "out of|outta", "〜から外へ／〜が切れて", "out と of の境目が弱い outta に注目。続く語で意味を絞る。"
    ),
    Expression(
        "I feel like", "〜な気がする／〜したい気分", "feel の l から like の l へ、切れずに続く音を聞く。"
    ),
    Expression(
        "I was like", "それで私は〜って感じで", "was が弱く、like が目立つ。直後のせりふや反応に注目。"
    ),
    Expression(
        "it's like|it is like",
        "なんか〜みたい／つまり",
        "it's の ts からすぐ like に移る。たとえや言い直しの目印。",
    ),
    Expression("you guys", "みんな、ねえみんな", "you は軽く、guys の母音と語尾の z が目立つ。"),
    Expression(
        "hold on", "ちょっと待って", "hold の d と on がつながる。短い間を置いて次の発言が来るか聞く。"
    ),
    Expression(
        "hang on", "ちょっと待って／しっかりつかまって", "hang の鼻に抜ける音から on までを一息で聞く。"
    ),
    Expression(
        "wait a minute|wait a second|wait a sec",
        "ちょっと待って",
        "wait と a がつながる。最後が minute、second、sec のどれかを聞く。",
    ),
    Expression("by the way", "ところで", "真ん中の the は短い。by と way を手がかりに話題の変化を聞く。"),
    Expression("to be honest", "正直に言うと", "to be は短く、honest は h を読まずに母音から始まる。"),
    Expression(
        "pretty much",
        "ほとんど／大体そんな感じ",
        "pretty の t は軽く弾くことがある。後半の much とセットで聞く。",
    ),
    Expression("no way", "まさか／絶対いやだ", "驚きか拒否かを、way の伸び方と声の上下で聞き分ける。"),
    Expression(
        "my bad", "ごめん、私のミス", "短い my の後の bad が強い。最後の d は聞こえにくいことがある。"
    ),
    Expression(
        "fair enough", "なるほど、それなら納得", "fair の終わりから enough の最初の弱い母音につながる。"
    ),
    Expression(
        "oh my god|oh my gosh",
        "うわ、まさか／なんてこと",
        "my がごく短くなることがある。最後の語と声の高さで感情を聞く。",
    ),
    Expression("right now", "今すぐ／ちょうど今", "right の t を強く出さず now に移ることがある。"),
    Expression("turns out|turned out", "結局〜だった", "turns や turned の語尾が out の母音につながる。"),
    Expression(
        "that's why|that is why",
        "だから〜なんだ",
        "that's の ts から why へ。強い why が理由と結論の境目になる。",
    ),
    Expression(
        "that makes sense|makes sense",
        "なるほど、筋が通る",
        "makes の s と sense の s が重なり、一続きに聞こえやすい。",
    ),
    Expression(
        "would have|would've|woulda",
        "〜しただろうに",
        "have が弱まり would’ve のようになる。後ろの過去分詞も聞く。",
    ),
    Expression(
        "could have|could've|coulda", "〜できたのに／〜だったかも", "could の後ろの弱い音が have の手がかり。"
    ),
    Expression(
        "should have|should've|shoulda",
        "〜すればよかった",
        "should と have がくっつく。後ろの動詞とまとめて聞く。",
    ),
    Expression(
        "used to", "以前はよく〜した", "過去の習慣では used の d は目立たず、続く to も短くなりやすい。"
    ),
    Expression(
        "I would|I'd",
        "私なら〜する／以前はよく〜した",
        "I'd なら最後の短い d を聞く。I had の短縮にもなるので後ろの動詞を確認。",
    ),
    Expression(
        "a couple of|a couple", "二つほど／いくつか", "couple の最初に強さがあり、of はごく短くなる。"
    ),
    Expression("go ahead", "どうぞ、先に進めて", "go から ahead の弱い最初の母音へ切れずにつながる。"),
    Expression(
        "figure it out",
        "解き明かす、なんとかする",
        "figure の語尾と it、it と out が続く。強く聞こえる out を探す。",
    ),
    Expression(
        "are you kidding me",
        "冗談でしょ",
        "最初の are you は軽くなりやすい。kidding の強さと最後の me に注目。",
    ),
    Expression(
        "actually", "実は／いや、むしろ", "真ん中の母音が弱まると音節が少なく聞こえる。訂正の前か確認。"
    ),
    Expression(
        "basically",
        "要するに、基本的には",
        "basically の真ん中が短くなる。最初の強い音から最後の ly までを聞く。",
    ),
    Expression(
        "is it working|is this working",
        "ちゃんと動いてる？／これで大丈夫？",
        "Is it の2語が続くところと、working の最初の音を分けて聞く。",
    ),
    Expression(
        "let's see|let me see|lets see|lemme see",
        "ええと、どれどれ／見てみよう",
        "考えながら間を取る一言。let’s の語尾と see の s が続くところに注目。",
    ),
    Expression(
        "a you issue|a you problem",
        "そっちの事情かもね",
        "a と issue や problem の間の you が相手を指す。少し突き放す響きになることがある。",
    ),
    Expression(
        "set up",
        "準備する／設定する／仕組む",
        "set の最後と up の母音がつながるところを聞く。何を準備する話か前後で確かめる。",
    ),
    Expression(
        "never mind|nevermind",
        "やっぱりいいや／気にしないで",
        "言いかけた話を取り消すときにも使う。mind の最後の d は弱くなることがある。",
    ),
    Expression(
        "there we go",
        "よし、できた／ほら、きた",
        "何かがうまくいった直後の一言。there から短い we を経て go に続く。",
    ),
    Expression(
        "what do you think|what d'you think|whaddya think",
        "どう思う？",
        "what do you が短くまとまることがある。最後の think から直前を聞き直す。",
    ),
    Expression(
        "how about|how 'bout|how bout",
        "〜はどう？／〜してみたら？",
        "about の最初の母音が弱くなることがある。how の直後に b が聞こえるか確かめる。",
    ),
    Expression(
        "can you hear me",
        "聞こえてる？",
        "接続確認の一言。最初の can が弱くなると you までが短くまとまる。強く聞こえる hear から前に戻って確かめる。",
    ),
    Expression(
        "what the hell|what the heck",
        "何それ？／一体どういうこと？",
        "驚きや苛立ちの一言。what と最後の強い語の間にある短い the に注目。hell の方が強い。",
    ),
    Expression(
        "come on|c'mon|cmon",
        "ちょっと、頼むよ／ほら、頑張れ",
        "come の最後と on の母音を続けて聞く。声の調子で励ましか不満かが変わる。",
    ),
    Expression(
        "I'm not sure|im not sure",
        "よくわからない／自信がない",
        "not と sure の境で t が目立たないことがある。否定を聞き落とさないようにする。",
    ),
    Expression(
        "messed up|mess up",
        "やらかす／台無しにする",
        "messed の語尾の t と up がつながるところを聞く。最後に up があるか確かめる。",
    ),
]
_BY_FORM = {form.casefold(): item for item in PHRASES for form in item.forms.split("|")}


def _tree(forms) -> str:
    """One pattern for all forms that shares their beginnings, and still prefers the longest."""
    branches: dict[str, list[str]] = {}
    for form in forms:
        if form:
            branches.setdefault(form[0], []).append(form[1:])
    inner = "|".join(re.escape(first) + _tree(rest) for first, rest in branches.items())
    if not inner:
        return ""
    return f"(?:{inner})" + ("?" if "" in forms else "")


_PATTERN = re.compile(r"(?<!\w)" + _tree(sorted(_BY_FORM, key=len, reverse=True)) + r"(?!\w)", re.IGNORECASE)


def matches(line: str):
    """Find longer expressions first. Do not count 'you know' inside 'do you know' twice."""
    normalized = line.replace("’", "'").replace("‘", "'")
    for hit in _PATTERN.finditer(normalized):
        item = _BY_FORM.get(hit[0].casefold())
        if item:
            yield item, line[hit.start() : hit.end()]


def by_line(lines: list[str]) -> list[list]:
    """`matches` for many lines in one pass. No form contains a line end, so none can cross two."""
    found: list[list] = [[] for _ in lines]
    ends = list(accumulate(len(line) + 1 for line in lines))
    row = 0
    text = "\n".join(lines)
    for hit in _PATTERN.finditer(text.replace("’", "'").replace("‘", "'")):
        item = _BY_FORM.get(hit[0].casefold())
        if item:
            row = bisect_right(ends, hit.start(), row)
            found[row].append((item, text[hit.start() : hit.end()]))
    return found
