"""Deterministic sample RIDEBOOKING rows shared by local SQL backends.

The data intentionally contains the quality issues described in
``metadata/schema.json`` so the agents have something realistic to investigate:
literal ``'null'`` text in numeric-looking columns, duplicate booking IDs,
blank locations, conflicting status flags, and an out-of-range rating.
"""

import random
from datetime import date, time, timedelta
from typing import List

TABLE_NAME = "RIDEBOOKING"

# Column order must match the DDL in DuckDBQueryEngine and PostgresQueryEngine.
COLUMNS = (
    "DATE",
    "TIME",
    "BOOKING_ID",
    "Booking Status",
    "CUSTOMER_ID",
    "VEHICLE_TYPE",
    "PICKUP_LOCATION",
    "DROP_LOCATION",
    "AVG_VTAT",
    "AVG_CTAT",
    "CANCELLED_RIDES_BY_CUSTOMER",
    "REASON_FOR_CANCELLING_BY_CUSTOMER",
    "CANCELLED_RIDES_BY_DRIVER",
    "DRIVER_CANCELLATION_REASON",
    "INCOMPLETE_RIDES",
    "INCOMPLETE_RIDES_REASON",
    "BOOKING_VALUE",
    "RIDE_DISTANCE",
    "DRIVER_RATINGS",
    "CUSTOMER_RATING",
    "PAYMENT_METHOD",
)


def sample_ridebooking_rows(count: int = 600) -> List[tuple]:
    """Build deterministic sample rows for RIDEBOOKING."""
    rng = random.Random(20251016)
    statuses = (
        ["Completed"] * 70
        + ["Cancelled by Customer"] * 12
        + ["Cancelled by Driver"] * 10
        + ["Incomplete"] * 8
    )
    vehicle_types = ["Go Mini", "Go Sedan", "Auto", "eBike/Bike", "UberXL", "Premier Sedan"]
    locations = [
        "Indiranagar",
        "Koramangala",
        "Whitefield",
        "Jayanagar",
        "MG Road",
        "Electronic City",
        "HSR Layout",
        "Marathahalli",
    ]
    payment_methods = ["UPI", "Cash", "Credit Card", "Uber Wallet", "Debit Card"]
    start_date = date(2025, 1, 1)

    rows: List[tuple] = []
    for index in range(count):
        status = rng.choice(statuses)
        customer_cancelled = status == "Cancelled by Customer" or index % 97 == 0
        driver_cancelled = status == "Cancelled by Driver" or index % 89 == 0
        incomplete = status == "Incomplete" or index % 101 == 0

        booking_value = "null" if index % 12 == 0 else f"{rng.uniform(45, 320):.2f}"
        ride_distance = "null" if index % 15 == 0 else f"{rng.uniform(1.2, 28):.2f}"

        rating = None if status != "Completed" else rng.randint(1, 5)
        if index % 211 == 0:
            rating = 6  # intentional out-of-range value

        rows.append(
            (
                start_date + timedelta(days=index % 90),
                time(6 + index % 16, (index * 7) % 60),
                f"BK{index % 580:05d}",  # duplicate IDs near the end
                status,
                f"CUST{rng.randint(1, 180):04d}",
                rng.choice(vehicle_types),
                "" if index % 53 == 0 else rng.choice(locations),
                "" if index % 59 == 0 else rng.choice(locations),
                round(rng.uniform(2, 14), 2),
                round(rng.uniform(6, 45), 2),
                "Yes" if customer_cancelled else "No",
                "Changed mind" if customer_cancelled else None,
                "Yes" if driver_cancelled else "No",
                "Driver unavailable" if driver_cancelled else None,
                "Yes" if incomplete else "No",
                "Trip interrupted" if incomplete else None,
                booking_value,
                ride_distance,
                rating,
                None if status != "Completed" else rng.randint(1, 5),
                rng.choice(payment_methods),
            )
        )
    return rows
