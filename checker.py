"""Plagiarism checker core logic tailored to FA23-BCS-051.json."""

import heapq
import json
import os
import re

LIMIT = 500
TOP_K = 5


def clean(text: str) -> list[str]:
    """Lowercase text, extract alphanumeric tokens, and drop tokens with digits."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [w for w in words if not any(ch.isdigit() for ch in w)]


def fingerprints(text: str) -> set[tuple[str, str, str]]:
    """Return the set of all consecutive 3-word tuples in the cleaned text."""
    words = clean(text)
    if len(words) < 3:
        return set()
    return {(words[i], words[i + 1], words[i + 2]) for i in range(len(words) - 2)}


def score(a: set, b: set) -> int:
    """Compute 1000 * common // (len(a) + len(b) - common), or 0 if denominator is 0."""
    if not a or not b:
        return 0
    common = len(a & b)
    denom = len(a) + len(b) - common
    if denom == 0:
        return 0
    return (1000 * common) // denom


def compare(prints: list[set], first: int, last: int) -> dict:
    """Compare each report i in [first, last) against j in [i + 1, len(prints))."""
    compared = 0
    flagged = 0
    # Min-heap of (score, -i, -j) keeps the top K pairs with deterministic tie-breaking.
    top_heap: list[tuple[int, int, int]] = []
    total = len(prints)

    for i in range(first, last):
        pi = prints[i]
        for j in range(i + 1, total):
            s = score(pi, prints[j])
            compared += 1
            if s >= LIMIT:
                flagged += 1
            entry = (s, -i, -j)
            if len(top_heap) < TOP_K:
                heapq.heappush(top_heap, entry)
            elif entry > top_heap[0]:
                heapq.heapreplace(top_heap, entry)

    top = [[ -neg_i, -neg_j, s] for s, neg_i, neg_j in sorted(top_heap, reverse=True)]
    return {"compared": compared, "flagged": flagged, "top": top}


if __name__ == "__main__":
    # 1. Unit checks for clean, fingerprints, and score rules
    assert clean("5G covid19 2026 Alpha Beta-Gamma!") == ["alpha", "beta", "gamma"]
    assert fingerprints("a b c d") == {("a", "b", "c"), ("b", "c", "d")}
    assert score(set(), set()) == 0

    # Verify step-by-step arithmetic from FA23-BCS-051.json:
    # A=139, B=138, common=97 -> 1000 * 97 // (139 + 138 - 97) = 538
    a_set = set(range(139))
    b_set = set(range(97)) | set(range(1000, 1000 + (138 - 97)))
    assert score(a_set, b_set) == 538

    # 2. If corpus.py is present, verify against seed=1, reports=60 (and any other examples)
    if os.path.exists(os.path.join(os.path.dirname(__file__), "corpus.py")):
        from corpus import make_reports

        prints = [fingerprints(r) for r in make_reports(1, 60)]
        res = compare(prints, 0, len(prints))
        expected = {
            "compared": 1770,
            "flagged": 1,
            "top": [[30, 39, 538], [24, 26, 369], [3, 4, 323], [4, 43, 315], [10, 53, 183]],
        }
        assert res == expected, f"Mismatch: {res} != {expected}"
        print("Verified seed=1, reports=60:", json.dumps(res))
    else:
        # Synthetic compare() check when corpus.py is not yet in the directory
        synthetic = [
            fingerprints("one two three four five"),
            fingerprints("one two three four five"),
            fingerprints("alpha beta gamma delta"),
        ]
        res = compare(synthetic, 0, len(synthetic))
        assert res["compared"] == 3
        assert res["flagged"] == 1
        assert res["top"][0] == [0, 1, 1000]
        print("Unit self-test passed (place corpus.py here to run seed=1..5 verification).")
