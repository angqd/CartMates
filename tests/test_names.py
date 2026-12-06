"""short_name and the option lines: table-driven, because the parsing has edge cases."""
import pytest

from cartmates.domain.queue import rupees
from cartmates.swiggy.names import option_lines, short_name

NAMES = [
    ("SuperYou 10g Protein Multigrain Chips - Pudina (No Palm oil, Baked not fried)",
     "SuperYou 10g Protein Multigrain Chips - Pudina"),
    ("SuperYou 10g Protein Wafer Bar - Strawberry Creme (Made with Atta & Jowar. No Added Sugar. No Trans Fat…",
     "SuperYou 10g Protein Wafer Bar - Strawberry Creme"),  # cut off by Swiggy, never closed
    ("NOICE High Protein Eggs (Nut & Bean Feed)", "NOICE High Protein Eggs (Nut & Bean Feed)"),
    ("NESCAFÉ Classic Instant Coffee | 100% Pure Coffee", "NESCAFÉ Classic Instant Coffee"),
    ("Tata Gold Chicory Mix With Strong Taste (Not Fried)", "Tata Gold Chicory Mix With Strong Taste (Not Fried)"),
    ("Tata Gold Chicory Mix With Strong Taste (Strong Taste, Not Fried, Rich)", "Tata Gold Chicory Mix With Strong Taste"),
    ("Amul Taaza Toned Milk (Lactose Free)", "Amul Taaza Toned Milk (Lactose Free)"),
    ("Coca-Cola Zero (Sugar Free)", "Coca-Cola Zero (Sugar Free)"),
    ("Aashirvaad Atta (Gluten Free)", "Aashirvaad Atta (Gluten Free)"),
    ("Epigamia Greek Yogurt (No Added Sugar)", "Epigamia Greek Yogurt (No Added Sugar)"),
    ("Lays Chips (Masala Munch)", "Lays Chips (Masala Munch)"),
    ("Amul Gold Full Cream Milk (4.5% Fat)", "Amul Gold Full Cream Milk (4.5% Fat)"),
    ("Fortune Oil (Pack of 1.5 L)", "Fortune Oil (Pack of 1.5 L)"),
    ("Lays Chips (Baked)", "Lays Chips (Baked)"),
    ("SuperYou Protein Chips | 13g protein | Multigrain, No Palm oil, Baked", "SuperYou Protein Chips"),
    ("Amul Taaza Toned Milk", "Amul Taaza Toned Milk"),
    ("Mother Dairy Curd (Cup) (Probiotic, No Added Sugar)", "Mother Dairy Curd (Cup)"),
    ("Yoga Bar Oats (NO PRESERVATIVES)", "Yoga Bar Oats (NO PRESERVATIVES)"),
    ("Brown Bread (Sliced) 400 g", "Brown Bread (Sliced) 400 g"),  # parentheses in the middle stay
    ("  Lays   Classic  Salted  ", "Lays Classic Salted"),
    ("(No Palm oil)", "(No Palm oil)"),  # never shortened to nothing
]


@pytest.mark.parametrize("raw,expected", NAMES)
def test_short_name(raw, expected):
    assert short_name(raw) == expected


def opt(name, size="40 g", price=3600):
    return {"name": name, "size": size, "price": price}


def test_option_lines_carry_every_full_short_name():
    a = opt("The Health Factory Burger Bun (Zero Maida)", "120 g", 4000)
    b = opt("Baker's Loaf Zero Maida No Palm Oil Burger Buns (Rich in fibre, Soft)", "200 g", 5500)
    assert option_lines([a, b], rupees) == ("1) The Health Factory Burger Bun (Zero Maida) · 120 g · ₹40\n"
                                            "2) Baker's Loaf Zero Maida No Palm Oil Burger Buns · 200 g · ₹55")
