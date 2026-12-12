"""The PDF of a trip document, rendered from its snapshot alone (ADR-0015).

Rendering is deterministic: the same snapshot gives the same bytes, because the PDF's
dates come from the snapshot. A file lost or damaged in storage can then be generated
again and checked against the checksum recorded for the original.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fpdf import FPDF

from travel_planner.documents.snapshot import fingerprint

_CATEGORY = {"accommodation": "Stay", "transport": "Transport", "activity": "Activity"}
_STATUS = {
    "confirmed": "Confirmed",
    "in_progress": "Booking in progress (not confirmed)",
    "estimate": "Estimate",
}
# Typographic dashes and quotes, which the built-in font lacks, as their ASCII forms.
_SUBSTITUTES = str.maketrans(
    {chr(0x2014): "-", chr(0x2013): "-", chr(0x2018): "'", chr(0x2019): "'"}
    | {chr(0x201C): '"', chr(0x201D): '"'}
)


def _text(value: object) -> str:
    """Text the PDF's built-in font can show: Latin-1, other characters as '?'."""
    return str(value).translate(_SUBSTITUTES).encode("latin-1", "replace").decode("latin-1")


def _usd(amount: str) -> str:
    return f"{amount} USD"


def _instant(value: str) -> str:
    return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M %z")


class _Document(FPDF):
    def __init__(self, footer: str) -> None:
        super().__init__(format="A4")
        self._footer = footer
        self.set_auto_page_break(auto=True, margin=18)
        self.set_margins(15, 15, 15)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("Helvetica", size=7)
        self.set_text_color(110)
        self.cell(0, 5, _text(f"{self._footer}  |  Page {self.page_no()}/{{nb}}"), align="C")
        self.set_text_color(0)

    def heading(self, text: str) -> None:
        self.ln(3)
        self.set_font("Helvetica", "B", 12)
        self.cell(0, 8, _text(text), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", size=9)

    def line_of_text(self, text: str, *, bold: bool = False) -> None:
        self.set_font("Helvetica", "B" if bold else "", 9)
        self.multi_cell(0, 5, _text(text), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", size=9)


def render(document_id: str, snapshot: dict[str, Any]) -> bytes:
    trip = snapshot["trip"]
    totals = snapshot["totals"]
    taken_at = datetime.fromisoformat(snapshot["taken_at"])
    pdf = _Document(
        f"Document {document_id}  |  Trip information as of {_instant(snapshot['taken_at'])}"
    )
    pdf.set_creation_date(taken_at)
    pdf.set_title(_text(f"Trip summary: {trip['name']}"))
    pdf.set_creator("RSM Travel Planner")
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 16)
    pdf.multi_cell(0, 9, _text(trip["name"]), new_x="LMARGIN", new_y="NEXT")
    pdf.line_of_text(
        f"Trip information as of {_instant(snapshot['taken_at'])} (trip version "
        f"{trip['version']}). Later changes to the trip are not in this document."
    )
    pdf.line_of_text(f"Content fingerprint: {fingerprint(snapshot)}")
    pdf.line_of_text(f"Destinations: {', '.join(trip['destinations'])}")
    pdf.line_of_text(
        f"Dates: {trip['start_date']} to {trip['end_date']}  |  Travelers: {trip['travelers']}"
        f"  |  Budget: {_usd(trip['budget'])}"
    )

    pdf.heading("Itinerary and costs")
    if not snapshot["items"]:
        pdf.line_of_text("The itinerary is empty.")
    for item in snapshot["items"]:
        place = (
            f"{item['origin']} to {item['destination']}" if item["origin"] else item["destination"]
        )
        pdf.line_of_text(
            f"{_instant(item['starts_at'])} - {_instant(item['ends_at'])}  "
            f"{_CATEGORY.get(item['category'], item['category'])}: {item['title']}",
            bold=True,
        )
        detail = (
            f"{place}  |  {item['travelers']} travelers  |  {_usd(item['amount'])}  |  "
            f"{_STATUS[item['status']]}"
        )
        if item["booking_status"]:
            detail += f" (booking {item['booking_status']})"
        if item["status"] == "estimate":
            detail += f"  |  quote valid until {_instant(item['quote_valid_until'])}"
            if item["quote_expired"]:
                detail += " (expired: the price may have changed)"
        pdf.line_of_text(detail)

    pdf.heading("Totals")
    pdf.line_of_text(f"Confirmed: {_usd(totals['confirmed'])}")
    pdf.line_of_text(f"Bookings in progress (not confirmed): {_usd(totals['in_progress'])}")
    pdf.line_of_text(f"Estimates: {_usd(totals['estimated'])}")
    pdf.line_of_text(f"Total: {_usd(totals['total'])}", bold=True)
    if totals["over_budget_by"] is not None:
        pdf.line_of_text(f"Over the budget by {_usd(totals['over_budget_by'])}", bold=True)
    else:
        pdf.line_of_text(f"Remaining budget: {_usd(totals['remaining'])}")
    pdf.line_of_text(f"Share of the budget used: {totals['used_percent']}%")
    pdf.line_of_text("Per traveler: " + ", ".join(_usd(share) for share in totals["per_traveler"]))

    pdf.heading("Booking statuses")
    if not snapshot["bookings"]:
        pdf.line_of_text("Nothing has been requested for booking.")
    for booking in snapshot["bookings"]:
        text = (
            f"{booking['title']} (attempt {booking['attempt']}): {booking['status']}  |  "
            f"{_usd(booking['price'])}  |  reference {booking['client_reference']}"
        )
        if booking["provider_booking_id"]:
            text += f"  |  provider booking {booking['provider_booking_id']}"
        if booking["failure"]:
            text += f"  |  {booking['failure']}"
        if booking["needs_review"]:
            text += "  |  needs manual review"
        pdf.line_of_text(text)

    pdf.heading("How amounts are computed")
    for rule in snapshot["rules"]:
        pdf.line_of_text(f"- {rule}")
    return bytes(pdf.output())
