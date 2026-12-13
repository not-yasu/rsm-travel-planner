# Demo walkthrough

The main workflow in the web app, then failure and concurrency scenarios reproduced with the provider mock's control API. Every step was run against the real stack; each scenario names the tests that check it automatically.

## Setup

```bash
cp .env.example .env    # set ANTHROPIC_API_KEY to try the assistant; everything else works without it
docker compose up --build
```

Open http://127.0.0.1:8080. For the scenarios, keep a terminal with:

```bash
MOCK=http://127.0.0.1:4010
CTL="X-Control-Token: local-control-token"
JSON="Content-Type: application/json"
```

The walkthrough plans **Lisbon from 2027-06-10 to 2027-06-13 for 2 travelers**. The mock offers options for any future date, and its offer ids encode product, dates and party (`hotel-lis-alfama_20270610_20270613_p2`). If you run this after those dates, use later ones and change the dates in the offer ids to match.

To see what the provider holds at any point (bookings by status, armed faults, overrides):

```bash
curl -s $MOCK/_control/state -H "$CTL"
```

## Main workflow

Use two browser windows that do not share cookies (a normal and a private one): **Alice** in the first, **Bruno** in the second.

1. **Create a trip (US-01).** Alice signs in, fills in *New trip* (name *Lisbon in June*, destination *Lisbon*, the dates above, 2 travelers, budget 1500) and creates it. The trip page opens on *Overview*; the header says **Live**.
2. **Share it (US-02).** In *Participants*, Alice shares with `bruno@example.test` as **editor** and `carla@example.test` as **viewer**. Bruno signs in in the other window: the trip is in his list with his role. He opens it and goes to *Itinerary*.
3. **Search and compare (US-03).** Alice opens *Search*: the form starts from the trip (Lisbon, dates, travelers). *Search* lists three stays, each with its total price for the party, an **estimate** badge, its validity and why it ranks where it does (fits the remaining budget, no schedule conflict).
4. **Build the itinerary (US-04).** Alice adds *Alfama Riverside Hotel*. Bruno's itinerary shows it without a reload. Alice searches *Transport* from *London* and adds a flight, then *Activities* and adds the Alfama walking tour. *Itinerary* lists the items in order, with warnings (for example, a missing transport or two stays that overlap) and the total against the budget.
5. **Understand the budget (US-05).** *Budget* splits the total into confirmed, in progress and estimated, with the amount per traveler; everything is still an estimate.
6. **Book (US-07).** In *Bookings*, Alice chooses *Book…* on the hotel, reviews the price and terms shown and chooses *Confirm booking request*. The booking appears as **requested** and moves to **confirmed** once the worker has the provider's answer. In *Itinerary* and *Budget* the hotel is now confirmed; the other items stay estimates.
7. **Generate the document (US-09, US-10).** In *Documents*, Alice generates a document. It shows **waiting**, then **ready**, and *Download PDF* returns the trip as it was when requested. Bruno sees it too; a viewer can download it.
8. **Ask the assistant (US-11, US-12).** In *Assistant*, ask *What is still not booked, and what would fit the remaining budget?* The answer streams in, with the tools it called. It reads the trip and searches; it cannot add, remove or book anything, and says so if asked. Without `ANTHROPIC_API_KEY` the answer is marked *Incomplete answer* with the reason, and is not kept in the conversation.

## Failure and concurrency scenarios

Each scenario arms one fault and clears it at the end. Between scenarios, `curl -X DELETE $MOCK/_control/faults -H "$CTL"` clears every fault.

### 1. One supplier down: partial search (US-03)

```bash
curl -X PUT $MOCK/_control/suppliers/supplier-b/fault -H "$CTL" -H "$JSON" -d '{"mode":"unavailable"}'
```

Search *Activities*. The result says *Some suppliers did not answer (supplier-b), so options may be missing*, names the failed supplier, and lists the options from the others, which can still be added. A partial answer is not reused: searching again after `DELETE /_control/faults` asks the provider again and is complete.

Tests: `test_when_one_supplier_fails_the_others_results_stay_useful`, `test_a_partial_answer_is_not_reused_so_a_retry_can_be_complete` ([test_search.py](../backend/tests/test_search.py)). With the whole provider down (`PUT $MOCK/_control/operations/searchOffers/fault` with `{"mode":"unavailable"}`) the search fails and nothing is stored: `test_when_no_supplier_answers_the_search_fails_and_nothing_is_stored`.

### 2. The price changed after the user reviewed it (US-07)

Add the Belem guesthouse to the itinerary, then raise its price at the provider:

```bash
curl -X PUT $MOCK/_control/offers/hotel-lis-belem_20270610_20270613_p2 -H "$CTL" -H "$JSON" -d '{"price":"312.00"}'
```

In *Bookings*, *Book…* and *Confirm booking request* at the price shown (268.50). Nothing is requested: the page says the terms are not the ones reviewed and shows the new price and revision. *Review these terms* asks for a new confirmation at 312.00; *Do not book* leaves it. Once confirmed, the booking, the item and the budget all show 312.00.

```bash
curl -X DELETE $MOCK/_control/offers/hotel-lis-belem_20270610_20270613_p2 -H "$CTL"
```

Tests: `test_terms_that_changed_since_the_user_saw_them_must_be_reviewed_first`, `test_a_price_that_changes_before_the_provider_accepts_needs_a_new_confirmation`, `test_a_confirmed_price_does_not_follow_later_provider_prices` ([test_bookings.py](../backend/tests/test_bookings.py)); the review flow in the frontend: [flows.test.tsx](../frontend/src/trip/flows.test.tsx).

### 3. The provider booked it, and its response was lost (US-08)

```bash
curl -X PUT $MOCK/_control/operations/createBooking/fault -H "$CTL" -H "$JSON" \
  -d '{"mode":"hang_after_commit","delayMs":30000,"times":1}'
```

Book an activity. The provider commits the booking and holds the response longer than the API's 5-second timeout. The booking goes **requested → submitting → unknown**: *It may or may not be booked. This is not a failure and not a confirmation.* The worker then asks the provider again under the same idempotency key and the booking becomes **confirmed**. `_control/state` shows one booking for it, not two.

Tests: `test_a_lost_response_is_unknown_not_failed_and_is_reconciled_without_a_second_booking`, `test_every_retry_reaches_the_provider_under_the_one_key_stored_with_the_intent`.

### 4. The worker dies in the middle of a booking

Arm the same fault with a longer hold, book another activity, and stop the worker while the booking is **submitting**:

```bash
curl -X PUT $MOCK/_control/operations/createBooking/fault -H "$CTL" -H "$JSON" \
  -d '{"mode":"hang_after_commit","delayMs":60000,"times":1}'
docker compose kill worker
docker compose start worker
```

The booking stays where it was while no worker runs. When the dead worker's lease runs out (60 seconds), the new worker takes the job over and asks the provider about the booking under its idempotency key. The booking becomes **confirmed** and the provider still holds exactly one booking for it. It shows **unknown** first only if the dead worker had already waited out its 5-second timeout before it was killed.

Test: `test_a_worker_killed_mid_booking_is_resumed_by_another_without_a_duplicate`.

### 5. Accepted, then failed: a pending booking (US-08)

```bash
curl -X PUT $MOCK/_control/booking-outcome -H "$CTL" -H "$JSON" \
  -d '{"status":"pending","pendingSeconds":20,"resolvesTo":"failed","times":1}'
```

Book an item. It goes **pending** (*accepted and not confirmed yet. It is not booked yet*), and 20 seconds later **failed** with the provider's reason and the next step: request it again or choose another option. The item is free again and the history of both attempts stays. Other bookings of the trip are unaffected.

Tests: `test_a_pending_booking_that_fails_is_failed_with_the_reason_and_can_be_requested_again`, `test_one_booking_confirmed_and_another_failed_both_stay_visible_with_next_steps`.

### 6. Two people book the same item at once

With *Book…* open on the same item in Alice's and Bruno's windows, both choose *Confirm booking request*. Both see the same booking: one request created it and the other was answered with it. The provider receives one request.

Tests: `test_simultaneous_requests_for_one_item_create_one_booking`, `test_repeating_the_request_returns_the_same_booking`, `test_workers_handling_the_same_booking_at_once_book_it_once`.

### 7. Editing a version someone else already changed (US-06)

Open the trip's *Overview* in two tabs of Alice's window. Change the budget in the first tab and save: *Saved (version N)*. In the second tab, which still shows the old version, change the name and save. Nothing is saved: the page shows what is saved now and by whom, and *Load the current version* starts again from it. In *Itinerary* the same rule applies to moving and removing items, between Alice and Bruno.

Tests: `test_a_stale_change_is_refused_and_shows_what_was_saved_and_by_whom`, `test_of_many_simultaneous_changes_to_one_version_exactly_one_is_saved` ([test_trips.py](../backend/tests/test_trips.py)); stale moves and removals in [test_itinerary.py](../backend/tests/test_itinerary.py); the frontend's If-Match and reload in [flows.test.tsx](../frontend/src/trip/flows.test.tsx).

### 8. Permissions (US-02)

- **Viewer.** Carla signs in: she sees the itinerary, budget, bookings and documents, with no buttons to change or book anything. The API refuses those requests for her role too.
- **Not a participant.** Diego signs in and opens the trip's URL: *This trip does not exist, or you do not have access to it*, the same answer as for a trip that does not exist.
- **Access removed.** While Bruno has the trip open, Alice removes him in *Participants*. His live updates stop and his next request is refused.

Tests: `test_each_request_is_allowed_only_to_the_roles_in_the_matrix`, `test_a_nonparticipant_cannot_tell_a_trip_from_one_that_does_not_exist`, `test_removing_a_participant_takes_effect_on_their_next_request` ([test_trips.py](../backend/tests/test_trips.py)); `test_removing_a_participant_ends_their_stream_and_not_the_others` ([test_live.py](../backend/tests/test_live.py)); the assistant's tools enforce the same rules ([test_assistant.py](../backend/tests/test_assistant.py)).

## Resetting

`docker compose down --volumes` deletes the application database and the provider mock's bookings. Resetting only the mock (`POST /_control/reset`) would leave the application with bookings the provider no longer has, so reset both together.
