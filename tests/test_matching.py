"""Regression tests for matching. Every false match we met becomes a case here.
Run:  python -m pytest tests   (or:  python tests/test_matching.py)"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from watcher import norm, text_match


def want(artist, title, various=False):
    artists = [artist]
    return {"artist": artist, "title": title, "title_n": norm(title),
            "artists_n": [norm(a) for a in artists], "various": various}


# (artist, title, store listing text, should match?, why)
CASES = [
    ("Gorillaz", "Plastic Beach", "Gorillaz - Plastic Beach (2LP, vinyl)", True, "plain match"),
    ("Gorillaz", "Gorillaz", "Gorillaz - The Fall", False, "self-titled must not match other album"),
    ("Gorillaz", "Gorillaz", "Gorillaz - Gorillaz (LP, 180g, reissue)", True, "self-titled with edition words"),
    ("Raekwon", "Only Built 4 Cuban Linx", "Raekwon - Only Built 4 Cuban Linx... Pt. II", False, "sequel"),
    ("Raekwon", "Only Built 4 Cuban Linx", "Raekwon - Only Built 4 Cuban Linx (Instrumentals)", False, "instrumentals"),
    ("Nancy & Lee", "Nancy & Lee", "Nancy & Lee Again", False, "sequel word 'Again'"),
    ("Dan Deacon", "Spiderman of the Rings", "Dan Deacon - Spiderman of the Rings", True, "confirmed in stock at Le Vacarme"),
    ("Madvillain", "Madvillainy", "Madvillain - Madvillainy 2xLP", True, "confirmed at La Rama"),
    ("Beyoncé", "Lemonade", "Beyonce - Lemonade", True, "accents"),
    ("Tribe", "Jazz", "Various - A Tribute To Tribe Jazz", False, "tribute"),
]


def test_cases():
    bad = []
    for artist, title, text, expected, why in CASES:
        got = text_match(want(artist, title), text)
        if got != expected:
            bad.append(f"{artist} - {title!r} vs {text!r}: expected {expected} ({why}), got {got}")
    assert not bad, "\n".join(bad)


if __name__ == "__main__":
    test_cases()
    print(f"all {len(CASES)} matching cases pass")
