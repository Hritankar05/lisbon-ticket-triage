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
        """Read the reservation by ID. Review the guest message and safety route before choosing a remedy."""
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
        """Return only real listing IDs from the export that are available for the full stay, fit the party, meet the original bedroom count, and cost at most 120% of the original nightly rate. Prefer the same or nearby neighbourhood."""
        ticket = normal_ticket(reservation_id)
        if ticket["expected_outcome"] != "rebooking":
            raise ToolError("This reservation is not eligible for a replacement search.")
        with transaction(state_path) as db:
            if remedy(db, reservation_id):
                raise ToolError("A remedy is already recorded for this reservation.")
            return [listing["listing_id"] for listing in candidates(db, ticket)]

    @mcp.tool
    def hold_booking(reservation_id: str, listing_id: str) -> dict:
        """Record a local hold for a comparable listing after the guest chooses it. Recheck all five tests, current holds, and remaining incident uplift budget. Safety and refunded stays are blocked."""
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
        """Record a full local refund when the guest declines rebooking altogether or no comparable home exists. Use a decimal euro amount up to total paid. A declined individual offer does not establish refund intent. Safety tickets and stays with a hold are blocked."""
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
        """Queue a local message for the reservation's original host about a non-safety check-in problem. Route safety cases to the live safety queue."""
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
        """Queue a reviewed safety case for a live Trust & Safety agent. A safety signal overrides refund, callback, and lodging requests. The agent owns any later refund or booking."""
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
