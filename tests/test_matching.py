"""Regression tests for matching. Every false match we met becomes a case here.
Run:  python -m pytest tests   (or:  python tests/test_matching.py)"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from watcher import norm, text_match, is_vinyl_text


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
    ("Ratatat", "Ratatat", "Ratatat - LP 3 Ratatat", False, "numbered album of a self-titled artist (Le Noise)"),
    ("Ratatat", "Ratatat", "Ratatat - Ratatat (2 LP) Ratatat", True, "self-titled with a format count"),
    ("Weezer", "Weezer", "Weezer - Weezer Vol. 2", False, "numbered album"),
    ("Sufjan Stevens", "Carrie & Lowell", "SUFJAN STEVENS – carrie and lowell live ROCK-INDIE", False,
     "live album of the wanted one (Music Fear Satan)"),
    ("Sufjan Stevens", "Carrie & Lowell", "SUFJAN STEVENS – carrie and lowell – VINYL LP", True, "the studio album"),
    ("Peter Frampton", "Frampton Comes Alive!", "Peter Frampton - Frampton Comes Alive! (2LP)", True, "'alive' is not 'live'"),
    ("Talking Heads", "Live In Rome", "Talking Heads - Live In Rome", True, "'live' is part of the wanted title"),
]

# (listing format/media text, is it vinyl?, why). Applied to wants that are vinyl.
VINYL_CASES = [
    ("Ratatat - LP 3 (CD) CD Electronica", False, "'LP 3' is a title; (CD) is the format (Le Noise)"),
    ("National - Cherry Tree EP (CD) CD Rock", False, "EP in the title, CD in brackets (Le Noise)"),
    ("Puzzle - David Bowie - Let's Dance Accessories", False, "a jigsaw puzzle (Le Noise)"),
    ("LP, Album, Ltd, Num + CD, Album", True, "Discogs LP + CD bundle"),
    ("Gorillaz - Plastic Beach (Vinyle Couleur) (Vinyle Neuf)", True, "plain vinyl"),
    ("Kind Of Blue (CD + Vinyl)", True, "says vinyl"),
    ("Aphex Twin: Drukqs [4xLP] Albums", True, "format count"),
    ("Some Album (Cassette)", False, "cassette"),
    ("Some Album", True, "unknown -> don't exclude"),
]


def test_cases():
    bad = []
    for artist, title, text, expected, why in CASES:
        got = text_match(want(artist, title), text)
        if got != expected:
            bad.append(f"{artist} - {title!r} vs {text!r}: expected {expected} ({why}), got {got}")
    assert not bad, "\n".join(bad)



def test_vinyl_cases():
    bad = [f"{text!r}: expected {exp} ({why})" for text, exp, why in VINYL_CASES
           if is_vinyl_text(text) != exp]
    assert not bad, "\n".join(bad)


if __name__ == "__main__":
    test_cases()
    test_vinyl_cases()
    print(f"all {len(CASES)} matching cases pass")
