"""
Budget & Route-Based Transportation Cost Module (Phase 6 + Feature 4 & 5 Upgrade).

Calculates itemized trip costs:
1. Transportation cost (route-distance fuel calculation for Car/Bike, route-distance
   estimated ticket fares for Bus/Train/Flight when Google Routes distance is present;
   clearly labelled fallback estimates if route distance is unavailable).
2. Accommodation cost (ceil(travellers / 2) rooms * nights * demo rate).
3. Food expenses (travellers * days * demo rate).
4. Activity & sightseeing expenses (recommended attractions * travellers).
5. Other expenses (travellers * days * 300 demo buffer).

Distinguishes clearly between per-person and total-group expenses and never
double-counts transportation costs.
"""

from datetime import datetime
import math
import os

# Estimated accommodation cost per room per night (demo values in INR)
ACCOMMODATION_RATES = {
    "Budget": 1000,
    "Moderate": 2000,
    "Premium": 4000,
}

# Estimated food cost per person per day (demo values in INR)
FOOD_RATES = {
    "Budget": 400,
    "Moderate": 700,
    "Premium": 1200,
}

# Fallback flat transport estimates per traveller (only when route distance is unavailable)
TRANSPORT_RATES = {
    "Bus": 1000,
    "Train": 1500,
    "Car": 2500,
    "Cab": 3200,
    "Bike": 1200,
    "Two Wheeler": 1200,
    "Bike / Two Wheeler": 1200,
    "Walking": 0,
    "Flight": 5000,
}

TRANSPORT_MODE_NORMALIZATION = {
    "car": "Car",
    "cab": "Cab",
    "taxi": "Cab",
    "bike": "Bike",
    "two wheeler": "Bike",
    "bike / two wheeler": "Bike",
    "bus": "Bus",
    "train": "Train",
    "flight": "Flight",
    "walking": "Walking",
}

# Estimated miscellaneous/other expenses per person per day (demo value in INR)
OTHER_EXPENSE_PER_PERSON_PER_DAY = 300


def get_default_fuel_price():
    """Return configurable default fuel price in INR/litre (env DEFAULT_FUEL_PRICE or 102)."""
    try:
        val = float(os.getenv("DEFAULT_FUEL_PRICE", "102"))
        return round(val, 2) if math.isfinite(val) and val > 0 else 102.0
    except (TypeError, ValueError):
        return 102.0


def get_default_mileage(transport_type):
    """Return configurable default vehicle mileage (km/L) for Car or Bike."""
    normalized = normalize_transport_mode(transport_type)
    if normalized == "Bike":
        env_key, fallback = "DEFAULT_BIKE_MILEAGE", 45.0
    else:
        env_key, fallback = "DEFAULT_CAR_MILEAGE", 15.0
    try:
        val = float(os.getenv(env_key, str(fallback)))
        return round(val, 2) if math.isfinite(val) and val > 0 else fallback
    except (TypeError, ValueError):
        return fallback


def normalize_transport_mode(transport_value):
    """Normalize legacy and current transport labels to canonical display names."""
    cleaned = " ".join(str(transport_value or "Bus").split()).strip().lower()
    return TRANSPORT_MODE_NORMALIZATION.get(cleaned, "Bus")


def _format_currency(amount):
    """Return an int when whole rupees, otherwise rounded to 2 decimal places."""
    rounded = round(float(amount), 2)
    return int(rounded) if rounded.is_integer() else rounded


def _safe_int(value, default=1, minimum=1):
    """Safely convert a value to an integer with a minimum bound."""
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(parsed, minimum)


def _safe_non_negative_number(value, default=0):
    """Safely convert a value to a non-negative finite number."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed < 0:
        return default
    return _format_currency(parsed)


def _safe_positive_float(value, default):
    """Safely parse a strictly positive finite float, falling back to default."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return round(parsed, 2)


def calculate_trip_days(start_date_str, end_date_str, explicit_days=None):
    """
    Calculate inclusive trip days from YYYY-MM-DD strings (or use explicit_days).

    Falls back safely to 1 day if dates are missing or invalid.
    """
    if explicit_days is not None:
        return _safe_int(explicit_days, default=1, minimum=1)

    try:
        start_date = datetime.strptime(str(start_date_str).strip(), "%Y-%m-%d").date()
        end_date = datetime.strptime(str(end_date_str).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 1

    if end_date < start_date:
        return 1

    return (end_date - start_date).days + 1


def calculate_transport_expense(transport_type, travellers, route_distance_km=None, vehicle_mileage=None, fuel_price=None):
    """
    Compute route-distance-based transportation expense cleanly.

    - Car & Bike / Two Wheeler: Estimated fuel cost = (Distance / Mileage) * Fuel price
      (total single-vehicle cost shared by group).
    - Bus / Train / Flight: Clearly labelled estimated passenger fares scaled by distance
      and multiplied by number of travellers (never uses car fuel calculation).
    - Fallback when route_distance_km is unavailable: clearly labelled flat demo rate.
    """
    mode = normalize_transport_mode(transport_type)
    is_fuel_mode = mode in ("Car", "Bike")

    resolved_mileage = None
    resolved_fuel_price = None
    if is_fuel_mode:
        resolved_mileage = _safe_positive_float(vehicle_mileage, get_default_mileage(mode))
        resolved_fuel_price = _safe_positive_float(fuel_price, get_default_fuel_price())

    valid_dist = None
    if route_distance_km is not None:
        try:
            d = float(route_distance_km)
            if math.isfinite(d) and d > 0:
                valid_dist = round(d, 1)
        except (TypeError, ValueError):
            valid_dist = None

    if valid_dist is not None:
        if is_fuel_mode:
            total_cost = _format_currency((valid_dist / resolved_mileage) * resolved_fuel_price)
            per_person = _format_currency(total_cost / travellers)
            return {
                "transport_type": mode,
                "transport_rate": _format_currency(total_cost),
                "transport_cost": total_cost,
                "transport_per_person": per_person,
                "transport_is_group_total": True,
                "route_distance_used": True,
                "route_distance_km": valid_dist,
                "vehicle_mileage": resolved_mileage,
                "fuel_price": resolved_fuel_price,
                "transport_calc_method": "route_fuel",
                "transport_label_note": f"Fuel estimate using {valid_dist} km route distance",
                "transport_formula_text": (
                    f"({valid_dist} km ÷ {resolved_mileage} km/L) × ₹{resolved_fuel_price}/L = "
                    f"₹{total_cost} total vehicle fuel (approx. ₹{per_person}/person)"
                ),
            }

        if mode == "Bus":
            per_passenger = max(250, _format_currency(round(valid_dist * 1.8)))
            total_cost = _format_currency(per_passenger * travellers)
            return {
                "transport_type": mode,
                "transport_rate": per_passenger,
                "transport_cost": total_cost,
                "transport_per_person": per_passenger,
                "transport_is_group_total": False,
                "route_distance_used": True,
                "route_distance_km": valid_dist,
                "vehicle_mileage": None,
                "fuel_price": None,
                "transport_calc_method": "route_fare_estimate",
                "transport_label_note": "Estimated bus ticket fare based on route distance (not live fare)",
                "transport_formula_text": (
                    f"{travellers} traveller(s) × ₹{per_passenger}/person "
                    f"(approx. ₹1.80/km × {valid_dist} km estimated bus fare)"
                ),
            }

        if mode == "Train":
            per_passenger = max(180, _format_currency(round(valid_dist * 1.2)))
            total_cost = _format_currency(per_passenger * travellers)
            return {
                "transport_type": mode,
                "transport_rate": per_passenger,
                "transport_cost": total_cost,
                "transport_per_person": per_passenger,
                "transport_is_group_total": False,
                "route_distance_used": True,
                "route_distance_km": valid_dist,
                "vehicle_mileage": None,
                "fuel_price": None,
                "transport_calc_method": "route_fare_estimate",
                "transport_label_note": "Estimated rail fare based on distance (not live IRCTC ticket price)",
                "transport_formula_text": (
                    f"{travellers} traveller(s) × ₹{per_passenger}/person "
                    f"(approx. ₹1.20/km × {valid_dist} km estimated train fare)"
                ),
            }

        if mode == "Flight":
            per_passenger = _format_currency(round(2200 + valid_dist * 3.5))
            total_cost = _format_currency(per_passenger * travellers)
            return {
                "transport_type": mode,
                "transport_rate": per_passenger,
                "transport_cost": total_cost,
                "transport_per_person": per_passenger,
                "transport_is_group_total": False,
                "route_distance_used": True,
                "route_distance_km": valid_dist,
                "vehicle_mileage": None,
                "fuel_price": None,
                "transport_calc_method": "route_fare_estimate",
                "transport_label_note": "Estimated airfare scaling with distance (not live airline price)",
                "transport_formula_text": (
                    f"{travellers} traveller(s) × ₹{per_passenger}/person "
                    f"(₹2,200 base + ₹3.50/km × {valid_dist} km estimated airfare)"
                ),
            }

        if mode == "Cab":
            total_cost = max(300, _format_currency(round(valid_dist * 14.0)))
            per_person = _format_currency(total_cost / travellers)
            return {
                "transport_type": mode,
                "transport_rate": total_cost,
                "transport_cost": total_cost,
                "transport_per_person": per_person,
                "transport_is_group_total": True,
                "route_distance_used": True,
                "route_distance_km": valid_dist,
                "vehicle_mileage": None,
                "fuel_price": None,
                "transport_calc_method": "route_cab_estimate",
                "transport_label_note": "Estimated intercity cab fare from route distance (not live Uber/Ola price)",
                "transport_formula_text": (
                    f"{valid_dist} km × ₹14/km cab estimate = ₹{total_cost} total "
                    f"(approx. ₹{per_person}/person; book via Uber/Ola for live quotes)"
                ),
            }

        # Walking
        return {
            "transport_type": mode,
            "transport_rate": 0,
            "transport_cost": 0,
            "transport_per_person": 0,
            "transport_is_group_total": True,
            "route_distance_used": True,
            "route_distance_km": valid_dist,
            "vehicle_mileage": None,
            "fuel_price": None,
            "transport_calc_method": "walking",
            "transport_label_note": "Walking route (no ticket or fuel cost)",
            "transport_formula_text": f"₹0 ({valid_dist} km walking route)",
        }

    # Fallback when live Google Routes distance is unavailable (e.g. missing API key/offline)
    fallback_rate = TRANSPORT_RATES.get(mode, TRANSPORT_RATES.get(transport_type, 1000))
    total_cost = _format_currency(travellers * fallback_rate)
    return {
        "transport_type": mode,
        "transport_rate": fallback_rate,
        "transport_cost": total_cost,
        "transport_per_person": fallback_rate,
        "transport_is_group_total": False,
        "route_distance_used": False,
        "route_distance_km": None,
        "vehicle_mileage": resolved_mileage,
        "fuel_price": resolved_fuel_price,
        "transport_calc_method": "fallback_flat_estimate",
        "transport_label_note": "Fallback demo estimate (live route distance unavailable)",
        "transport_formula_text": (
            f"{travellers} traveller(s) × ₹{fallback_rate}/person "
            f"({mode} fallback estimate — route distance unavailable)"
        ),
    }


def calculate_trip_budget(trip_details, recommendations=None, days=None, route_distance_km=None):
    """
    Calculate estimated trip expenses and compare against the user's budget.

    Distinguishes per-person vs total-group amounts and never double-counts transport.
    """
    trip = trip_details if isinstance(trip_details, dict) else {}

    travellers = _safe_int(trip.get("travellers"), default=1, minimum=1)
    trip_days = calculate_trip_days(
        trip.get("start_date"),
        trip.get("end_date"),
        explicit_days=days,
    )
    nights = max(trip_days - 1, 0)

    user_budget = _safe_non_negative_number(trip.get("budget"), default=0)

    accommodation_type = str(trip.get("accommodation") or "Budget").strip().title()
    if accommodation_type not in ACCOMMODATION_RATES:
        accommodation_type = "Budget"

    effective_distance = (
        route_distance_km
        if route_distance_km is not None
        else trip.get("route_distance_km")
    )

    # 1. Accommodation (ceil(travellers / 2) rooms for (days - 1) nights)
    rooms = math.ceil(travellers / 2)
    room_rate = ACCOMMODATION_RATES[accommodation_type]
    accommodation_cost = _format_currency(rooms * nights * room_rate)
    accommodation_per_person = _format_currency(accommodation_cost / travellers)

    # 2. Food (per person per day)
    food_rate = FOOD_RATES[accommodation_type]
    food_cost = _format_currency(travellers * trip_days * food_rate)
    food_per_person = _format_currency(trip_days * food_rate)

    # 3. Route-distance-aware Transportation cost (calculated exactly once)
    transport_info = calculate_transport_expense(
        transport_type=trip.get("transport"),
        travellers=travellers,
        route_distance_km=effective_distance,
        vehicle_mileage=trip.get("vehicle_mileage"),
        fuel_price=trip.get("fuel_price"),
    )
    transport_cost = transport_info["transport_cost"]

    # 4. Activities (based on Phase 5 recommended attractions)
    rec_list = recommendations if isinstance(recommendations, list) else []
    activities_per_person = 0.0
    valid_activities_count = 0
    for place in rec_list:
        if isinstance(place, dict):
            cost = _safe_non_negative_number(place.get("approximate_cost"), default=0)
            activities_per_person += cost
            valid_activities_count += 1
    activities_per_person = _format_currency(activities_per_person)
    activities_cost = _format_currency(activities_per_person * travellers)

    # 5. Other expenses (miscellaneous buffer per person per day)
    other_per_person = _format_currency(trip_days * OTHER_EXPENSE_PER_PERSON_PER_DAY)
    other_cost = _format_currency(travellers * other_per_person)

    # Totals and comparison (summed cleanly once across categories)
    total_estimated_cost = _format_currency(
        accommodation_cost + food_cost + transport_cost + activities_cost + other_cost
    )
    total_per_person = _format_currency(total_estimated_cost / travellers)
    remaining_budget = _format_currency(user_budget - total_estimated_cost)

    if remaining_budget >= 0:
        budget_status = "Within Budget"
        over_budget_by = 0
    else:
        budget_status = "Over Budget"
        over_budget_by = _format_currency(abs(remaining_budget))

    return {
        "user_budget": user_budget,
        "days": trip_days,
        "nights": nights,
        "travellers": travellers,
        "rooms": rooms,
        "accommodation_type": accommodation_type,
        "room_rate": room_rate,
        "accommodation_cost": accommodation_cost,
        "accommodation_per_person": accommodation_per_person,
        "food_rate": food_rate,
        "food_cost": food_cost,
        "food_per_person": food_per_person,
        "transport_type": transport_info["transport_type"],
        "transport_rate": transport_info["transport_rate"],
        "transport_cost": transport_cost,
        "transport_per_person": transport_info["transport_per_person"],
        "transport_is_group_total": transport_info["transport_is_group_total"],
        "transport_calc_method": transport_info["transport_calc_method"],
        "transport_label_note": transport_info["transport_label_note"],
        "transport_formula_text": transport_info["transport_formula_text"],
        "vehicle_mileage": transport_info["vehicle_mileage"],
        "fuel_price": transport_info["fuel_price"],
        "route_distance_used": transport_info["route_distance_used"],
        "route_distance_km": transport_info["route_distance_km"],
        "activities_count": valid_activities_count,
        "activities_per_person": activities_per_person,
        "activities_cost": activities_cost,
        "other_rate": OTHER_EXPENSE_PER_PERSON_PER_DAY,
        "other_per_person": other_per_person,
        "other_cost": other_cost,
        "total_per_person": total_per_person,
        "total_estimated_cost": total_estimated_cost,
        "remaining_budget": remaining_budget,
        "budget_status": budget_status,
        "over_budget_by": over_budget_by,
    }
