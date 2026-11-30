"""PII redaction patterns (architecture §6). All values are fake."""

import pytest

from groww_pulse.privacy.scrub import REDACTED, lint, scrub


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Call 9876543210 now", "phone"),
        ("ping +91 91234 56789", "phone"),
        ("mail test.user@example.com", "email"),
        ("paid testuser@okaxis", "upi_id"),
        ("PAN ABCDE1234F", "pan"),
        ("Aadhaar 1234 5678 9012", "aadhaar_like"),
        ("demat IN30012345678901", "demat_id"),
        ("see https://example.com/x", "url"),
        ("see www.example.com", "url"),
        ("ask @SomeHandle", "handle"),
        ("Order id: AB12345", "reference_id"),
    ],
)
def test_each_pattern_redacts(text, kind):
    result = scrub(text)
    assert [h.kind for h in result.hits] == [kind]
    assert REDACTED in result.text
    assert lint(result.text) == []


@pytest.mark.parametrize("text", ["98765 43210", "98-7654-3210", "9 8 7 6 5 4 3 2 1 0"])
def test_PII_03_phone_with_separators(text):
    assert scrub(f"call {text} pls").text == f"call {REDACTED} pls"


@pytest.mark.parametrize("text", ["XXXX1234", "****5678", "xx-123456"])
def test_PII_06_masked_account_numbers(text):
    assert scrub(text).text == REDACTED


@pytest.mark.parametrize(
    "text",
    [
        "Lost ₹5000",
        "₹1,00,000 stuck",
        "Rs 10,000 every month",
        "Rs 100000000 portfolio",
        "100000000 rupees",
        "INR 250000000",
        "Rs 9876543210",
    ],
)
def test_PII_07_rupee_amounts_are_not_redacted(text):
    assert scrub(text).hits == ()


@pytest.mark.parametrize("text", ["INE002A01018", "RELIANCE", "NIFTY50"])
def test_PII_08_isin_and_symbols_are_not_redacted(text):
    assert scrub(f"bought {text} today").hits == ()


@pytest.mark.parametrize(
    "text",
    [
        "2 days",
        "version 5.12.3",
        "on 12/11/2026",
        "at 10:30",
        "account 2 years old",
        "order 5 times",
    ],
)
def test_PII_09_versions_dates_and_small_numbers_are_not_redacted(text):
    assert scrub(text).hits == ()


def test_PII_10_twelve_digit_order_number_is_redacted():
    assert scrub("order 123456789012 failed").text == f"order {REDACTED} failed"
    assert scrub("ref 123456789012").hits


@pytest.mark.parametrize(
    "text", ["folio 87654321", "Folio no. 12345678/90", "client id 1208160012"]
)
def test_PII_11_folio_and_client_ids_are_redacted(text):
    result = scrub(text)
    assert result.hits
    assert lint(result.text) == []


def test_PII_11_long_digit_runs_are_redacted():
    assert scrub("ticket 1234567890123456").hits
    assert scrub("my id 123456789").hits


def test_PII_12_upi_id_inside_email_shape_is_one_hit():
    result = scrub("send to name@okaxis or name@example.com")
    assert result.text == f"send to {REDACTED} or {REDACTED}"


def test_digits_inside_hashes_are_not_redacted():
    assert scrub("key a3f912345678901bcd9876543210ef").hits == ()


def test_hits_never_hold_matched_text():
    hit = scrub("Call 9876543210").hits[0]
    assert set(vars(hit)) == {"kind", "start", "end"}


def test_empty_and_none():
    assert scrub(None).text == ""
    assert lint("") == []
