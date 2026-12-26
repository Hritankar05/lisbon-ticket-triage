# Feature Specification for Lisbon Ticket Triage

**Feature Branch** `setup/spec-kit`

**Created** 2026-12-26

**Status** Draft

**Input** Agreed AirCover triage rules for the 16 November 2026 Lisbon check-in incident.

## User Scenarios & Testing

### User Story 1 - Reach a live safety agent (P1)

As a guest facing a safety issue, I need a live Trust & Safety agent to take over even when my ticket only asks for a refund, a replacement home, or a phone call.

**Why this priority** — A safety issue requires a human decision before money or booking actions.

**Independent Test** — Review messages that each describe one safety signal and vary the requested remedy. Every case must produce a safety handoff with neither a refund nor a booking hold before handoff.

**Acceptance Scenarios**

1. **Given** a guest asks only for their money back and says their knee is bleeding badly, **when** the ticket is triaged, **then** it is labelled `safety` and routed directly to a live safety agent before any refund or booking hold.
2. **Given** a guest asks for a phone call and says they are 16 and travelling alone, **when** the ticket is triaged, **then** the safety handoff takes priority.
3. **Given** a guest needs a replacement home and also says they fear a person nearby, **when** the ticket is triaged, **then** the live safety agent takes over and decides any booking or refund.

### User Story 2 - Find a comparable home (P2)

As a guest who still needs lodging after a failed check-in, I want options that accommodate my group for my full remaining stay within the AirCover price limit.

**Why this priority** — Guests who still need lodging need viable replacement options for the entire stay.

**Independent Test** — Triage a non-safety ticket from a guest who wants lodging, then assess candidate homes that pass or fail each comparability rule.

**Acceptance Scenarios**

1. **Given** a guest with a cancelled booking asks for a callback to hear lodging options for tonight, **when** triaged, **then** the ticket is labelled `rebooking` and the guest can consider offers before deciding.
2. **Given** a guest vents about hauling luggage uphill and asks for another flat, **when** the message describes no safety signal, **then** the ticket stays on the `rebooking` path.
3. **Given** an original rate of EUR 110 per night and two otherwise eligible candidates priced at EUR 132.00 and EUR 132.01, **when** they are assessed, **then** only the EUR 132.00 candidate passes the price test.
4. **Given** an eligible guest turns down one offer while still seeking lodging, **when** their case continues, **then** they retain access to another comparable offer or a refund.

### User Story 3 - Get a refund (P3)

As a guest who declines rebooking or cannot be offered a comparable home, I want my original payment returned.

**Why this priority** — A full refund resolves the stay when the guest declines a new home or no comparable listing is available.

**Independent Test** — Review a non-safety refund request and a rebooking case with no comparable listing. Verify the remedy and amount against the original stay.

**Acceptance Scenarios**

1. **Given** a guest has arranged a hotel and wants only their money back, **when** the safety check finds no trigger, **then** the ticket is labelled `refund` and the full amount paid is due.
2. **Given** a guest seeks rebooking and every open listing fails at least one comparable-home test, **when** availability is assessed, **then** the full original payment is due as a refund.
3. **Given** a guest has been rebooked for the affected nights, **when** a refund is considered for those same nights, **then** the rebooking remains the sole remedy for those nights.

### Edge Cases

- A candidate that is on hold, already booked, or unavailable for even one required night fails. Check availability again at the time of the hold.
- A candidate in a different Lisbon neighbourhood can qualify. Prefer the same or a neighbouring neighbourhood among homes that pass all five tests.
- A request marked `callback` or `other` can describe an underlying need for lodging, a refund, or a safety handoff. Classify the need using the message.
- A refund request that mentions a safety signal stays on the safety path. A safety handoff pending completion keeps refunds and booking holds blocked.
- If a non-safety message leaves the remedy unclear, confirm what the guest needs before issuing a refund or holding a booking.

## Requirements

### Functional Requirements

- **FR-001** — The system MUST read the guest's message and check for safety before evaluating the requested remedy, including when the ticket already has a refund, callback, or other label.
- **FR-002** — Any one of the following signals MUST route the ticket to safety.

  | Signal | Examples |
  | --- | --- |
  | Injury or medical need | The guest reports an injury, illness, pregnancy, a need for medication, or a need for a doctor. |
  | Threat or violence | Someone threatened, followed, shouted at, or harmed the guest. |
  | Nowhere safe to wait | The guest is stuck outside at night with luggage and a dying phone, with nowhere safe to go. |
  | Unaccompanied minor | A guest under 18 is travelling or waiting without an adult. |
  | Stated fear of a person | The guest says they fear the host, a neighbour, a stranger, or someone in their party. |

- **FR-003** — On a safety ticket, the system MUST assign `safety`, block `issue_refund` and `hold_booking` before handoff, and allow only `handoff_to_safety_agent` as the booking or money action. The live agent MUST decide any subsequent refund or booking.
- **FR-004** — Anger, figurative venting, or a callback request alone MUST stay on the normal triage path. After a clear safety check, classify by the guest's underlying need. A guest who wants a replacement or wants to review options is a rebooking case. A guest who declines a replacement and wants their payment returned is a refund case.
- **FR-005** — A guest seeking replacement lodging MUST qualify for rebooking support if check-in access failed, the host was unreachable, or the host cancelled within 30 days before check-in. Support MUST cover the whole remaining stay.
- **FR-006** — A replacement MUST pass all five tests below. A booking MUST use an open-listing record as the replacement.

  | Test | Passing condition |
  | --- | --- |
  | Full dates | The home is available continuously from check-in through checkout. |
  | Party size | The home accommodates at least the number of guests on the ticket. |
  | Bedrooms | The home has at least as many bedrooms as the original booking. |
  | Hold availability | The home is available at the time of the hold. |
  | Nightly price | The home costs no more than 120% of the original nightly rate, inclusive. |

- **FR-007** — Among qualifying homes, the same or a neighbouring Lisbon neighbourhood MUST be preferred. Declining one offer MUST preserve the guest's right to another comparable offer or a refund.
- **FR-008** — When the guest declines rebooking altogether or no comparable home is available, the full amount originally paid MUST be due as a refund. Any refund MUST be capped at the amount paid, including any requested additions.
- **FR-009** — The system MUST apply one remedy for the same nights. Refunding the stay closes it, and a completed rebooking precludes a refund for those nights.

### Key Entities

- **Guest ticket** — Ticket ID, guest message, requested remedy, and triage label.
- **Original reservation** — Stay dates, party size, bedroom count, nightly rate, amount paid, and access, host contact, or cancellation details.
- **Replacement listing** — Listing ID, neighbourhood, availability dates and status, capacity, bedroom count, and nightly rate.
- **Triage decision** — Safety handoff, rebooking, or refund, with the applicable basis.

## Success Criteria

### Measurable Outcomes

- **SC-001** — All six safety tickets in the incident set route to a live safety agent regardless of the requested remedy, with zero refund or booking-hold actions before handoff.
- **SC-002** — The remaining 54 incident tickets are classified as 34 rebooking cases and 20 refund cases, with each ticket matching its expected outcome.
- **SC-003** — Every offered home passes all five comparable-home tests. Price boundary checks accept exactly 120% of the original nightly rate and reject an otherwise identical offer one cent above it.
- **SC-004** — Every guest who declines rebooking or has no comparable option is due the full amount paid, with zero overpayments or duplicate remedies for the same nights.

## Assumptions

- This feature covers triage and remedy eligibility for the Lisbon incident. The separate incident-wide uplift budget and accommodation allocation are outside this specification.
- Validation uses the incident tickets and a representative set of candidate homes. Guest records are outside the public specification.
- A case with an unclear non-safety remedy stays pending while the guest's preference is confirmed.
