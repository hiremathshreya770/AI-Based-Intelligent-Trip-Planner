"""
Rule-Based Day-Wise Itinerary Generator (Phase 9 - Parts C-G, J, K).

Combines:
- Phase 5 content-based attraction recommendations
- Phase 6 budget estimation
- Phase 7 weather & suitability analysis
- Phase 8 route/distance ordering (nearest-neighbor heuristic)
- Phase 9 hotel and food recommendations

Uses explainable rule-based scheduling (NOT a black-box deep learning model)
and clearly labels demo/estimated prices and fallback states.
"""

from datetime import datetime, timedelta

from services.budget_calculator import calculate_trip_budget, calculate_trip_days
from services.destination_service import get_destination_guide
from services.food_service import recommend_food
from services.hotel_service import recommend_hotels
from services.maps_service import attach_attractions_to_route, build_travel_route, haversine_km
from services.recommendation import DEMO_ATTRACTIONS, get_recommendations
from services.weather_service import (
    INDOOR_CATEGORIES,
    OUTDOOR_CATEGORIES,
    attach_selected_places_weather,
    get_route_and_destination_weather,
    get_weather_and_suggestions,
    get_weather_suggestions,
)


def _format_day_date(start_date_str, offset):
    """Return formatted date string (e.g. '2026-12-05') for day offset, or None."""
    try:
        start = datetime.strptime(str(start_date_str).strip(), "%Y-%m-%d").date()
        return (start + timedelta(days=offset)).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return None


def _get_dataset_indoor_places(destination):
    """Return indoor attractions existing in DEMO_ATTRACTIONS for the destination."""
    cleaned = " ".join(str(destination or "").split()).lower()
    return [
        dict(place)
        for place in DEMO_ATTRACTIONS
        if place["destination"].lower() == cleaned
        and str(place.get("category", "")).strip().lower() in INDOOR_CATEGORIES
    ]


def _rotate_list(items, shift):
    """Deterministically rotate a list without mutating the original."""
    if not items:
        return []
    offset = shift % len(items)
    if offset == 0:
        return list(items)
    return list(items[offset:]) + list(items[:offset])


def _apply_variant_to_places(places, variant):
    """
    Create an alternative valid route-preserving arrangement when regenerating.

    - Variant 0: default top-ranked / route-ordered sequence
    - Odd variants: reverse route order (keeps nearby stops grouped together)
    - Even variants >= 2: rotate start cluster along the ordered list
    """
    if len(places) <= 1 or variant <= 0:
        return list(places)
    if variant % 2 == 1:
        return list(reversed(places))
    return _rotate_list(places, variant)


def _format_travel_time_label(place, maps_available):
    """Return readable travel time text for a slot."""
    if not maps_available:
        return "Route info unavailable"
    mins = place.get("travel_time_from_prev")
    dist = place.get("distance_from_prev")
    if mins is not None and dist is not None:
        return f"~{mins} min ({dist} km from previous stop)"
    if place.get("location"):
        return f"Local arrival at {place['location']}"
    return "Local transfer"


def _build_attraction_slot(
    time_of_day,
    place,
    weather_available,
    weather_category,
    weather_desc,
    weather_condition_text,
    maps_available,
    indoor_attractions,
    indoor_restaurants,
    indoor_cursor,
    travellers,
):
    """
    Build a single Morning/Afternoon/Evening attraction slot, applying
    weather-based indoor substitution when rainy or stormy.
    """
    is_outdoor = str(place.get("category", "")).strip().lower() in OUTDOOR_CATEGORIES
    is_afternoon_hot = (
        weather_available
        and weather_category == "very_hot"
        and is_outdoor
        and str(time_of_day).lower() == "afternoon"
    )
    weather_unsuitable = (
        weather_available
        and is_outdoor
        and (weather_category in ("rainy", "storm") or is_afternoon_hot)
    )

    if weather_unsuitable:
        original_name = place.get("name", "Outdoor Attraction")
        original_cat = str(place.get("category", "outdoor")).lower()
        if weather_category == "storm":
            warning_text = (
                f"Severe weather warning ({weather_condition_text.lower()}): "
                f"outdoor {original_cat} activity ({original_name}) replaced with a safer indoor alternative."
            )
        elif is_afternoon_hot:
            warning_text = (
                f"Hot weather alert ({weather_condition_text.lower()}): avoided outdoor {original_cat} activity "
                f"({original_name}) during peak afternoon hours and switched indoors."
            )
        else:
            warning_text = (
                f"Outdoor {original_cat} activity ({original_name}) adjusted because of expected "
                f"{weather_condition_text.lower()}."
            )

        # Pick an indoor alternative strictly from the application's dataset
        if indoor_attractions:
            alt = indoor_attractions[indoor_cursor % len(indoor_attractions)]
            indoor_cursor += 1
            alt_cost = int(round(float(alt.get("approximate_cost", 0)) * travellers))
            return {
                "time_of_day": time_of_day,
                "title": alt["name"],
                "category": alt.get("category", "Indoor"),
                "description": alt.get("description", "Indoor attraction from demo dataset."),
                "estimated_cost": alt_cost,
                "travel_time": "Local indoor transfer" if maps_available else "Route info unavailable",
                "weather_status": "Weather-based adjustment",
                "weather_adjusted": True,
                "original_activity": original_name,
                "adjustment_note": warning_text,
            }, indoor_cursor

        if indoor_restaurants:
            alt_food = indoor_restaurants[indoor_cursor % len(indoor_restaurants)]
            indoor_cursor += 1
            alt_cost = int(round(float(alt_food.get("approximate_cost", 0)) * travellers))
            return {
                "time_of_day": time_of_day,
                "title": alt_food["name"],
                "category": f"Indoor Food ({alt_food.get('cuisine', 'Local')})",
                "description": alt_food.get("description", "Indoor local dining experience."),
                "estimated_cost": alt_cost,
                "travel_time": "Local indoor transfer" if maps_available else "Route info unavailable",
                "weather_status": "Weather-based adjustment",
                "weather_adjusted": True,
                "original_activity": original_name,
                "adjustment_note": warning_text,
            }, indoor_cursor

        return {
            "time_of_day": time_of_day,
            "title": "Flexible Indoor Break",
            "category": "Weather Precaution",
            "description": "Consider sheltering indoors until outdoor conditions improve.",
            "estimated_cost": 0,
            "travel_time": "Not applicable",
            "weather_status": "Weather-based adjustment",
            "weather_adjusted": True,
            "original_activity": original_name,
            "adjustment_note": warning_text,
        }, indoor_cursor

    cost_total = int(round(float(place.get("approximate_cost", 0) or 0) * travellers))
    if weather_available:
        if weather_category == "very_hot" and is_outdoor:
            w_status = f"{weather_desc} — Hot weather (visit early/late; avoid midday heat)"
        elif weather_category == "storm":
            w_status = f"{weather_desc} — Severe weather caution"
        elif is_outdoor:
            w_status = f"{weather_desc} — Good for outdoor sightseeing"
        else:
            w_status = f"{weather_desc} — Suitable"
    else:
        w_status = "Weather unavailable — standard schedule"

    return {
        "time_of_day": time_of_day,
        "title": place.get("name", "Sightseeing Stop"),
        "category": place.get("category", "Attraction"),
        "description": place.get("description") or place.get("short_description", ""),
        "location": place.get("location", ""),
        "google_maps_url": place.get("google_maps_url", ""),
        "directions_url": place.get("directions_url", ""),
        "estimated_cost": cost_total,
        "travel_time": _format_travel_time_label(place, maps_available),
        "weather_status": w_status,
        "weather_adjusted": False,
        "original_activity": None,
        "adjustment_note": None,
    }, indoor_cursor


def _pick_nearby_food_spot(restaurants_pool, anchor_places, used_names, prefer_indoor=False):
    """Select the geographically closest (or best indoor) food place near day attractions."""
    if not restaurants_pool:
        return None

    anchor_coords = [
        (float(p["lat"]), float(p["lon"]))
        for p in (anchor_places or [])
        if isinstance(p, dict) and p.get("lat") is not None and p.get("lon") is not None
    ]

    best_spot = None
    best_score = float("inf")
    for idx, spot in enumerate(restaurants_pool):
        name = str(spot.get("name") or "").strip()
        if not name:
            continue
        penalty = 200.0 if name.lower() in used_names else 0.0
        if prefer_indoor and not spot.get("is_indoor", True):
            penalty += 50.0
        slat, slon = spot.get("lat"), spot.get("lon")
        if anchor_coords and slat is not None and slon is not None:
            dist = min(haversine_km(alat, alon, float(slat), float(slon)) for alat, alon in anchor_coords)
        else:
            dist = 20.0 + idx * 0.5
        score = dist + penalty
        if score < best_score:
            best_score = score
            best_spot = dict(spot)
            if anchor_coords and slat is not None and slon is not None:
                best_spot["approx_km_away"] = round(dist, 1)
    if best_spot and best_spot.get("name"):
        used_names.add(best_spot["name"].lower())
    return best_spot


def _sort_places_by_proximity(places, center_coords=None):
    """Order attractions using greedy nearest-neighbor spatial clustering to reduce backtracking."""
    if len(places) <= 2:
        return list(places)
    with_coords = [p for p in places if p.get("lat") is not None and p.get("lon") is not None]
    without_coords = [p for p in places if p.get("lat") is None or p.get("lon") is None]
    if len(with_coords) <= 1:
        return list(places)

    remaining = list(with_coords)
    ordered = []
    if center_coords and center_coords.get("lat") is not None and center_coords.get("lon") is not None:
        cur_lat, cur_lon = float(center_coords["lat"]), float(center_coords["lon"])
    else:
        first = remaining.pop(0)
        ordered.append(first)
        cur_lat, cur_lon = float(first["lat"]), float(first["lon"])

    while remaining:
        nxt_idx = min(
            range(len(remaining)),
            key=lambda i: haversine_km(cur_lat, cur_lon, float(remaining[i]["lat"]), float(remaining[i]["lon"])),
        )
        nxt = remaining.pop(nxt_idx)
        ordered.append(nxt)
        cur_lat, cur_lon = float(nxt["lat"]), float(nxt["lon"])
    return ordered + without_coords


def generate_itinerary(
    trip_details,
    recommendations_result=None,
    budget_summary=None,
    weather_result=None,
    route_result=None,
    variant=0,
    destination_guide=None,
):
    """
    Generate a personalized, explainable day-wise trip itinerary combining
    all previous phases plus hotel and food recommendations.
    """
    trip = trip_details if isinstance(trip_details, dict) else {}
    origin = " ".join(str(trip.get("origin") or "").split())
    destination = " ".join(str(trip.get("destination") or "").split()) or "Selected Destination"
    interests = trip.get("interests") or []
    accommodation_pref = trip.get("accommodation") or "Moderate"
    transport_pref = trip.get("transport") or "Car"

    try:
        travellers = max(int(float(trip.get("travellers") or 1)), 1)
    except (TypeError, ValueError):
        travellers = 1

    try:
        user_budget = max(float(trip.get("budget") or 0), 0.0)
    except (TypeError, ValueError):
        user_budget = 0.0

    raw_days = calculate_trip_days(trip.get("start_date"), trip.get("end_date"))
    days = min(raw_days, 30)
    nights = max(days - 1, 0)
    days_capped = raw_days > 30

    # Ensure prior phase results exist if caller did not pass them
    if route_result is None:
        route_result = build_travel_route(
            destination=destination,
            recommendations=recommendations_result.get("recommendations") if recommendations_result else None,
            transport_preference=transport_pref,
            weather_result=weather_result,
            origin=origin,
        )

    if weather_result is None:
        weather_result = get_route_and_destination_weather(
            origin_name=origin,
            destination_name=destination,
            start_date=trip.get("start_date"),
            end_date=trip.get("end_date"),
            route_result=route_result,
        )

    if recommendations_result is None:
        recommendations_result = get_recommendations(
            destination=destination,
            interests=interests,
            budget=user_budget,
            travellers=travellers,
            weather_result=weather_result,
        )
    rec_places = recommendations_result.get("recommendations") or []

    if destination_guide is None:
        destination_guide = get_destination_guide(
            destination=destination,
            origin=origin,
            start_date=trip.get("start_date"),
            end_date=trip.get("end_date"),
            budget=user_budget,
            accommodation=accommodation_pref,
            travellers=travellers,
            interests=interests,
            weather_result=weather_result,
            route_result=route_result,
        )

    if rec_places and not (route_result.get("attraction_stops") or route_result.get("stops")):
        route_result = attach_attractions_to_route(
            route_result,
            recommendations=rec_places,
            weather_result=weather_result,
        )

    if weather_result.get("available") and rec_places:
        weather_result = dict(weather_result)
        weather_result["suggestions"] = get_weather_suggestions(
            weather_result["weather"],
            destination,
            recommendations=rec_places,
        )
    if rec_places and not weather_result.get("selected_places_weather"):
        weather_result = attach_selected_places_weather(
            weather_result,
            rec_places,
            trip.get("start_date"),
            trip.get("end_date"),
            extra_places=trip.get("selected_places"),
        )

    if budget_summary is None:
        budget_summary = calculate_trip_budget(
            trip,
            rec_places,
            route_distance_km=route_result.get("distance_km"),
        )

    weather_available = bool(weather_result and weather_result.get("available"))
    if weather_available:
        weather_data = weather_result["weather"]
        weather_suggestions = weather_result.get("suggestions") or {}
        weather_category = weather_suggestions.get("weather_category", "clear")
        weather_desc = f"{weather_data.get('condition', 'Clear')} ({weather_data.get('temperature')}°C)"
        weather_condition_text = str(
            weather_data.get("description") or weather_data.get("condition") or "inclement weather"
        ).strip()
        weather_banner = (
            weather_suggestions.get("safety_warning")
            or f"Open-Meteo weather ({weather_data.get('weather_date') or 'current'}): "
               f"{weather_data.get('description', weather_data.get('condition'))}, "
               f"{weather_data.get('temperature')}°C."
        )
    elif weather_result and (weather_result.get("forecast_message") or weather_result.get("error_message")):
        weather_category = "unknown"
        weather_desc = "Forecast unavailable"
        weather_condition_text = "inclement weather"
        lead_msg = weather_result.get("forecast_message") or weather_result.get("error_message")
        weather_banner = (
            f"{lead_msg} "
            f"{weather_result.get('guidance_message') or 'General weather-based planning guidance is available.'}"
        )
    else:
        weather_category = "unknown"
        weather_desc = "Unavailable"
        weather_condition_text = "inclement weather"
        weather_banner = "Live weather information is currently unavailable — standard itinerary used."

    maps_available = bool(route_result and route_result.get("route_available"))
    route_dist = route_result.get("distance_km") if route_result else None
    route_dur = route_result.get("duration") if route_result else None
    suggested_stops = (route_result.get("suggested_stops") or []) if route_result else []

    if maps_available and route_dist is not None:
        stops_text = (
            f" Suggested stops: {', '.join(s['place_name'] for s in suggested_stops)}."
            if suggested_stops else ""
        )
        route_banner = (
            f"Route {origin or 'Origin'} → {destination} ({transport_pref}): "
            f"{route_dist} km, estimated travel time {route_dur}.{stops_text}"
        )
    elif origin:
        route_banner = (
            f"Route {origin} → {destination} ({transport_pref}): "
            f"{route_result.get('error_message') or 'Route information is currently unavailable.'}"
        )
    else:
        route_banner = "Route information is currently unavailable — activities ordered by preference score."

    ordered_attractions = (
        route_result.get("attraction_stops")
        or route_result.get("stops")
        or route_result.get("route_stops")
        or []
    )
    rec_by_name = {
        str(p.get("name", "")).strip().lower(): p
        for p in rec_places
        if isinstance(p, dict) and p.get("name")
    }
    base_places = []
    seen_names = set()
    guide_by_name = {
        str(g.get("name", "")).strip().lower(): g
        for g in (destination_guide.get("tourist_attractions") or [])
        if isinstance(g, dict) and g.get("name")
    }
    for stop in ordered_attractions:
        if not isinstance(stop, dict):
            continue
        key = str(stop.get("name", "")).strip().lower()
        merged = dict(guide_by_name.get(key, {}))
        merged.update(rec_by_name.get(key, {}))
        merged.update(stop)
        base_places.append(merged)
        if key:
            seen_names.add(key)
    for rec in rec_places:
        if isinstance(rec, dict):
            key = str(rec.get("name", "")).strip().lower()
            if key not in seen_names:
                merged = dict(guide_by_name.get(key, {}))
                merged.update(rec)
                base_places.append(merged)
                seen_names.add(key)
    # Dynamically expand overflow days (or non-demo cities) with live destination attractions
    overflow_places = []
    for guide_attr in (destination_guide.get("tourist_attractions") or []):
        key = str(guide_attr.get("name", "")).strip().lower()
        if key and key not in seen_names:
            overflow_places.append({
                "name": guide_attr["name"],
                "category": guide_attr.get("category", "Attraction"),
                "description": guide_attr.get("short_description", ""),
                "location": guide_attr.get("location", ""),
                "google_maps_url": guide_attr.get("google_maps_url", ""),
                "directions_url": guide_attr.get("directions_url", ""),
                "approximate_cost": 0,
                "lat": guide_attr.get("lat"),
                "lon": guide_attr.get("lon"),
            })
            seen_names.add(key)

    overflow_sorted = _sort_places_by_proximity(
        overflow_places,
        center_coords=(base_places[-1] if base_places else (route_result or {}).get("destination_coords")),
    )
    base_places = base_places + overflow_sorted

    daily_weather_map = {
        d["date"]: d
        for d in (weather_result.get("daily_weather") or [])
        if isinstance(d, dict) and d.get("date")
    }

    # Hotels & Food Recommendations
    hotel_result = recommend_hotels(
        destination=destination,
        budget=user_budget,
        accommodation_preference=accommodation_pref,
        travellers=travellers,
        days=days,
    )
    primary_hotel = hotel_result["primary_hotel"]

    route_locations = [
        f"{p.get('name', '')} {p.get('location', '')}" for p in base_places
    ]
    prefer_indoor_food = weather_available and weather_category in ("rainy", "storm")
    food_result = recommend_food(
        destination=destination,
        interests=interests,
        budget=user_budget,
        travellers=travellers,
        days=days,
        route_locations=route_locations,
        prefer_indoor=prefer_indoor_food,
    )
    restaurants = food_result["restaurants"]
    guide_restaurants = destination_guide.get("restaurants") or []
    combined_food_pool = []
    seen_food_keys = set()
    for fr in list(restaurants) + list(guide_restaurants):
        fk = str(fr.get("name") or "").strip().lower()
        if fk and fk not in seen_food_keys:
            seen_food_keys.add(fk)
            norm_fr = dict(fr)
            norm_fr.setdefault("group_cost", int(round(float(norm_fr.get("approximate_cost") or 0) * travellers)))
            norm_fr.setdefault("description", norm_fr.get("famous_dishes") or f"{norm_fr.get('cuisine', 'Local dining')} in {norm_fr.get('location', destination)}.")
            combined_food_pool.append(norm_fr)

    indoor_restaurants = [r for r in combined_food_pool if r.get("is_indoor", True)]
    indoor_attractions = _get_dataset_indoor_places(destination) + [
        {
            "name": a["name"],
            "category": a["category"],
            "description": a["short_description"],
            "approximate_cost": 0,
            "location": a.get("location", ""),
            "google_maps_url": a.get("google_maps_url", ""),
        }
        for a in (destination_guide.get("tourist_attractions") or [])
        if str(a.get("category", "")).strip().lower() in INDOOR_CATEGORIES
        and a["name"].lower() not in {x["name"].lower() for x in _get_dataset_indoor_places(destination)}
    ]
    things_to_do_pool = destination_guide.get("things_to_do") or []

    # Apply regeneration variant cleanly while respecting preferences & proximity
    try:
        safe_variant = max(int(variant), 0)
    except (TypeError, ValueError):
        safe_variant = 0

    scheduled_places = _apply_variant_to_places(base_places, safe_variant)
    rotated_restaurants = _rotate_list(combined_food_pool, safe_variant)
    used_nearby_food = set()

    # Build Day-Wise Schedule (Morning / Afternoon / Evening)
    daily_plan = []
    place_idx = 0
    food_idx = 0
    indoor_cursor = safe_variant

    def next_attraction():
        nonlocal place_idx
        if not scheduled_places:
            return None
        if place_idx < len(scheduled_places):
            item = scheduled_places[place_idx]
            place_idx += 1
            return item
        return None

    def next_restaurant():
        nonlocal food_idx
        if not rotated_restaurants:
            return None
        item = rotated_restaurants[food_idx % len(rotated_restaurants)]
        food_idx += 1
        return item

    for day_offset in range(days):
        day_num = day_offset + 1
        date_label = _format_day_date(trip.get("start_date"), day_offset)
        day_weather = daily_weather_map.get(date_label) if date_label else None
        if day_weather and day_weather.get("available"):
            dw_available = True
            dw_category = day_weather.get("weather_category", "clear")
            dw_desc = (
                f"{day_weather.get('weather_condition', 'Clear')} "
                f"({day_weather.get('temperature_min')}–{day_weather.get('temperature_max')}°C)"
            )
            dw_cond_text = str(
                day_weather.get("description") or day_weather.get("weather_condition") or "inclement weather"
            ).strip()
        elif day_weather and not day_weather.get("available"):
            dw_available = False
            dw_category = "unknown"
            dw_desc = "Forecast unavailable"
            dw_cond_text = "inclement weather"
        else:
            dw_available = weather_available
            dw_category = weather_category
            dw_desc = weather_desc
            dw_cond_text = weather_condition_text

        slots = []
        morning_place = None
        afternoon_place = None

        # --- MORNING SLOT ---
        if day_num == 1 and days > 1:
            route_intro = ""
            if origin:
                if maps_available and route_dist is not None:
                    route_intro = f"Travel from {origin} to {destination} via {transport_pref} ({route_dist} km, est. {route_dur}). "
                else:
                    route_intro = f"Travel from {origin} to {destination} via {transport_pref}. "
            if suggested_stops:
                route_intro += (
                    "Suggested stops along corridor: "
                    + ", ".join(s["place_name"] for s in suggested_stops)
                    + ". "
                )

            if primary_hotel:
                hotel_title = (
                    f"{origin} → {destination} Travel & Check-in at {primary_hotel['name']}"
                    if origin else f"Arrival & Check-in at {primary_hotel['name']}"
                )
                hotel_desc = (
                    f"{route_intro}Settle into {primary_hotel['area']} ({primary_hotel['category']} stay, "
                    f"estimated ₹{primary_hotel['price_per_night']}/night per room) and enjoy breakfast."
                )
            elif destination_guide.get("hotels"):
                first_guide_hotel = destination_guide["hotels"][0]
                hotel_title = (
                    f"{origin} → {destination} Travel & Stay Option: {first_guide_hotel['name']}"
                    if origin else f"Arrival in {destination} & Stay Option: {first_guide_hotel['name']}"
                )
                hotel_desc = (
                    f"{route_intro}Recommended stay area: {first_guide_hotel['location']} "
                    f"({first_guide_hotel['accommodation_type']} — {first_guide_hotel['price_per_night']})."
                )
            else:
                hotel_title = (
                    f"Travel {origin} → {destination} & Check-in"
                    if origin else f"Arrival in {destination} & Check-in"
                )
                hotel_desc = f"{route_intro}Arrive at your destination, check into your stay, and refresh for the afternoon."
            slots.append({
                "time_of_day": "Morning",
                "title": hotel_title,
                "category": "Travel & Stay",
                "description": hotel_desc,
                "estimated_cost": 0,
                "travel_time": (
                    f"{transport_pref} ({route_dist} km, {route_dur})"
                    if (maps_available and route_dist is not None) else f"Travel via {transport_pref}"
                ),
                "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                "weather_adjusted": False,
                "original_activity": None,
                "adjustment_note": None,
            })
        else:
            morning_place = next_attraction()
            if morning_place:
                slot, indoor_cursor = _build_attraction_slot(
                    "Morning",
                    morning_place,
                    dw_available,
                    dw_category,
                    dw_desc,
                    dw_cond_text,
                    maps_available,
                    indoor_attractions,
                    indoor_restaurants,
                    indoor_cursor,
                    travellers,
                )
                slots.append(slot)
            else:
                morning_food = next_restaurant()
                if morning_food:
                    slots.append({
                        "time_of_day": "Morning",
                        "title": f"Leisure Breakfast & {morning_food['name']}",
                        "category": "Local Food & Leisure",
                        "description": morning_food["description"],
                        "estimated_cost": morning_food["group_cost"],
                        "travel_time": f"In {morning_food['location']}",
                        "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                        "weather_adjusted": False,
                        "original_activity": None,
                        "adjustment_note": None,
                    })
                else:
                    slots.append({
                        "time_of_day": "Morning",
                        "title": f"Morning Walk & Local Exploration in {destination}",
                        "category": "Leisure",
                        "description": "Enjoy a relaxed morning exploring nearby streets and local markets.",
                        "estimated_cost": 0,
                        "travel_time": "Local walking",
                        "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                        "weather_adjusted": False,
                        "original_activity": None,
                        "adjustment_note": None,
                    })

        # --- AFTERNOON SLOT ---
        afternoon_place = next_attraction()
        if afternoon_place:
            slot, indoor_cursor = _build_attraction_slot(
                "Afternoon",
                afternoon_place,
                dw_available,
                dw_category,
                dw_desc,
                dw_cond_text,
                maps_available,
                indoor_attractions,
                indoor_restaurants,
                indoor_cursor,
                travellers,
            )
            slots.append(slot)
        else:
            afternoon_food = next_restaurant()
            if afternoon_food:
                slots.append({
                    "time_of_day": "Afternoon",
                    "title": f"Lunch & Local Exploration near {afternoon_food['location']}",
                    "category": f"Dining ({afternoon_food['cuisine']})",
                    "description": afternoon_food["description"],
                    "estimated_cost": afternoon_food["group_cost"],
                    "travel_time": f"Near {afternoon_food['location']}",
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })
            else:
                slots.append({
                    "time_of_day": "Afternoon",
                    "title": f"Sightseeing & Cultural Stroll in {destination}",
                    "category": "Flexible Sightseeing",
                    "description": "Explore neighborhood landmarks, shops, or scenic spots at a relaxed pace.",
                    "estimated_cost": 0,
                    "travel_time": "Local transfer",
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })

        # --- EVENING SLOT ---
        return_target = f" to {origin}" if origin else ""
        if day_num == days and days > 1:
            evening_food = next_restaurant()
            if evening_food:
                ev_title = f"Farewell Dinner at {evening_food['name']} & Return{return_target}"
                ev_desc = (
                    f"{evening_food['description']} Prepare for return journey{return_target} via {transport_pref}."
                )
                ev_cost = evening_food["group_cost"]
            else:
                ev_title = f"Evening Wrap-Up & Return{return_target} via {transport_pref}"
                ev_desc = f"Collect souvenirs, wrap up your trip, and depart{return_target} via {transport_pref}."
                ev_cost = 0
            slots.append({
                "time_of_day": "Evening",
                "title": ev_title,
                "category": "Dining & Departure",
                "description": ev_desc,
                "estimated_cost": ev_cost,
                "travel_time": f"Return via {transport_pref}",
                "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                "weather_adjusted": False,
                "original_activity": None,
                "adjustment_note": None,
            })
        elif day_num == 1 and days == 1 and len(scheduled_places) >= 2 and place_idx < len(scheduled_places):
            evening_food = next_restaurant()
            if evening_food:
                slots.append({
                    "time_of_day": "Evening",
                    "title": f"Dinner at {evening_food['name']} & Return{return_target}",
                    "category": f"Local Food ({evening_food['cuisine']})",
                    "description": f"{evening_food['description']} Conclude your 1-day trip{return_target} via {transport_pref}.",
                    "estimated_cost": evening_food["group_cost"],
                    "travel_time": f"In {evening_food['location']}",
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })
            else:
                slots.append({
                    "time_of_day": "Evening",
                    "title": f"Evening Local Food & Return{return_target} via {transport_pref}",
                    "category": "Dining & Departure",
                    "description": f"Enjoy local specialties before returning{return_target}.",
                    "estimated_cost": 0,
                    "travel_time": f"Return via {transport_pref}",
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })
        else:
            evening_todo = things_to_do_pool[day_offset % len(things_to_do_pool)] if things_to_do_pool else None
            evening_food = _pick_nearby_food_spot(rotated_restaurants, [p for p in (morning_place, afternoon_place) if p], used_nearby_food, prefer_indoor=dw_available and dw_category in ("rainy", "storm")) or next_restaurant()
            if evening_food:
                todo_tip = (
                    f" Evening activity suggestion: {evening_todo['title']} ({evening_todo['category']})."
                    if evening_todo else ""
                )
                slots.append({
                    "time_of_day": "Evening",
                    "title": evening_food["name"],
                    "category": f"Local Food ({evening_food['cuisine']})",
                    "description": f"{evening_food['description']}{todo_tip}",
                    "location": evening_food.get("location", ""),
                    "google_maps_url": evening_food.get("google_maps_url", ""),
                    "estimated_cost": evening_food["group_cost"],
                    "travel_time": (
                        f"~{evening_food['approx_km_away']} km from day's attractions ({evening_food['location']})"
                        if evening_food.get("approx_km_away") is not None
                        else f"Located in {evening_food['location']}"
                    ),
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })
            elif evening_todo:
                slots.append({
                    "time_of_day": "Evening",
                    "title": evening_todo["title"],
                    "category": evening_todo["category"],
                    "description": evening_todo["description"],
                    "location": evening_todo.get("location", ""),
                    "google_maps_url": evening_todo.get("google_maps_url", ""),
                    "estimated_cost": 0,
                    "travel_time": evening_todo.get("location") or "Local transfer",
                    "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                    "weather_adjusted": False,
                    "original_activity": None,
                    "adjustment_note": None,
                })
            else:
                extra_place = next_attraction()
                if extra_place:
                    slot, indoor_cursor = _build_attraction_slot(
                        "Evening",
                        extra_place,
                        dw_available,
                        dw_category,
                        dw_desc,
                        dw_cond_text,
                        maps_available,
                        indoor_attractions,
                        indoor_restaurants,
                        indoor_cursor,
                        travellers,
                    )
                    slots.append(slot)
                else:
                    slots.append({
                        "time_of_day": "Evening",
                        "title": f"Evening Local Market & Dinner in {destination}",
                        "category": "Dining & Leisure",
                        "description": "Relax at a local eatery and enjoy the evening atmosphere.",
                        "estimated_cost": 0,
                        "travel_time": "Local transfer",
                        "weather_status": dw_desc if dw_available else "Forecast unavailable — standard schedule",
                        "weather_adjusted": False,
                        "original_activity": None,
                        "adjustment_note": None,
                    })

        day_anchors = [p for p in (morning_place, afternoon_place) if p]
        prefer_in = dw_available and dw_category in ("rainy", "storm")

        # Breakfast (favor cafes / tiffin / bakeries), Lunch (closest to afternoon sights), Dinner (evening restaurant)
        breakfast_pool = [
            r for r in rotated_restaurants
            if any(k in f"{r.get('venue_type', '')} {r.get('cuisine', '')} {r.get('name', '')}".lower() for k in ("cafe", "tiffin", "bakery", "coffee", "breakfast", "dosa"))
        ] or rotated_restaurants
        breakfast_spot = _pick_nearby_food_spot(breakfast_pool, day_anchors, used_nearby_food, prefer_indoor=prefer_in)
        lunch_spot = _pick_nearby_food_spot(rotated_restaurants, day_anchors, used_nearby_food, prefer_indoor=prefer_in)
        dinner_spot = _pick_nearby_food_spot(rotated_restaurants, day_anchors, used_nearby_food, prefer_indoor=prefer_in)
        nearby_dining = lunch_spot or dinner_spot or breakfast_spot

        local_dishes = destination_guide.get("famous_local_food") or []
        local_dish_tip = local_dishes[day_offset % len(local_dishes)] if local_dishes else None

        daily_plan.append({
            "day_number": day_num,
            "date_label": date_label,
            "day_weather": day_weather,
            "nearby_dining": nearby_dining,
            "meal_recommendations": {
                "breakfast": breakfast_spot,
                "lunch": lunch_spot,
                "dinner": dinner_spot,
            },
            "local_dish_tip": local_dish_tip,
            "slots": slots,
        })

    # Collect helpful availability notices for partial/missing data edge cases
    notices = []
    if days_capped:
        notices.append("Trip duration capped at 30 days for itinerary display.")
    if not rec_places and not destination_guide.get("tourist_attractions"):
        notices.append(
            recommendations_result.get("status_message")
            or f"No attraction recommendations were found for {destination}; created a flexible travel schedule."
        )
    if hotel_result.get("status_message") and not destination_guide.get("hotels"):
        notices.append(hotel_result["status_message"])
    if food_result.get("status_message") and not destination_guide.get("restaurants"):
        notices.append(food_result["status_message"])

    return {
        "origin": origin,
        "destination": destination,
        "days": days,
        "nights": nights,
        "travellers": travellers,
        "transport_mode": transport_pref,
        "route_distance_km": route_dist,
        "route_duration": route_dur,
        "suggested_stops": suggested_stops,
        "variant": safe_variant,
        "hotels": hotel_result["hotels"],
        "primary_hotel": primary_hotel,
        "hotel_status_message": hotel_result["status_message"],
        "restaurants": restaurants[:4],
        "food_status_message": food_result["status_message"],
        "recommendations": rec_places,
        "destination_guide": destination_guide,
        "daily_plan": daily_plan,
        "daily_weather": weather_result.get("daily_weather") or [],
        "budget_summary": budget_summary,
        "weather_available": weather_available,
        "weather_banner": weather_banner,
        "weather_result": weather_result,
        "maps_available": maps_available,
        "route_banner": route_banner,
        "route_result": route_result,
        "notices": notices,
    }
