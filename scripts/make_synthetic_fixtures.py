"""Generate tests/fixtures/play_reviews_synthetic.csv.

Every review is invented. Every name, email, UPI id, phone, PAN and Aadhaar-shaped string
is a planted fake for the PII tests. The column names imitate a typical Play Store export
(reviewId, userName, score, content, at, ...), including identity columns that the
allowlist must drop. Output is deterministic: the same seed always gives the same file.

Run:  uv run python scripts/make_synthetic_fixtures.py
"""

from __future__ import annotations

import csv
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "play_reviews_synthetic.csv"
COLUMNS = [
    "reviewId",
    "userName",
    "userImage",
    "score",
    "title",
    "content",
    "at",
    "appVersion",
    "replyContent",
]
END = datetime(2026, 11, 29, 18, 0, tzinfo=UTC)  # Sunday 29 Nov 2026, 23:30 IST
DAYS = 84  # 12 weeks
VERSIONS = ["5.10.2", "5.11.0", "5.11.4", "5.12.3"]

# (theme, rating range, text). Ratings: complaints 1-2, mixed 3, praise 4-5.
TEMPLATES: dict[str, list[tuple[tuple[int, int], str]]] = {
    "kyc": [
        ((1, 2), "KYC verification is stuck for {n} days even after uploading PAN twice"),
        ((1, 2), "Video KYC keeps failing at the last step, very frustrating"),
        ((1, 2), "Document upload fails every time, account still not active"),
        ((3, 3), "KYC took a week but it finally got approved"),
        ((4, 5), "Smooth onboarding, my account was active in a day"),
    ],
    "money": [
        ((1, 2), "Withdrawal not credited to my bank even after {n} days"),
        ((1, 2), "Added money via UPI but the balance did not update"),
        ((1, 2), "Rs 10,000 is stuck in pending withdrawal since last week"),
        ((1, 2), "Money got deducted but never reached my Groww balance"),
        ((4, 5), "Withdrawals are quick, got my money the same day"),
    ],
    "app": [
        ((1, 2), "App crashes every time I open the portfolio screen"),
        ((1, 2), "OTP never arrives so I cannot log in"),
        ((1, 2), "Very slow after updating to version {ver}"),
        ((3, 3), "Login works now but the app still freezes sometimes"),
        ((4, 5), "The app is smooth and fast after the latest update"),
    ],
    "trading": [
        ((1, 2), "My order got rejected during market hours with no reason"),
        ((1, 2), "Brokerage and other charges are not clearly shown before I trade"),
        ((1, 2), "F&O order executed at a very different price than shown"),
        ((3, 3), "Charts are good but placing orders takes too many taps"),
        ((4, 5), "Orders execute instantly and the charts are great"),
    ],
    "support": [
        ((1, 2), "Customer support never replies to my tickets"),
        ((1, 2), "Support chat closes my issue without solving anything"),
        ((1, 2), "Raised a complaint {n} days ago and still no response"),
        ((1, 2), "Only bots in support, no way to reach a real person"),
        ((4, 5), "Support team solved my problem within an hour, thank you"),
    ],
    "hinglish": [
        ((1, 2), "Paisa withdraw nahi ho raha hai, bahut problem hai"),
        ((1, 2), "App bahut slow hai yaar, kuch karo please"),
        ((1, 2), "KYC kab hoga bhai, {n} din ho gaye"),
        ((1, 2), "Support wale reply hi nahi karte"),
        ((4, 5), "Bahut accha app hai, sab kuch easy hai"),
    ],
}

# Planted fake PII, each in a realistic sentence. All values are made up.
PII_TEXTS = [
    (1, "Call me on 9876543210 to fix my withdrawal"),
    (1, "My number is 98765 43210, nobody from support called back"),
    (2, "Email me at test.user@example.com, the KYC issue is still open"),
    (1, "Sent money to testuser@okaxis but it never showed up"),
    (2, "My PAN ABCDE1234F is verified but KYC is still pending"),
    (2, "Aadhaar 1234 5678 9012 is already linked, why ask again"),
    (1, "Order id 123456789012 was never executed"),
    (2, "Folio 87654321 shows the wrong number of units"),
    (1, "Account XXXX4321 was debited twice for one SIP"),
    (2, "Contact me +91 91234 56789 regarding the stuck refund"),
]

# Text that looks numeric but must NOT be redacted.
SAFE_NUMERIC_TEXTS = [
    (2, "Lost ₹5000 because the app froze for 2 days"),
    (3, "Version 5.12.3 broke the charts but orders still work"),
    (1, "Withdrawal of ₹1,00,000 pending since 12/11/2026"),
    (4, "Good for SIPs, I invest Rs 10,000 every month"),
]


def _timestamp(rng: random.Random, days: int = DAYS) -> datetime:
    return END - timedelta(days=rng.randrange(days), minutes=rng.randrange(24 * 60))


def _row(
    rng: random.Random, index: int, rating: int, text: str, *, recent: bool = False, **overrides
) -> dict:
    # Planted PII and edge-case rows fall in the last 8 weeks, so they are always
    # inside the 12-week window and the tests can count them exactly.
    row = {
        "reviewId": f"syn-{index:04d}",
        "userName": f"Synthetic User {index:03d}",
        "userImage": f"https://example.com/avatars/{index:03d}.png",
        "score": str(rating),
        "title": "",
        "content": text,
        "at": _timestamp(rng, 56 if recent else DAYS).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "appVersion": rng.choice(VERSIONS),
        "replyContent": "Thanks for the feedback, our team will look into it."
        if rng.random() < 0.2
        else "",
    }
    row.update(overrides)
    return row


def build_rows(seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    rows: list[dict] = []
    index = 0

    for _ in range(180):
        theme = rng.choice(list(TEMPLATES))
        (low, high), template = rng.choice(TEMPLATES[theme])
        text = template.format(n=rng.randint(2, 15), ver=rng.choice(VERSIONS))
        index += 1
        rows.append(_row(rng, index, rng.randint(low, high), text))

    for rating, text in PII_TEXTS + SAFE_NUMERIC_TEXTS:
        index += 1
        rows.append(_row(rng, index, rating, text, recent=True))

    # Edge cases from Docs/edge-cases.md.
    edge_rows = [
        (dict(score="5 stars"), 5, "Best investing app I have used"),  # ING-07
        (dict(score="0"), 1, "Rating out of range, should be skipped"),  # ING-07
        (dict(score="4.5"), 4, "Half stars should be skipped"),  # ING-07
        ({}, 3, ""),  # ING-12 empty text
        ({}, 5, "👍👍👍"),  # ING-13 emoji only
        ({}, 4, "Fast &amp; simple, really like it"),  # ING-19 HTML entity
        (dict(title="Call 98765 43210"), 1, "Please call me back about my refund"),  # PII-02
        (dict(at="2026-11-29T20:00:00Z"), 2, "Withdrawal failed late on Sunday night"),  # ING-09
        ({}, 1, "ऐप में पैसे निकालने में बहुत देर लगती है"),  # Devanagari
        (dict(reviewId=""), 3, "This export row has no review id"),  # ING-16
    ]
    for overrides, rating, text in edge_rows:
        index += 1
        rows.append(_row(rng, index, rating, text, recent=True, **overrides))

    rows.sort(key=lambda r: (r["at"], r["reviewId"]))
    return rows


def main() -> None:
    rows = build_rows()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        f.write("# SYNTHETIC: invented reviews and fake PII for tests. Not real data.\n")
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
