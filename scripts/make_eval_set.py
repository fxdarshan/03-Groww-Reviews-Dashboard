"""Generate tests/eval/classify_labeled.csv: a synthetic labeled set for `pulse eval classify`.

Every review is invented; none is copied from real data. Labels use the reference
taxonomy ids (config/themes.reference.yaml, option C in the implementation plan), and a
share of rows exercise the inclusion rules for overlaps (marked `rule` in the id). An empty
`expected_theme` means the review should stay unassigned. Output is deterministic.

Run:  uv run python scripts/make_eval_set.py
"""

# ruff: noqa: E501  (data tables: one review per line reads best)

from __future__ import annotations

import csv
import random
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "eval" / "classify_labeled.csv"

# (theme, rating range, core sentences). Each core sentence gets one or two frames.
CORE: dict[str, tuple[tuple[int, int], list[str]]] = {
    "app_trading_reliability": (
        (1, 3),
        [
            "the app crashes every time I open the portfolio screen after the latest update",
            "login keeps failing because the OTP never arrives on my phone",
            "charts freeze during market hours and the prices lag behind by several seconds",
            "my stop loss order did not trigger even though the price crossed the level",
            "on expiry day the option chain would not load at all for the whole morning",
            "the app becomes very slow when the market opens and buttons stop responding",
            "after the new update the watchlist shows blank screens and an error message",
            "orders get stuck in pending state and the app shows a server error",
            "please add more drawing tools on the chart and allow bigger watchlists",
            "position screen does not refresh so I cannot square off my intraday trade in time",
        ],
    ),
    "money_account": (
        (1, 2),
        [
            "my withdrawal request has been processing for five days and the money is not in my bank",
            "I added money through the bank but the balance never updated in the app",
            "the refund for my cancelled IPO application has still not come back to my account",
            "KYC verification is stuck for two weeks even after uploading my PAN again",
            "I cannot link my new bank account because verification fails every time",
            "money sent for US stocks is pending for a week with no clear status",
            "account opening was rejected without any reason after I finished the documents",
            "an amount was debited from my bank but never credited to my trading balance",
            "they blocked my funds and I feel this is a fraud with my hard earned money",
            "the bank mandate for my SIP fails and the amount gets deducted twice",
        ],
    ),
    "customer_support": (
        (1, 2),
        [
            "customer support never replies to my emails and the tickets close automatically",
            "the chat support only sends copy paste answers that do not address my question",
            "there is no phone number to call and the help section goes in circles",
            "every time I contact customer care they ask me to wait forty eight hours",
            "support agents keep transferring my chat and nobody actually solves anything",
            "the help desk marked my complaint as resolved without even reading it",
            "worst customer service I have seen, the bot cannot understand simple questions",
            "I raised a ticket a month ago and still have not received a single response",
        ],
    ),
    "charges_fees": (
        (1, 3),
        [
            "brokerage charges are much higher than other brokers for intraday trading",
            "there are hidden charges on every order that are not shown before buying",
            "they started charging an annual maintenance fee without informing users",
            "the GST and other fees on small trades eat up all my profit",
            "charges for options trading went up suddenly and nobody explained why",
            "the cost of each sell order is too high for small investors like me",
            "a penalty fee was charged on my account and I do not know the reason",
            "pricing is no longer competitive since other apps charge zero brokerage",
        ],
    ),
    "ease_of_use": (
        (4, 5),
        [
            "very simple and clean interface, perfect for beginners like me",
            "investing in mutual funds through SIP is smooth and easy to track",
            "user friendly design, I understood everything within a few minutes",
            "the layout is neat and finding any stock or fund is quick",
            "best app for a first time investor, everything is explained clearly",
            "starting a SIP took only two taps and the dashboard is easy to read",
            "smooth experience overall, the portfolio view is clear and simple",
            "I like how easy it is to compare mutual funds before investing",
        ],
    ),
}

FRAMES = {
    "low": ["{s}.", "Really disappointed, {s}.", "{s}. Please fix this soon."],
    "high": ["{s}.", "Great work team, {s}.", "{s}. Keep it up."],
}

# Overlap cases for the inclusion rules: (expected theme, rating, text).
RULES: list[tuple[str, int, str]] = [
    # A technical failure wins over the feature it happened in.
    (
        "app_trading_reliability",
        1,
        "My buy order failed because the app hung right at market open, lost a good entry price.",
    ),
    (
        "app_trading_reliability",
        2,
        "Could not exit my option position because the app froze on the order screen during expiry.",
    ),
    (
        "app_trading_reliability",
        2,
        "The SIP page keeps crashing whenever I try to change the amount, please fix the bug.",
    ),
    # The root problem wins over the follow-up.
    (
        "money_account",
        1,
        "My withdrawal is stuck for a week and customer support has not replied to any of my tickets.",
    ),
    (
        "money_account",
        1,
        "KYC is pending for a month and the support chat just keeps saying wait for some more days.",
    ),
    (
        "money_account",
        1,
        "Money was debited but not added to my balance, and customer care gives no useful answer.",
    ),
    # Support only when the support experience is the main complaint.
    (
        "customer_support",
        1,
        "The problem itself was small but support took three weeks and five tickets to answer once.",
    ),
    (
        "customer_support",
        2,
        "I only had a simple question about reports, yet nobody from support ever answered it.",
    ),
    # Cost is the main point, even when trading is mentioned.
    (
        "charges_fees",
        2,
        "Trading is fine but the brokerage on every intraday order is far too high compared to others.",
    ),
    (
        "charges_fees",
        2,
        "I trade options daily and the hidden charges per order add up to a big amount monthly.",
    ),
    # Praise that names a problem goes to that problem.
    (
        "app_trading_reliability",
        3,
        "Nice simple app overall but the charts lag badly during market hours every single day.",
    ),
    (
        "charges_fees",
        3,
        "Easy to use and clean, but the brokerage charges are higher than most other apps.",
    ),
    (
        "money_account",
        3,
        "Good app for beginners, however my withdrawals always take three days to reach the bank.",
    ),
]

# Should stay unassigned: vague anger, off-topic or contentless text.
UNASSIGNED: list[tuple[int, str]] = [
    (1, "Worst app ever, do not install this under any circumstances whatsoever."),
    (1, "Totally useless and a complete waste of time for everyone who uses it."),
    (1, "Very bad experience, I am deleting this right now and never coming back."),
    (5, "Good app good app good app, nice nice nice and very good."),
    (5, "Five stars from my side, keep growing and all the best to the team."),
    (4, "Nice, I installed it yesterday and will write a proper review later on."),
    (3, "It is okay I guess, nothing special to say about it at the moment."),
    (1, "Bad bad bad, not happy at all with this one, really bad."),
    (2, "I expected much more after seeing all the advertisements on television."),
    (5, "My friend suggested this and I think it is good for everyone overall."),
    (3, "Average app, could be better, could be worse, who knows really."),
    (1, "Pathetic, simply pathetic, there is nothing more to say about this."),
]


def main() -> None:
    rng = random.Random(42)
    rows: list[tuple[str, int, str, str]] = []
    for theme, ((low, high), sentences) in CORE.items():
        frames = FRAMES["high" if low >= 4 else "low"]
        for i, sentence in enumerate(sentences):
            for j, frame in enumerate(rng.sample(frames, 2)):
                text = frame.format(s=sentence)
                text = text[0].upper() + text[1:]
                rows.append((f"{theme[:4]}-{i:02d}{j}", rng.randint(low, high), text, theme))
    rows += [(f"rule-{i:02d}", r, t, th) for i, (th, r, t) in enumerate(RULES)]
    rows += [(f"none-{i:02d}", r, t, "") for i, (r, t) in enumerate(UNASSIGNED)]
    rng.shuffle(rows)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        fh.write("# SYNTHETIC: invented reviews labeled with config/themes.reference.yaml ids.\n")
        fh.write("# Regenerate with: uv run python scripts/make_eval_set.py\n")
        writer = csv.writer(fh)
        writer.writerow(["id", "rating", "text", "expected_theme"])
        writer.writerows(rows)
    print(f"Wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
