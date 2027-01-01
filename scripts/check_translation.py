"""Compare literal and adjacent-sentence translations on the installed model, offline."""

from ytll import localmt
from ytll.text import Unit

EXAMPLES = [
    ("These drinks are strong.", "More shots!"),
    ("Enemies nearby.", "More shots!"),
    ("At the bar.", "Another round?"),
    ("We lost the match.", "Another round?"),
    ("I love this cake.", "How sweet!"),
    ("He gave you flowers.", "How sweet!"),
    ("He told a joke.", "That killed me."),
    ("I have no health left.", "That killed me."),
    ("We are at the bar.", "Shots, shots, everybody!"),
    ("Meet my wife.", "Glory, right?"),
    ("My computer froze.", "It crashed."),
    ("The car went off the road.", "It crashed."),
    ("Wanna play with us?", "I'm down."),
    ("Can you revive me?", "I'm down."),
    ("It's your birthday.", "I got you some flowers."),
    ("The concert is tomorrow.", "She got me two tickets."),
    ("Where is he?", "I dunno why he left."),
]


def main():
    if not localmt.installed():
        raise SystemExit("英日モデルが未導入です。取得は行いません。")
    model = localmt.Japanese()
    print("直前の発言\t対象\t単独\t直前の発言あり")
    for context, line in EXAMPLES:
        prior = Unit(0, 1500, context)
        now = Unit(1700, 3000, line)
        literal = model.translate([now])[0][1]
        together = model.nearby([now], prior)[0][1]
        print(context, line, literal, together, sep="\t")


if __name__ == "__main__":
    main()
