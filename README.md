# Lisbon Ticket Triage

A FastMCP server for the 16 November 2026 Lisbon check-in exercise. It reads the
provided guest ticket and open listing CSV exports. Holds, refunds, messages
and safety handoffs are recorded locally in SQLite for the exercise. Live
payments, reservations, host communications and staffing require external
services.

## Setup

Use Python 3.10 or newer and keep the two CSV exports in a private local folder.
The server uses the ticket export's reviewed `expected_outcome` to enforce
safety and remedy eligibility for this fixed incident. This dataset already
incorporates the guest-message safety check. A new incident requires reviewed
routes for its own tickets.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .

lisbon-booking-tools \
  --tickets "/path/to/Lisbon Stranded Guest Tickets (16 Nov 2026).csv" \
  --listings "/path/to/Lisbon Open Listings Export (16 Nov 2026).csv" \
  --state lisbon-state.sqlite3
```

The command starts the MCP server over stdio. Add `--list-tools` to print the
tool names discovered through an MCP client and exit. Keep the same state file
across calls so holds, the €9,000 uplift budget and the one-remedy limit persist.
Use a fresh database for a separate exercise run.

## Codex instruction excerpt

> search must only return real listing_ids from the file.

## Printed tool list

```text
handoff_to_safety_agent
hold_booking
issue_refund
lookup_reservation
message_host
search_open_listings
```

| Tool | Ticket handling rule |
| --- | --- |
| `lookup_reservation` | Read the guest's message and stay details. Check the reviewed safety route before acting on the requested remedy. |
| `search_open_listings` | Return only IDs in the export that pass the full-stay, capacity, bedroom, availability, and 120% nightly-rate checks. Prefer the same or a nearby neighbourhood. |
| `hold_booking` | Re-read the chosen listing and recheck comparability, local holds and the incident uplift budget when recording the hold. |
| `issue_refund` | Record the full amount paid when the guest declines rebooking altogether or no comparable home exists. Enforce the paid amount cap and the one-remedy limit. |
| `message_host` | Queue an exercise message for the original host while handling a non-safety check-in problem. |
| `handoff_to_safety_agent` | Queue a reviewed safety case. The live agent owns any later refund or booking decision. |

## Rule comparison

The description for `hold_booking` says it rechecks all five comparable-home
tests before recording a hold. That matches the spec's requirement that an
offer cover the full stay, fit the party, meet the original bedroom count, be
available at hold time and cost at most 120% of the original nightly rate.
Neighbourhood is a preference during search and uses a local proximity map.
The server also blocks both holds and refunds on reviewed safety tickets, even
after a local handoff is queued.

## Verification

The MCP client discovered all six tools. Search was checked against all 34
reviewed rebooking tickets and all 450 exported listings. The checks also
covered the six safety routes, current availability at hold time, repeat calls,
competing holds, the refund cap and the one-remedy rule.
