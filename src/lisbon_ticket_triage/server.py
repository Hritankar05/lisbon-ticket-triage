"""FastMCP tools for the Lisbon incident exercise."""

import argparse
import asyncio
import csv
import sqlite3
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

CENT = Decimal("0.01")
PRICE_FACTOR = Decimal("1.20")
UPLIFT_BUDGET_CENTS = 900_000

# Local proximity preferences for the neighbourhood names in the export.
NEARBY = {
    frozenset(pair)
    for pair in [
        ("Alcantara", "Belem"), ("Alcantara", "Estrela"),
        ("Alfama", "Baixa"), ("Alfama", "Graca"),
        ("Bairro Alto", "Chiado"), ("Bairro Alto", "Principe Real"),
        ("Baixa", "Chiado"), ("Estrela", "Principe Real"),
    ]
}


def read_export(path: Path, key: str) -> dict[str, dict[str, str]]:
    records = {}
    with path.open(newline="", encoding="utf-8-sig") as source:
        for record in csv.DictReader(source):
            identifier = record[key]
            if not identifier or identifier in records:
                raise ValueError(f"Missing or duplicate {key} in {path.name}")
            records[identifier] = record
    return records


def lookup(records: dict, identifier: str, kind: str) -> dict:
    try:
        return records[identifier]
    except KeyError:
        raise ToolError(f"Unknown {kind}: {identifier}") from None


def price(record: dict) -> Decimal:
    return Decimal(record["nightly_price"])


def comparable(ticket: dict, listing: dict) -> bool:
    return (
        listing["status"] == "available"
        and listing["available_from"] <= ticket["check_in_date"]
        and listing["available_to"] >= ticket["check_out_date"]
        and int(listing["max_guests"]) >= int(ticket["party_size"])
        and int(listing["bedrooms"]) >= int(ticket["bedrooms"])
        and price(listing) <= PRICE_FACTOR * price(ticket)
    )


def preference(ticket: dict, listing: dict) -> tuple[bool, Decimal, str]:
    areas = frozenset((ticket["neighborhood"], listing["neighborhood"]))
    return len(areas) != 1 and areas not in NEARBY, price(listing), listing["listing_id"]


@contextmanager
def transaction(path: Path):
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def create_server(tickets_path: Path, listings_path: Path, state_path: Path) -> FastMCP:
    tickets = read_export(tickets_path, "reservation_id")
    read_export(listings_path, "listing_id")
    if any(ticket["expected_outcome"] not in {"safety", "rebooking", "refund"} for ticket in tickets.values()):
        raise ValueError("The ticket export must contain a reviewed safety, rebooking, or refund route for every case.")
    with transaction(state_path) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS remedies (
                reservation_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                listing_id TEXT UNIQUE,
                amount TEXT,
                uplift_cents INTEGER NOT NULL DEFAULT 0
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS host_messages (
                reservation_id TEXT NOT NULL,
                message TEXT NOT NULL,
                PRIMARY KEY (reservation_id, message)
            )
        """)

    mcp = FastMCP("Lisbon Guest Support")

    def normal_ticket(reservation_id: str) -> dict:
        ticket = lookup(tickets, reservation_id, "reservation")
        if ticket["expected_outcome"] == "safety":
            raise ToolError("Safety case. Use handoff_to_safety_agent. A live agent owns any later remedy.")
        return ticket

    def candidates(db: sqlite3.Connection, ticket: dict) -> list[dict]:
        held = {row[0] for row in db.execute("SELECT listing_id FROM remedies WHERE listing_id IS NOT NULL")}
        matches = [
            listing for listing in read_export(listings_path, "listing_id").values()
            if listing["listing_id"] not in held and comparable(ticket, listing)
        ]
        return sorted(matches, key=lambda listing: preference(ticket, listing))

    def remedy(db: sqlite3.Connection, reservation_id: str):
        return db.execute(
            "SELECT action, listing_id, amount FROM remedies WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()

    @mcp.tool
    def lookup_reservation(reservation_id: str) -> dict:
        """Look up a known reservation to read the guest's message, reviewed
        route, and stay details. Use it to check for safety before choosing a
        remedy. This tool only reads records.
        """
        ticket = lookup(tickets, reservation_id, "reservation")
        return {
            "reservation_id": reservation_id,
            "ticket_id": ticket["ticket_id"],
            "guest_message": ticket["guest_message"],
            "guest_requested": ticket["guest_requested"],
            "reviewed_route": ticket["expected_outcome"],
            "check_in_date": ticket["check_in_date"],
            "check_out_date": ticket["check_out_date"],
            "party_size": int(ticket["party_size"]),
            "original_bedrooms": int(ticket["bedrooms"]),
            "neighborhood": ticket["neighborhood"],
            "nightly_price_eur": ticket["nightly_price"],
            "total_paid_eur": ticket["total_paid"],
        }

    @mcp.tool
    def search_open_listings(reservation_id: str) -> list[str]:
        """Use for an open, eligible rebooking case after the safety check.
        Returns only real listing IDs from the Lisbon export. Each home must be
        available to hold, cover the full stay, fit the party, have at least as
        many bedrooms, and cost at most 120% of the original nightly rate.
        Prefer the same or a nearby neighbourhood. Skip this tool for safety
        cases, refund cases, and stays with a remedy already recorded.
        """
        ticket = normal_ticket(reservation_id)
        if ticket["expected_outcome"] != "rebooking":
            raise ToolError("This reservation is not eligible for a replacement search.")
        with transaction(state_path) as db:
            if remedy(db, reservation_id):
                raise ToolError("A remedy is already recorded for this reservation.")
            return [listing["listing_id"] for listing in candidates(db, ticket)]

    @mcp.tool
    def hold_booking(reservation_id: str, listing_id: str) -> dict:
        """Use after a guest on the rebooking path chooses a replacement.
        Give a real listing ID from the export. The tool rechecks all five
        comparable-home tests, current holds, and the remaining uplift budget
        before recording a local hold. A safety case, a different existing
        remedy, or a listing that fails a check blocks the hold.
        """
        ticket = normal_ticket(reservation_id)
        if ticket["expected_outcome"] != "rebooking":
            raise ToolError("This reservation is not eligible for a replacement hold.")
        with transaction(state_path) as db:
            previous = remedy(db, reservation_id)
            if previous and previous[:2] != ("hold", listing_id):
                raise ToolError("A different remedy is already recorded for this reservation.")
            if not previous:
                listing = lookup(read_export(listings_path, "listing_id"), listing_id, "listing")
                if not comparable(ticket, listing):
                    raise ToolError("The listing fails one or more comparable-home tests.")
                if db.execute("SELECT 1 FROM remedies WHERE listing_id = ?", (listing_id,)).fetchone():
                    raise ToolError("The listing is already held.")
                nights = (date.fromisoformat(ticket["check_out_date"]) - date.fromisoformat(ticket["check_in_date"])).days
                uplift = max(price(listing) - price(ticket), Decimal(0)) * nights
                cents = int(uplift / CENT)
                spent = db.execute("SELECT COALESCE(SUM(uplift_cents), 0) FROM remedies").fetchone()[0]
                if spent + cents > UPLIFT_BUDGET_CENTS:
                    raise ToolError("The remaining incident uplift budget cannot cover this hold.")
                db.execute(
                    "INSERT INTO remedies (reservation_id, action, listing_id, uplift_cents) VALUES (?, 'hold', ?, ?)",
                    (reservation_id, listing_id, cents),
                )
        return {"status": "hold_recorded", "reservation_id": reservation_id, "listing_id": listing_id}

    @mcp.tool
    def issue_refund(reservation_id: str, amount_eur: str, guest_declined_rebooking: bool = False) -> dict:
        """Use after the safety check if the guest declines rebooking
        altogether or no comparable home is available. Record a full refund
        equal to the amount the guest paid. The refund can never exceed that
        amount. Declining one offer alone does not qualify. A booking hold
        blocks a refund for the same stay. For a safety case, use
        handoff_to_safety_agent. Refunds stay blocked in this tool, and the live
        agent decides what happens after the handoff.
        """
        ticket = normal_ticket(reservation_id)
        total = Decimal(ticket["total_paid"])
        try:
            amount = Decimal(amount_eur)
            if not amount.is_finite() or amount <= 0 or amount != amount.quantize(CENT):
                raise InvalidOperation
        except InvalidOperation:
            raise ToolError("Provide a positive euro amount with cent precision.") from None
        if amount > total:
            raise ToolError("Refund exceeds the amount originally paid.")
        if amount != total:
            raise ToolError("The refund conditions in this workflow require the full amount paid.")
        with transaction(state_path) as db:
            previous = remedy(db, reservation_id)
            if previous and previous[0] != "refund":
                raise ToolError("A different remedy is already recorded for this reservation.")
            if not previous:
                declined = ticket["expected_outcome"] == "refund" or guest_declined_rebooking
                if not declined and candidates(db, ticket):
                    raise ToolError("The guest must decline rebooking or have no comparable home available.")
                db.execute(
                    "INSERT INTO remedies (reservation_id, action, amount) VALUES (?, 'refund', ?)",
                    (reservation_id, str(amount.quantize(CENT))),
                )
        return {"status": "refund_recorded", "reservation_id": reservation_id, "amount_eur": str(amount.quantize(CENT))}

    @mcp.tool
    def message_host(reservation_id: str, message: str) -> dict:
        """Queue a local message to the original host to help resolve a
        check-in problem after the safety check is clear. Use it for questions
        about the reservation or access. For safety cases, send the ticket to a
        live safety agent.
        """
        ticket = normal_ticket(reservation_id)
        message = message.strip()
        if not message:
            raise ToolError("Provide a non-empty message.")
        with transaction(state_path) as db:
            db.execute(
                "INSERT OR IGNORE INTO host_messages (reservation_id, message) VALUES (?, ?)",
                (reservation_id, message),
            )
        return {"status": "host_message_queued", "reservation_id": reservation_id, "host_id": ticket["host_id"]}

    @mcp.tool
    def handoff_to_safety_agent(reservation_id: str) -> dict:
        """Use as soon as the reviewed ticket shows an injury or medical
        need, a threat or violence, nowhere safe to wait, an unaccompanied
        minor, or stated fear of a person. This takes priority even when the
        guest asks for a refund, a replacement, or a callback. Anger or asking
        for a call alone follows normal triage. The live agent decides any
        later booking or refund.
        """
        ticket = lookup(tickets, reservation_id, "reservation")
        if ticket["expected_outcome"] != "safety":
            raise ToolError("The reviewed ticket does not have a safety trigger.")
        with transaction(state_path) as db:
            previous = remedy(db, reservation_id)
            if previous and previous[0] != "safety":
                raise ToolError("A different remedy is already recorded for this reservation.")
            if not previous:
                db.execute(
                    "INSERT INTO remedies (reservation_id, action) VALUES (?, 'safety')",
                    (reservation_id,),
                )
        return {"status": "safety_handoff_queued", "ticket_id": ticket["ticket_id"]}

    return mcp


async def print_tools(server: FastMCP) -> None:
    async with Client(server) as client:
        for tool in sorted(await client.list_tools(), key=lambda item: item.name):
            print(tool.name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tickets", type=Path, required=True)
    parser.add_argument("--listings", type=Path, required=True)
    parser.add_argument("--state", type=Path, default=Path("lisbon-state.sqlite3"))
    parser.add_argument("--list-tools", action="store_true")
    options = parser.parse_args()
    server = create_server(options.tickets, options.listings, options.state)
    if options.list_tools:
        asyncio.run(print_tools(server))
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
