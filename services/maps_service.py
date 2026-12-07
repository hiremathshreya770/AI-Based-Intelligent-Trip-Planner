"""
Maps, Routes, Turn-by-Turn Directions, Consecutive Attraction Legs,
and External Cab Booking Links Service.

Primary routing uses Google Maps Platform Routes API v2 (Compute Routes) when
GOOGLE_MAPS_API_KEY is configured in environment variables.
When GOOGLE_MAPS_API_KEY is not configured, road modes (Car, Cab, Bike, Bus corridor)
use the real external OpenStreetMap OSRM Routing API without inventing routes.

Strict rules:
- Never hardcode routes or invent distances/durations when APIs fail.
- Never display car turn-by-turn road directions for Flight or Train modes.
- Official Uber (m.uber.com/ul) and Ola (book.olacabs.com) universal deep links
  pre-fill pickup/drop-off points without inventing cab prices or availability.
"""

import math
import os
import re
import time
from urllib.parse import urlencode

import requests

from services.weather_service import find_indian_place, load_india_places


GOOGLE_ROUTES_API_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
GOOGLE_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
OSRM_ROUTE_API_URL = "https://router.project-osrm.org/route/v1"

UBER_UNIVERSAL_LINK = "https://m.uber.com/ul/"
OLA_BOOK_WEB_LINK = "https://book.olacabs.com/"

ROUTE_CACHE_TTL_SECONDS = 900  # 15 minutes
_ROUTE_CACHE = {}

TRANSPORT_MODE_MAP = {
    "Car": "DRIVE",
    "Cab": "DRIVE",
    "Bike": "TWO_WHEELER",
    "Bike / Two Wheeler": "TWO_WHEELER",
    "Two Wheeler": "TWO_WHEELER",
    "Walking": "WALK",
    "Bus": "TRANSIT",
    "Train": "TRANSIT",
    "Flight": "AIR",
}

GOOGLE_URL_MODE_MAP = {
    "DRIVE": "driving",
    "TWO_WHEELER": "driving",
    "WALK": "walking",
    "TRANSIT": "transit",
    "AIR": "transit",
}

ROUTE_FIELD_MASK = ",".join([
    "routes.duration",
    "routes.distanceMeters",
    "routes.polyline.encodedPolyline",
    "routes.description",
    "routes.legs.distanceMeters",
    "routes.legs.duration",
    "routes.legs.startLocation",
    "routes.legs.endLocation",
    "routes.legs.steps.distanceMeters",
    "routes.legs.steps.staticDuration",
    "routes.legs.steps.navigationInstruction",
])


def clear_route_cache():
    """Clear in-memory route cache (helpful for tests)."""
    _ROUTE_CACHE.clear()


def _get_maps_api_key():
    """Return Google Maps API key from environment when configured."""
    return (os.getenv("GOOGLE_MAPS_API_KEY") or "").strip()


def _get_ola_token():
    """Return optional Ola affiliate XAPP token from environment when configured."""
    return (os.getenv("OLA_XAPP_TOKEN") or "").strip()


def map_transport_to_google_mode(transport_preference):
    """Map UI transport selection to Google Routes API v2 travelMode."""
    return TRANSPORT_MODE_MAP.get(str(transport_preference or "Car").strip(), "DRIVE")


def haversine_km(lat1, lon1, lat2, lon2):
    """Calculate great-circle distance in kilometers between two coordinates."""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 2)


def _parse_google_duration_seconds(duration_str):
    """Parse Google Routes v2 duration strings like '12345s' into integer seconds."""
    if not duration_str:
        return None
    match = re.match(r"^\s*(\d+(?:\.\d+)?)s\s*$", str(duration_str))
    if not match:
        return None
    return int(round(float(match.group(1))))


def format_duration_minutes(minutes):
    """Format duration minutes as clean human text like '3 hrs 15 mins'."""
    if minutes is None:
        return None
    mins = max(1, int(round(minutes)))
    days, rem_mins = divmod(mins, 1440)
    hours, mins_only = divmod(rem_mins, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hr{'s' if hours != 1 else ''}")
    if mins_only or not parts:
        parts.append(f"{mins_only} min{'s' if mins_only != 1 else ''}")
    return " ".join(parts)


def format_distance_short(meters):
    """Format meter distance cleanly as '1.4 km' or '450 m'."""
    if meters is None:
        return ""
    m = float(meters)
    if m >= 1000:
        return f"{round(m / 1000.0, 1)} km"
    return f"{int(round(m))} m"


def decode_polyline(encoded):
    """Decode a Google/OSRM Encoded Polyline string into a list of (lat, lon) tuples."""
    if not encoded:
        return []

    points = []
    index = 0
    lat = 0
    lng = 0
    length = len(encoded)

    while index < length:
        for is_lng in (False, True):
            shift = 0
            result = 0
            while index < length:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lng:
                lng += delta
            else:
                lat += delta
        points.append((lat / 1e5, lng / 1e5))

    return points


def build_cab_booking_links(pickup_name, dropoff_name, pickup_coords=None, dropoff_coords=None):
    """
    Build official Uber Universal Deep Link and Ola Web Deep Link with pre-filled
    pickup and drop-off locations. Never fabricates live availability or cab fares.
    """
    pickup_clean = " ".join(str(pickup_name or "").split()).strip()
    dropoff_clean = " ".join(str(dropoff_name or "").split()).strip()

    # 1. Official Uber Universal Link (https://m.uber.com/ul/?action=setPickup...)
    uber_params = [("action", "setPickup")]
    if pickup_coords and pickup_coords.get("lat") is not None and pickup_coords.get("lon") is not None:
        uber_params.extend([
            ("pickup[latitude]", str(pickup_coords["lat"])),
            ("pickup[longitude]", str(pickup_coords["lon"])),
            ("pickup[nickname]", pickup_clean or "Pickup Point"),
            ("pickup[formatted_address]", pickup_coords.get("display_name") or pickup_clean or "Pickup Point"),
        ])
    else:
        uber_params.append(("pickup", "my_location"))

    if dropoff_coords and dropoff_coords.get("lat") is not None and dropoff_coords.get("lon") is not None:
        uber_params.extend([
            ("dropoff[latitude]", str(dropoff_coords["lat"])),
            ("dropoff[longitude]", str(dropoff_coords["lon"])),
            ("dropoff[nickname]", dropoff_clean or "Destination"),
            ("dropoff[formatted_address]", dropoff_coords.get("display_name") or dropoff_clean or "Destination"),
        ])
    elif dropoff_clean:
        uber_params.extend([
            ("dropoff[nickname]", dropoff_clean),
            ("dropoff[formatted_address]", dropoff_clean),
        ])
    uber_url = f"{UBER_UNIVERSAL_LINK}?{urlencode(uber_params)}"

    # 2. Official Ola Web Deep Link (https://book.olacabs.com/?...)
    ola_params = [("dsw", "yes")]
    ola_token = _get_ola_token()
    if ola_token:
        ola_params.append(("utm_source", ola_token))
    if pickup_coords and pickup_coords.get("lat") is not None and pickup_coords.get("lon") is not None:
        ola_params.extend([
            ("lat", str(pickup_coords["lat"])),
            ("lng", str(pickup_coords["lon"])),
        ])
    if pickup_clean:
        ola_params.append(("address", pickup_clean))
    if dropoff_coords and dropoff_coords.get("lat") is not None and dropoff_coords.get("lon") is not None:
        ola_params.extend([
            ("drop_lat", str(dropoff_coords["lat"])),
            ("drop_lng", str(dropoff_coords["lon"])),
        ])
    if dropoff_clean:
        ola_params.append(("drop_address", dropoff_clean))
    ola_url = f"{OLA_BOOK_WEB_LINK}?{urlencode(ola_params)}"

    # 3. Google Maps Cab/Driving Fallback Link
    gmaps_url = _build_google_maps_link(
        pickup_coords.get("display_name") if isinstance(pickup_coords, dict) and pickup_coords.get("display_name") else pickup_clean,
        dropoff_coords.get("display_name") if isinstance(dropoff_coords, dict) and dropoff_coords.get("display_name") else dropoff_clean,
        transport_preference="Cab",
    )

    return {
        "pickup_name": pickup_clean or "Current Location",
        "dropoff_name": dropoff_clean or "Destination",
        "uber_url": uber_url,
        "ola_url": ola_url,
        "google_maps_url": gmaps_url,
        "ola_token_configured": bool(ola_token),
        "external_notice": (
            "Clicking Uber or Ola redirects you to their official external booking service "
            "with pickup and drop-off pre-filled. Live cab availability, real-time fares, and "
            "final booking confirmation must be completed directly on the provider platform."
        ),
    }


def geocode_place(place_name):
    """
    Resolve coordinates for a place using data/india_places.csv first,
    then Google Geocoding API (if key set), then Open-Meteo Geocoding fallback.
    """
    cleaned = " ".join(str(place_name or "").split()).strip()
    if not cleaned:
        return None

    local_match = find_indian_place(cleaned)
    if local_match and local_match.get("latitude") is not None and local_match.get("longitude") is not None:
        return {
            "place_id": local_match.get("place_id", ""),
            "name": local_match["place_name"],
            "display_name": local_match["display_name"],
            "state": local_match.get("state", ""),
            "district": local_match.get("district", ""),
            "lat": float(local_match["latitude"]),
            "lon": float(local_match["longitude"]),
            "source": "india_places.csv",
        }

    api_key = _get_maps_api_key()
    if not api_key:
        return None

    try:
        resp = requests.get(
            GOOGLE_GEOCODE_URL,
            params={"address": cleaned, "key": api_key, "region": "in"},
            timeout=6,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("status") == "OK" and payload.get("results"):
            top = payload["results"][0]
            loc = top["geometry"]["location"]
            return {
                "place_id": "",
                "name": cleaned,
                "display_name": top.get("formatted_address", cleaned),
                "state": "",
                "district": "",
                "lat": float(loc["lat"]),
                "lon": float(loc["lng"]),
                "source": "Google Geocoding API",
            }
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None

    return None


def _extract_google_steps(leg_raw):
    """Extract readable step-by-step navigation instructions from a Google Routes v2 leg."""
    steps = []
    for idx, step in enumerate(leg_raw.get("steps") or [], 1):
        nav = step.get("navigationInstruction") or {}
        instruction = (nav.get("instructions") or "").strip()
        if not instruction:
            maneuver = str(nav.get("maneuver") or "Continue").replace("_", " ").title()
            instruction = maneuver
        dist_m = step.get("distanceMeters")
        dur_s = _parse_google_duration_seconds(step.get("staticDuration"))
        dur_m = max(1, int(round(dur_s / 60.0))) if dur_s is not None and dur_s > 0 else None
        steps.append({
            "step_number": idx,
            "instruction": instruction,
            "distance_text": format_distance_short(dist_m),
            "duration_text": format_duration_minutes(dur_m) if dur_m else "",
        })
    return steps


def _format_osrm_step_instruction(step):
    """Turn an OSRM step object into a clean human-readable turn instruction."""
    maneuver = step.get("maneuver") or {}
    m_type = str(maneuver.get("type") or "continue").lower()
    modifier = str(maneuver.get("modifier") or "").strip()
    road_name = " ".join(str(step.get("name") or "").split()).strip()
    ref = " ".join(str(step.get("ref") or "").split()).strip()
    road_label = road_name or ref

    if m_type == "depart":
        base = "Start journey"
    elif m_type == "arrive":
        base = "Arrive at destination"
    elif m_type == "roundabout":
        exit_num = maneuver.get("exit")
        base = f"Take exit {exit_num} at roundabout" if exit_num else "Enter roundabout"
    elif m_type in ("turn", "end of road", "fork", "merge", "on ramp", "off ramp"):
        verb = "Merge" if m_type == "merge" else "Turn"
        base = f"{verb} {modifier}" if modifier else verb.capitalize()
    else:
        base = f"Continue {modifier}".strip() if modifier else "Continue straight"

    if road_label and m_type != "arrive":
        return f"{base} onto {road_label}"
    return base


def _extract_osrm_steps(leg_raw):
    """Extract readable step-by-step instructions from an OSRM leg."""
    steps = []
    for idx, step in enumerate(leg_raw.get("steps") or [], 1):
        dist_m = step.get("distance")
        dur_s = step.get("duration")
        dur_m = max(1, int(round(float(dur_s) / 60.0))) if dur_s is not None and float(dur_s) > 0 else None
        steps.append({
            "step_number": idx,
            "instruction": _format_osrm_step_instruction(step),
            "distance_text": format_distance_short(dist_m),
            "duration_text": format_duration_minutes(dur_m) if dur_m else "",
        })
    return steps


def _compute_routes_request(origin_coords, destination_coords, google_mode, api_key, intermediates=None):
    """Execute one Compute Routes v2 API request and return parsed route or None."""
    body = {
        "origin": {
            "location": {
                "latLng": {
                    "latitude": origin_coords["lat"],
                    "longitude": origin_coords["lon"],
                }
            }
        },
        "destination": {
            "location": {
                "latLng": {
                    "latitude": destination_coords["lat"],
                    "longitude": destination_coords["lon"],
                }
            }
        },
        "travelMode": google_mode,
        "computeAlternativeRoutes": False,
        "languageCode": "en-US",
        "units": "METRIC",
    }

    if intermediates:
        body["intermediates"] = [
            {"location": {"latLng": {"latitude": pt["lat"], "longitude": pt["lon"]}}}
            for pt in intermediates
        ]

    if google_mode in ("DRIVE", "TWO_WHEELER"):
        body["routingPreference"] = "TRAFFIC_UNAWARE"

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": ROUTE_FIELD_MASK,
    }

    resp = requests.post(
        GOOGLE_ROUTES_API_URL,
        json=body,
        headers=headers,
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    routes = data.get("routes") or []
    if not routes:
        return None
    return routes[0]


def _compute_osrm_route(waypoints, overview="full"):
    """
    Query the public OpenStreetMap OSRM Routing API for real road routing
    between 2 or more waypoints. Returns parsed response dict or raises RequestException.
    """
    coords_segment = ";".join(f"{pt['lon']},{pt['lat']}" for pt in waypoints)
    url = f"{OSRM_ROUTE_API_URL}/driving/{coords_segment}"
    resp = requests.get(
        url,
        params={
            "overview": overview,
            "steps": "true",
            "geometries": "polyline",
        },
        timeout=12,
    )
    resp.raise_for_status()
    data = resp.json()
    routes = data.get("routes") or []
    if data.get("code") != "Ok" or not routes:
        return None
    return routes[0]


def _parse_google_route_payload(raw_route, used_mode, transport_label, mode_note, provider):
    """Normalize a Google Compute Routes v2 route object."""
    distance_meters = raw_route.get("distanceMeters")
    duration_seconds = _parse_google_duration_seconds(raw_route.get("duration"))
    distance_km = round(float(distance_meters) / 1000.0, 1) if distance_meters is not None else None
    duration_minutes = int(round(duration_seconds / 60.0)) if duration_seconds is not None else None
    duration_text = format_duration_minutes(duration_minutes)

    encoded_polyline = (raw_route.get("polyline") or {}).get("encodedPolyline") or ""
    decoded = decode_polyline(encoded_polyline)
    route_coords = [[round(lat, 5), round(lon, 5)] for lat, lon in decoded]
    route_summary = (raw_route.get("description") or "").strip()

    legs_raw = raw_route.get("legs") or []
    legs = []
    all_steps = []
    for leg_idx, leg in enumerate(legs_raw, 1):
        l_dist_m = leg.get("distanceMeters")
        l_dur_s = _parse_google_duration_seconds(leg.get("duration"))
        l_mins = int(round(l_dur_s / 60.0)) if l_dur_s is not None else None
        leg_steps = _extract_google_steps(leg)
        all_steps.extend(leg_steps)
        legs.append({
            "leg_number": leg_idx,
            "distance_km": round(float(l_dist_m) / 1000.0, 1) if l_dist_m is not None else None,
            "duration_minutes": l_mins,
            "duration": format_duration_minutes(l_mins),
            "steps": leg_steps,
        })

    return {
        "ok": True,
        "distance_km": distance_km,
        "duration_minutes": duration_minutes,
        "duration": duration_text,
        "travel_mode": used_mode,
        "mode_note": mode_note,
        "route_summary": route_summary or f"{transport_label} Road / Transit Corridor",
        "legs": legs,
        "steps": all_steps[:40],
        "encoded_polyline": encoded_polyline,
        "route_coordinates": route_coords,
        "waypoints": [],
        "road_directions_omitted": False,
        "route_provider": provider,
    }


def _parse_osrm_route_payload(osrm_route, used_mode, transport_label, mode_note):
    """Normalize an OSRM route object."""
    distance_meters = osrm_route.get("distance")
    duration_seconds = osrm_route.get("duration")
    distance_km = round(float(distance_meters) / 1000.0, 1) if distance_meters is not None else None
    duration_minutes = int(round(float(duration_seconds) / 60.0)) if duration_seconds is not None else None
    duration_text = format_duration_minutes(duration_minutes)

    encoded_polyline = osrm_route.get("geometry") or ""
    decoded = decode_polyline(encoded_polyline)
    route_coords = [[round(lat, 5), round(lon, 5)] for lat, lon in decoded]

    legs = []
    all_steps = []
    leg_summaries = []
    for leg_idx, leg in enumerate(osrm_route.get("legs") or [], 1):
        l_dist_m = leg.get("distance")
        l_dur_s = leg.get("duration")
        l_mins = int(round(float(l_dur_s) / 60.0)) if l_dur_s is not None else None
        if leg.get("summary"):
            leg_summaries.append(str(leg["summary"]).strip())
        leg_steps = _extract_osrm_steps(leg)
        all_steps.extend(leg_steps)
        legs.append({
            "leg_number": leg_idx,
            "distance_km": round(float(l_dist_m) / 1000.0, 1) if l_dist_m is not None else None,
            "duration_minutes": l_mins,
            "duration": format_duration_minutes(l_mins),
            "steps": leg_steps,
        })

    return {
        "ok": True,
        "distance_km": distance_km,
        "duration_minutes": duration_minutes,
        "duration": duration_text,
        "travel_mode": used_mode,
        "mode_note": mode_note,
        "route_summary": ", ".join(leg_summaries) or f"{transport_label} Route via OpenStreetMap",
        "legs": legs,
        "steps": all_steps[:40],
        "encoded_polyline": encoded_polyline,
        "route_coordinates": route_coords,
        "waypoints": [],
        "road_directions_omitted": False,
        "route_provider": "OpenStreetMap OSRM Routing API",
    }


def compute_google_route(origin_coords, destination_coords, transport_preference="Car"):
    """
    Calculate FROM -> TO route using:
    - Flight: Geodesic aerial distance & flight corridor arc (NO car road directions).
    - Train: Google Routes API TRANSIT only (never falls back to car road directions).
    - Car / Cab / Bike / Bus: Google Routes API v2 when GOOGLE_MAPS_API_KEY is set,
      otherwise OpenStreetMap OSRM real road routing API.

    Never fabricates distance or duration if external APIs are unreachable.
    """
    if not origin_coords or not destination_coords:
        return {
            "ok": False,
            "error_message": "Route information is currently unavailable.",
            "reason": "Origin or destination coordinates could not be resolved.",
            "road_directions_omitted": False,
        }

    transport_label = str(transport_preference or "Car").strip()
    cache_key = (
        round(float(origin_coords["lat"]), 4),
        round(float(origin_coords["lon"]), 4),
        round(float(destination_coords["lat"]), 4),
        round(float(destination_coords["lon"]), 4),
        transport_label.lower(),
        bool(_get_maps_api_key()),
    )
    now = time.time()
    cached = _ROUTE_CACHE.get(cache_key)
    if cached and (now - cached[0]) < ROUTE_CACHE_TTL_SECONDS:
        return cached[1]

    # 1. Flight mode: never show car road directions
    if transport_label == "Flight":
        air_km = haversine_km(
            origin_coords["lat"],
            origin_coords["lon"],
            destination_coords["lat"],
            destination_coords["lon"],
        )
        # Commercial aviation reference (~650 km/h cruise + ~45 min airport buffer; clearly labelled estimate)
        est_mins = max(45, int(round((air_km / 650.0) * 60.0 + 45)))
        arc_points = _build_flight_arc(origin_coords, destination_coords, num_points=24)
        res = {
            "ok": True,
            "distance_km": round(air_km, 1),
            "duration_minutes": est_mins,
            "duration": f"~{format_duration_minutes(est_mins)} (est. air transit)",
            "travel_mode": "AIR",
            "mode_note": (
                "Aerial flight corridor shown (straight-line geodesic distance). "
                "Car turn-by-turn road directions are intentionally hidden for Flight mode; check airlines for live flight schedules."
            ),
            "route_summary": f"Direct Air Corridor ({round(air_km, 1)} km)",
            "legs": [],
            "steps": [],
            "encoded_polyline": "",
            "route_coordinates": [[round(lat, 5), round(lon, 5)] for lat, lon in arc_points],
            "waypoints": [],
            "road_directions_omitted": True,
            "route_provider": "Geodesic Aerial Distance Corridor",
        }
        _ROUTE_CACHE[cache_key] = (now, res)
        return res

    api_key = _get_maps_api_key()
    primary_mode = map_transport_to_google_mode(transport_label)

    # 2. Train mode: strictly Transit API only — NEVER fall back to car driving directions
    if transport_label == "Train":
        if not api_key:
            res = {
                "ok": False,
                "error_message": (
                    "Rail route details require a configured Google Maps API key with Transit access. "
                    "Car road directions are intentionally omitted for Train mode."
                ),
                "reason": "GOOGLE_MAPS_API_KEY not configured for TRANSIT routing.",
                "road_directions_omitted": True,
            }
            return res

        try:
            raw_train = _compute_routes_request(origin_coords, destination_coords, "TRANSIT", api_key)
            if raw_train:
                res = _parse_google_route_payload(
                    raw_train,
                    "TRANSIT",
                    transport_label,
                    "Rail / Public Transit routing from Google Maps Platform Compute Routes API.",
                    "Google Maps Platform Routes API v2 (Compute Routes - Transit)",
                )
                _ROUTE_CACHE[cache_key] = (now, res)
                return res
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            err_detail = str(exc)
        else:
            err_detail = "Google Transit API returned no direct rail itinerary for this intercity corridor."

        res = {
            "ok": False,
            "error_message": (
                "Direct train schedule routing is currently unavailable via Transit API for this corridor. "
                "Car road directions are intentionally not displayed for Train mode."
            ),
            "reason": err_detail,
            "road_directions_omitted": True,
        }
        return res

    # 3. Road / Bus Modes via Google Maps Compute Routes (when API key is configured)
    mode_note = ""
    if api_key:
        attempts = [primary_mode]
        if transport_label == "Bus" and primary_mode == "TRANSIT":
            attempts.append("DRIVE")
        elif transport_label in ("Bike", "Bike / Two Wheeler", "Two Wheeler") and primary_mode == "TWO_WHEELER":
            attempts.append("DRIVE")

        raw_route = None
        used_mode = primary_mode
        last_error = None

        for idx, candidate_mode in enumerate(attempts):
            try:
                raw_route = _compute_routes_request(origin_coords, destination_coords, candidate_mode, api_key)
                if raw_route:
                    used_mode = candidate_mode
                    if idx > 0 and transport_label == "Bus":
                        mode_note = (
                            "Live bus transit schedule data was unavailable from Google Transit; "
                            "showing highway corridor along bus-accessible roads."
                        )
                    elif idx > 0 and transport_label in ("Bike", "Bike / Two Wheeler", "Two Wheeler"):
                        mode_note = "Two-wheeler routing fell back to standard road routing."
                    elif transport_label == "Cab":
                        mode_note = "Road route calculated for Cab travel; book via Uber or Ola below."
                    break
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                last_error = str(exc)

        if raw_route:
            if transport_label == "Bus" and used_mode == "TRANSIT" and not mode_note:
                mode_note = "Showing public bus transit routing from Google Compute Routes."
            res = _parse_google_route_payload(
                raw_route,
                used_mode,
                transport_label,
                mode_note,
                "Google Maps Platform Routes API v2 (Compute Routes)",
            )
            _ROUTE_CACHE[cache_key] = (now, res)
            return res

        # If Google API key IS configured and fails/returns nothing, report error cleanly (do not fabricate)
        return {
            "ok": False,
            "error_message": "Route information is currently unavailable.",
            "reason": last_error or "No route returned by Google Routes API.",
            "road_directions_omitted": False,
        }

    # 4. When GOOGLE_MAPS_API_KEY is not configured: use real OpenStreetMap OSRM Routing API
    try:
        osrm_route = _compute_osrm_route([origin_coords, destination_coords], overview="full")
        if osrm_route:
            if transport_label == "Bus":
                osrm_note = (
                    "Highway corridor calculated via OpenStreetMap OSRM (no live bus ticket schedule). "
                    "Add GOOGLE_MAPS_API_KEY in .env to query Google Transit bus schedules."
                )
            elif transport_label == "Cab":
                osrm_note = (
                    "Cab road corridor calculated via OpenStreetMap OSRM. "
                    "Use Book a Cab below to continue on Uber or Ola."
                )
            elif transport_label in ("Bike", "Bike / Two Wheeler", "Two Wheeler"):
                osrm_note = (
                    "Two-wheeler road corridor calculated via OpenStreetMap OSRM. "
                    "Add GOOGLE_MAPS_API_KEY in .env for Google Two-Wheeler routing."
                )
            else:
                osrm_note = (
                    "Road route calculated via OpenStreetMap OSRM. "
                    "Add GOOGLE_MAPS_API_KEY in .env to enable Google Maps Compute Routes."
                )
            res = _parse_osrm_route_payload(osrm_route, primary_mode, transport_label, osrm_note)
            _ROUTE_CACHE[cache_key] = (now, res)
            return res
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        return {
            "ok": False,
            "error_message": "Route information is currently unavailable.",
            "reason": str(exc),
            "road_directions_omitted": False,
        }

    return {
        "ok": False,
        "error_message": "Route information is currently unavailable.",
        "reason": "Routing service did not return a route.",
        "road_directions_omitted": False,
    }


def _build_flight_arc(origin_coords, destination_coords, num_points=24):
    """Build a smooth geodesic-like curved arc list of (lat, lon) pairs for Flight maps."""
    lat1, lon1 = float(origin_coords["lat"]), float(origin_coords["lon"])
    lat2, lon2 = float(destination_coords["lat"]), float(destination_coords["lon"])
    straight_km = haversine_km(lat1, lon1, lat2, lon2)
    arch_deg = min(3.5, max(0.2, straight_km * 0.0012))
    pts = []
    for i in range(num_points + 1):
        t = i / float(num_points)
        lat = lat1 + t * (lat2 - lat1) + math.sin(math.pi * t) * arch_deg
        lon = lon1 + t * (lon2 - lon1)
        pts.append((lat, lon))
    return pts


def _sample_route_points(decoded_points, origin_coords, destination_coords, max_samples=40):
    """Build evenly sampled corridor (lat, lon) points for stop detection and SVG plotting."""
    use_decoded = bool(decoded_points and len(decoded_points) >= 2)
    if use_decoded and origin_coords and destination_coords:
        start_gap = haversine_km(
            decoded_points[0][0], decoded_points[0][1],
            origin_coords["lat"], origin_coords["lon"],
        )
        end_gap = haversine_km(
            decoded_points[-1][0], decoded_points[-1][1],
            destination_coords["lat"], destination_coords["lon"],
        )
        if start_gap > 150 or end_gap > 150:
            use_decoded = False

    if use_decoded:
        if len(decoded_points) < 15:
            densified = []
            steps_per_seg = max(2, max_samples // max(1, len(decoded_points) - 1))
            for idx in range(len(decoded_points) - 1):
                a_lat, a_lon = decoded_points[idx]
                b_lat, b_lon = decoded_points[idx + 1]
                for s in range(steps_per_seg):
                    t = s / float(steps_per_seg)
                    densified.append((a_lat + t * (b_lat - a_lat), a_lon + t * (b_lon - a_lon)))
            densified.append(decoded_points[-1])
            return densified
        if len(decoded_points) <= max_samples:
            return decoded_points
        step = (len(decoded_points) - 1) / float(max_samples - 1)
        return [decoded_points[int(round(i * step))] for i in range(max_samples)]

    if origin_coords and destination_coords:
        pts = []
        for i in range(11):
            t = i / 10.0
            lat = origin_coords["lat"] + t * (destination_coords["lat"] - origin_coords["lat"])
            lon = origin_coords["lon"] + t * (destination_coords["lon"] - origin_coords["lon"])
            pts.append((lat, lon))
        return pts
    return []


def find_suggested_intermediate_stops(origin_coords, destination_coords, route_points=None, distance_km=None, max_stops=3):
    """
    Identify meaningful intermediate places from data/india_places.csv near the corridor.

    Clearly labelled 'Suggested stop' (never official Google waypoints).
    Triggered for long-distance corridors (>= 300 km).
    """
    if not origin_coords or not destination_coords:
        return []

    total_straight = haversine_km(
        origin_coords["lat"],
        origin_coords["lon"],
        destination_coords["lat"],
        destination_coords["lon"],
    )
    effective_dist = distance_km if distance_km is not None else total_straight
    if effective_dist < 300 or total_straight < 200:
        return []

    corridor_pts = _sample_route_points(route_points or [], origin_coords, destination_coords, max_samples=50)
    if len(corridor_pts) < 2:
        return []

    origin_name = (origin_coords.get("name") or "").lower()
    dest_name = (destination_coords.get("name") or "").lower()
    max_detour_km = min(130.0, max(90.0, effective_dist * 0.16))

    candidates = []
    for place in load_india_places():
        plat = place.get("latitude")
        plon = place.get("longitude")
        if plat is None or plon is None:
            continue

        pname_low = place["place_name"].lower()
        if pname_low in (origin_name, dest_name):
            continue

        d_orig = haversine_km(origin_coords["lat"], origin_coords["lon"], plat, plon)
        d_dest = haversine_km(destination_coords["lat"], destination_coords["lon"], plat, plon)
        if d_orig < 85 or d_dest < 85:
            continue

        best_corridor_dist = min(haversine_km(lat, lon, plat, plon) for lat, lon in corridor_pts)
        if best_corridor_dist > max_detour_km:
            continue

        nearest_idx = min(
            range(len(corridor_pts)),
            key=lambda idx: haversine_km(corridor_pts[idx][0], corridor_pts[idx][1], plat, plon),
        )
        progress = nearest_idx / float(max(1, len(corridor_pts) - 1))
        if not (0.14 <= progress <= 0.86):
            continue

        type_bonus = 0.0
        ptype = (place.get("place_type") or "").lower()
        if any(tag in ptype for tag in ("capital", "major", "metro", "heritage", "coastal")):
            type_bonus = -12.0

        candidates.append({
            "place_id": place.get("place_id", ""),
            "place_name": place["place_name"],
            "display_name": place["display_name"],
            "state": place.get("state", ""),
            "district": place.get("district", ""),
            "latitude": plat,
            "longitude": plon,
            "progress": progress,
            "corridor_offset_km": best_corridor_dist,
            "approx_distance_from_origin_km": round(d_orig, 1),
            "stop_type": "Suggested stop",
            "is_official_waypoint": False,
            "score": best_corridor_dist + type_bonus,
        })

    if not candidates:
        return []

    target_bands = [(0.15, 0.40), (0.40, 0.65), (0.65, 0.86)]
    selected = []
    used_names = set()

    for low, high in target_bands:
        band_cands = [
            c for c in candidates
            if low <= c["progress"] < high and c["place_name"] not in used_names
        ]
        if band_cands:
            best = min(band_cands, key=lambda c: c["score"])
            selected.append(best)
            used_names.add(best["place_name"])
        if len(selected) >= max_stops:
            break

    if not selected:
        candidates.sort(key=lambda c: c["score"])
        for c in candidates[:max_stops]:
            if all(haversine_km(c["latitude"], c["longitude"], s["latitude"], s["longitude"]) >= 120 for s in selected):
                selected.append(c)

    selected.sort(key=lambda c: c["progress"])
    return selected


def _build_svg_route_geometry(polyline_points, markers):
    """Project polyline points and stop markers into a 680x300 SVG viewport cleanly."""
    all_coords = list(polyline_points) + [(m["lat"], m["lon"]) for m in markers if m.get("lat") is not None]
    if not all_coords:
        return "", []

    lats = [pt[0] for pt in all_coords]
    lons = [pt[1] for pt in all_coords]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)

    lat_span = max(max_lat - min_lat, 0.05)
    lon_span = max(max_lon - min_lon, 0.05)

    width = 680.0
    height = 300.0
    pad_x = 58.0
    pad_y = 44.0
    usable_w = width - 2 * pad_x
    usable_h = height - 2 * pad_y

    def project(lat, lon):
        x = pad_x + ((lon - min_lon) / lon_span) * usable_w
        y = pad_y + ((max_lat - lat) / lat_span) * usable_h
        return round(x, 1), round(y, 1)

    projected_line = [project(lat, lon) for lat, lon in polyline_points]
    svg_polyline = " ".join(f"{x},{y}" for x, y in projected_line)

    svg_markers = []
    for idx, marker in enumerate(markers):
        if marker.get("lat") is None or marker.get("lon") is None:
            continue
        x, y = project(marker["lat"], marker["lon"])
        svg_markers.append({
            "step": idx + 1,
            "name": marker["name"],
            "role": marker.get("role", "stop"),
            "label": marker.get("label", marker["name"]),
            "x": x,
            "y": y,
        })

    return svg_polyline, svg_markers


def _build_svg_points(stops):
    """Backward-compatible SVG point builder for attraction stop lists."""
    markers = [
        {"name": s.get("name", f"Stop {i}"), "lat": s.get("lat"), "lon": s.get("lon"), "role": "attraction"}
        for i, s in enumerate(stops, 1)
        if s.get("lat") is not None and s.get("lon") is not None
    ]
    _, pts = _build_svg_route_geometry([(m["lat"], m["lon"]) for m in markers], markers)
    return pts


def _build_google_maps_link(origin_name, destination_name, transport_preference="Car", waypoints=None):
    """Create a standard Google Maps Directions web URL (no API key included)."""
    gmode = GOOGLE_URL_MODE_MAP.get(map_transport_to_google_mode(transport_preference), "driving")
    params = {
        "api": "1",
        "origin": origin_name,
        "destination": destination_name,
        "travelmode": gmode,
    }
    if waypoints:
        params["waypoints"] = "|".join(waypoints[:3])
    return f"https://www.google.com/maps/dir/?{urlencode(params)}"


def _attach_weather_suitability(place_name, weather_result):
    """Tag an attraction stop with weather guidance from weather_result when present."""
    if not weather_result or not weather_result.get("weather_available"):
        return "Standard Visit"
    cat = (weather_result.get("weather_category") or "").lower()
    if cat in ("rainy", "stormy"):
        return "Check Rain Cover"
    if cat == "cold":
        return "Pack Warm Layers"
    if cat == "hot":
        return "Prefer Morning/Evening"
    return "Suitable Weather"


def order_route_nearest_neighbor(recommendations, origin_coords=None):
    """Order local attractions at the destination by nearest-neighbor coordinates."""
    with_coords = [
        dict(r) for r in (recommendations or [])
        if r.get("lat") is not None and r.get("lon") is not None
    ]
    if len(with_coords) <= 1:
        return with_coords

    ordered = []
    remaining = list(with_coords)
    if origin_coords and origin_coords.get("lat") is not None:
        current_lat, current_lon = origin_coords["lat"], origin_coords["lon"]
    else:
        first = remaining.pop(0)
        ordered.append(first)
        current_lat, current_lon = first["lat"], first["lon"]

    while remaining:
        nxt_idx = min(
            range(len(remaining)),
            key=lambda idx: haversine_km(current_lat, current_lon, remaining[idx]["lat"], remaining[idx]["lon"]),
        )
        nxt = remaining.pop(nxt_idx)
        ordered.append(nxt)
        current_lat, current_lon = nxt["lat"], nxt["lon"]

    return ordered


def compute_consecutive_attraction_legs(dest_coords, ordered_attractions, transport_preference="Car"):
    """
    Calculate real routes between consecutive itinerary locations:
    e.g. Manali -> Solang Valley, Solang Valley -> Hadimba Temple, etc.

    Batches all consecutive stops into a single API request (Google Compute Routes
    intermediates or OSRM multi-point route) so distances, times, geometry, and
    turn-by-turn steps are real without inventing distances.
    """
    if not dest_coords or not ordered_attractions:
        return []

    local_mode = (
        transport_preference
        if transport_preference in ("Car", "Bike", "Bike / Two Wheeler", "Cab", "Bus", "Walking")
        else "Cab"
    )
    google_mode = "WALK" if local_mode == "Walking" else ("TWO_WHEELER" if local_mode in ("Bike", "Bike / Two Wheeler") else "DRIVE")

    nodes = [{
        "name": dest_coords["name"],
        "display_name": dest_coords.get("display_name") or dest_coords["name"],
        "category": "Destination Hub",
        "lat": float(dest_coords["lat"]),
        "lon": float(dest_coords["lon"]),
    }]
    for attr in ordered_attractions:
        if attr.get("lat") is not None and attr.get("lon") is not None:
            nodes.append({
                "name": attr.get("name", "Attraction"),
                "display_name": f"{attr.get('name', 'Attraction')}, {dest_coords.get('name', '')}".strip(", "),
                "category": attr.get("category", "Sightseeing"),
                "lat": float(attr["lat"]),
                "lon": float(attr["lon"]),
            })

    if len(nodes) < 2:
        return []

    cache_key = ("legs", tuple((round(n["lat"], 4), round(n["lon"], 4)) for n in nodes), google_mode, bool(_get_maps_api_key()))
    now = time.time()
    cached = _ROUTE_CACHE.get(cache_key)
    if cached and (now - cached[0]) < ROUTE_CACHE_TTL_SECONDS:
        return cached[1]

    api_key = _get_maps_api_key()
    raw_legs = []
    full_poly_coords = []

    if api_key:
        try:
            raw_route = _compute_routes_request(
                nodes[0],
                nodes[-1],
                google_mode,
                api_key,
                intermediates=nodes[1:-1],
            )
            if raw_route:
                for leg in (raw_route.get("legs") or []):
                    l_dist_m = leg.get("distanceMeters")
                    l_dur_s = _parse_google_duration_seconds(leg.get("duration"))
                    l_mins = max(1, int(round(l_dur_s / 60.0))) if l_dur_s is not None else None
                    raw_legs.append({
                        "available": True,
                        "distance_km": round(float(l_dist_m) / 1000.0, 1) if l_dist_m is not None else None,
                        "duration_minutes": l_mins,
                        "duration": format_duration_minutes(l_mins),
                        "steps": _extract_google_steps(leg),
                    })
                decoded = decode_polyline((raw_route.get("polyline") or {}).get("encodedPolyline") or "")
                full_poly_coords = [[round(lat, 5), round(lon, 5)] for lat, lon in decoded]
        except (requests.RequestException, ValueError, KeyError, TypeError):
            raw_legs = []
    else:
        try:
            osrm_route = _compute_osrm_route(nodes, overview="full")
            if osrm_route:
                for leg in (osrm_route.get("legs") or []):
                    l_dist_m = leg.get("distance")
                    l_dur_s = leg.get("duration")
                    l_mins = max(1, int(round(float(l_dur_s) / 60.0))) if l_dur_s is not None else None
                    raw_legs.append({
                        "available": True,
                        "distance_km": round(float(l_dist_m) / 1000.0, 1) if l_dist_m is not None else None,
                        "duration_minutes": l_mins,
                        "duration": format_duration_minutes(l_mins),
                        "steps": _extract_osrm_steps(leg),
                    })
                decoded = decode_polyline(osrm_route.get("geometry") or "")
                full_poly_coords = [[round(lat, 5), round(lon, 5)] for lat, lon in decoded]
        except (requests.RequestException, ValueError, KeyError, TypeError):
            raw_legs = []

    attraction_legs = []
    for idx in range(len(nodes) - 1):
        prev_node = nodes[idx]
        cur_node = nodes[idx + 1]
        leg_data = raw_legs[idx] if idx < len(raw_legs) else {"available": False, "distance_km": None, "duration_minutes": None, "duration": None, "steps": []}

        # Approximate slice or direct endpoints for highlighting individual leg on Leaflet map
        leg_line = [
            [round(prev_node["lat"], 5), round(prev_node["lon"], 5)],
            [round(cur_node["lat"], 5), round(cur_node["lon"], 5)],
        ]
        if full_poly_coords:
            p_idx = min(
                range(len(full_poly_coords)),
                key=lambda k: (full_poly_coords[k][0] - prev_node["lat"]) ** 2 + (full_poly_coords[k][1] - prev_node["lon"]) ** 2,
            )
            c_idx = min(
                range(len(full_poly_coords)),
                key=lambda k: (full_poly_coords[k][0] - cur_node["lat"]) ** 2 + (full_poly_coords[k][1] - cur_node["lon"]) ** 2,
            )
            lo, hi = min(p_idx, c_idx), max(p_idx, c_idx)
            if hi > lo:
                leg_line = full_poly_coords[lo : hi + 1]

        gmap_leg_url = (
            "https://www.google.com/maps/dir/?"
            + urlencode({
                "api": "1",
                "origin": f"{prev_node['lat']},{prev_node['lon']}",
                "destination": f"{cur_node['lat']},{cur_node['lon']}",
                "travelmode": "walking" if local_mode == "Walking" else "driving",
            })
        )
        cab_links = build_cab_booking_links(
            prev_node["name"],
            cur_node["name"],
            pickup_coords=prev_node,
            dropoff_coords=cur_node,
        )

        attraction_legs.append({
            "leg_number": idx + 1,
            "from_name": prev_node["name"],
            "to_name": cur_node["name"],
            "to_category": cur_node["category"],
            "from_coords": {"lat": prev_node["lat"], "lon": prev_node["lon"]},
            "to_coords": {"lat": cur_node["lat"], "lon": cur_node["lon"]},
            "transport_mode": local_mode,
            "available": leg_data["available"],
            "distance_km": leg_data["distance_km"],
            "duration": leg_data["duration"],
            "duration_minutes": leg_data["duration_minutes"],
            "steps": leg_data["steps"][:20],
            "polyline_coords": leg_line,
            "google_maps_url": gmap_leg_url,
            "cab_links": cab_links,
            "error_message": None if leg_data["available"] else "Route directions unavailable (routing API unreachable).",
        })

    _ROUTE_CACHE[cache_key] = (now, attraction_legs)
    return attraction_legs


def build_attraction_stops(dest_coords, recommendations, weather_result=None, transport_preference="Car"):
    """Order local attractions and attach consecutive real leg directions when coordinates exist."""
    recommendations = recommendations or []
    caution_places = []
    fallback_places = []
    for rec in recommendations:
        suit = rec.get("weather_suitability") or _attach_weather_suitability(rec.get("name"), weather_result)
        if suit in ("Indoor Suggested", "Avoid in Heavy Rain", "Check Rain Cover", "Hot Afternoon Caution"):
            caution_places.append(rec.get("name", ""))
        if rec.get("category") in ("Museum", "Heritage", "Shopping", "Culture", "Religious", "Food"):
            fallback_places.append(rec.get("name", ""))

    ordered_attractions = order_route_nearest_neighbor(recommendations, dest_coords)
    attraction_legs = compute_consecutive_attraction_legs(
        dest_coords,
        ordered_attractions,
        transport_preference=transport_preference,
    )
    leg_by_dest = {leg["to_name"].lower(): leg for leg in attraction_legs}

    attraction_stops = []
    for idx, attr in enumerate(ordered_attractions, 1):
        name = attr.get("name", f"Attraction {idx}")
        leg = leg_by_dest.get(name.lower())
        attraction_stops.append({
            "order": idx,
            "name": name,
            "category": attr.get("category", "Sightseeing"),
            "location": attr.get("location", ""),
            "description": attr.get("description", ""),
            "lat": attr.get("lat"),
            "lon": attr.get("lon"),
            "approximate_cost": attr.get("approximate_cost", attr.get("estimated_cost", 0)),
            "estimated_cost": attr.get("estimated_cost", attr.get("approximate_cost", 0)),
            "leg_distance_km": leg["distance_km"] if leg else None,
            "distance_from_prev": leg["distance_km"] if leg else None,
            "travel_time_from_prev": leg["duration_minutes"] if leg else None,
            "duration_from_prev_text": leg["duration"] if leg else None,
            "from_name": leg["from_name"] if leg else None,
            "leg_available": leg["available"] if leg else False,
            "google_maps_url": leg["google_maps_url"] if leg else None,
            "cab_links": leg["cab_links"] if leg else None,
            "weather_suitability": _attach_weather_suitability(name, weather_result),
        })

    return attraction_stops, attraction_legs, [p for p in caution_places if p], [p for p in fallback_places if p]


def attach_attractions_to_route(route_result, recommendations=None, weather_result=None):
    """Attach ordered local attraction stops and consecutive legs onto an existing route_result."""
    if not route_result:
        return route_result
    updated = dict(route_result)
    attraction_stops, attraction_legs, caution_places, fallback_places = build_attraction_stops(
        updated.get("destination_coords"),
        recommendations,
        weather_result=weather_result,
        transport_preference=updated.get("transport_label", "Car"),
    )
    updated["stops"] = attraction_stops
    updated["attraction_stops"] = attraction_stops
    updated["attraction_legs"] = attraction_legs
    updated["caution_places"] = caution_places
    updated["fallback_places"] = fallback_places
    return updated


def build_travel_route(
    destination,
    recommendations=None,
    transport_preference="Car",
    weather_result=None,
    origin=None,
):
    """
    Build the full dynamic FROM -> TO route summary, steps, interactive map coordinates,
    consecutive tourist attraction directions, and external cab booking deep links.
    """
    recommendations = recommendations or []
    dest_name = " ".join(str(destination or "").split()).strip()
    orig_name = " ".join(str(origin or "").split()).strip()

    origin_coords = geocode_place(orig_name) if orig_name else None
    dest_coords = geocode_place(dest_name) if dest_name else None

    display_origin = origin_coords["display_name"] if origin_coords else (orig_name or "Not specified")
    display_dest = dest_coords["display_name"] if dest_coords else (dest_name or "Not specified")

    attraction_stops, attraction_legs, caution_places, fallback_places = build_attraction_stops(
        dest_coords,
        recommendations,
        weather_result=weather_result,
        transport_preference=transport_preference,
    )

    cab_booking = build_cab_booking_links(
        display_origin,
        display_dest,
        pickup_coords=origin_coords,
        dropoff_coords=dest_coords,
    )

    if not orig_name or not dest_name:
        route_resp = {
            "ok": False,
            "error_message": "Route information is currently unavailable.",
            "reason": "Both origin and destination are required to compute a route.",
            "road_directions_omitted": False,
        }
    else:
        route_resp = compute_google_route(origin_coords, dest_coords, transport_preference=transport_preference)

    if route_resp.get("ok"):
        route_coords = route_resp.get("route_coordinates") or []
        decoded_pts = [(pt[0], pt[1]) for pt in route_coords] if route_coords else decode_polyline(route_resp.get("encoded_polyline", ""))
        if not route_coords and decoded_pts:
            route_coords = [[round(lat, 5), round(lon, 5)] for lat, lon in decoded_pts]
        sampled_pts = _sample_route_points(decoded_pts, origin_coords, dest_coords, max_samples=55)

        suggested_stops = []
        if not route_resp.get("road_directions_omitted") and transport_preference != "Flight":
            suggested_stops = find_suggested_intermediate_stops(
                origin_coords,
                dest_coords,
                route_points=decoded_pts,
                distance_km=route_resp.get("distance_km"),
            )

        markers = []
        if origin_coords:
            markers.append({
                "name": origin_coords["name"],
                "label": f"Origin: {origin_coords['name']}",
                "lat": origin_coords["lat"],
                "lon": origin_coords["lon"],
                "role": "origin",
            })
        for stop in suggested_stops:
            markers.append({
                "name": stop["place_name"],
                "label": f"Suggested stop: {stop['place_name']}",
                "lat": stop["latitude"],
                "lon": stop["longitude"],
                "role": "suggested_stop",
            })
        if dest_coords:
            markers.append({
                "name": dest_coords["name"],
                "label": f"Destination: {dest_coords['name']}",
                "lat": dest_coords["lat"],
                "lon": dest_coords["lon"],
                "role": "destination",
            })

        svg_polyline, svg_points = _build_svg_route_geometry(sampled_pts, markers)
        stop_names = [s["display_name"] for s in suggested_stops]
        external_url = _build_google_maps_link(display_origin, display_dest, transport_preference, stop_names)

        return {
            "route_available": True,
            "error_message": "",
            "origin": display_origin,
            "origin_name": origin_coords["name"] if origin_coords else orig_name,
            "destination": display_dest,
            "destination_name": dest_coords["name"] if dest_coords else dest_name,
            "origin_coords": origin_coords,
            "destination_coords": dest_coords,
            "distance_km": route_resp["distance_km"],
            "total_distance_km": route_resp["distance_km"],
            "duration": route_resp["duration"],
            "total_duration": route_resp["duration"],
            "duration_minutes": route_resp["duration_minutes"],
            "total_travel_minutes": route_resp["duration_minutes"],
            "travel_mode": route_resp["travel_mode"],
            "transport_mode": route_resp["travel_mode"],
            "transport_label": transport_preference,
            "mode_note": route_resp.get("mode_note", ""),
            "route_summary": route_resp["route_summary"],
            "legs": route_resp["legs"],
            "steps": route_resp.get("steps") or [],
            "waypoints": route_resp["waypoints"],
            "suggested_stops": suggested_stops,
            "encoded_polyline": route_resp.get("encoded_polyline", ""),
            "route_coordinates": route_coords,
            "svg_polyline": svg_polyline,
            "svg_points": svg_points,
            "external_map_url": external_url,
            "cab_booking": cab_booking,
            "road_directions_omitted": route_resp.get("road_directions_omitted", False),
            "stops": attraction_stops,
            "attraction_stops": attraction_stops,
            "attraction_legs": attraction_legs,
            "caution_places": [p for p in caution_places if p],
            "fallback_places": [p for p in fallback_places if p],
            "map_provider": route_resp.get("route_provider", "Google Maps Platform Routes API v2"),
        }

    # Route unavailable cleanly (no fabricated distance or duration)
    svg_polyline = ""
    svg_points = []
    if origin_coords and dest_coords:
        straight_pts = _sample_route_points([], origin_coords, dest_coords, max_samples=12)
        markers = [
            {
                "name": origin_coords["name"],
                "label": f"Origin: {origin_coords['name']}",
                "lat": origin_coords["lat"],
                "lon": origin_coords["lon"],
                "role": "origin",
            },
            {
                "name": dest_coords["name"],
                "label": f"Destination: {dest_coords['name']}",
                "lat": dest_coords["lat"],
                "lon": dest_coords["lon"],
                "role": "destination",
            },
        ]
        svg_polyline, svg_points = _build_svg_route_geometry(straight_pts, markers)

    return {
        "route_available": False,
        "error_message": route_resp.get("error_message", "Route information is currently unavailable."),
        "unavailable_reason": route_resp.get("reason", ""),
        "origin": display_origin,
        "origin_name": origin_coords["name"] if origin_coords else orig_name,
        "destination": display_dest,
        "destination_name": dest_coords["name"] if dest_coords else dest_name,
        "origin_coords": origin_coords,
        "destination_coords": dest_coords,
        "distance_km": None,
        "total_distance_km": None,
        "duration": None,
        "total_duration": None,
        "duration_minutes": None,
        "total_travel_minutes": None,
        "travel_mode": map_transport_to_google_mode(transport_preference),
        "transport_mode": map_transport_to_google_mode(transport_preference),
        "transport_label": transport_preference,
        "mode_note": "",
        "route_summary": "",
        "legs": [],
        "steps": [],
        "waypoints": [],
        "suggested_stops": [],
        "encoded_polyline": "",
        "route_coordinates": [],
        "svg_polyline": svg_polyline,
        "svg_points": svg_points,
        "external_map_url": _build_google_maps_link(display_origin, display_dest, transport_preference) if (orig_name and dest_name) else "",
        "cab_booking": cab_booking,
        "road_directions_omitted": route_resp.get("road_directions_omitted", False),
        "stops": attraction_stops,
        "attraction_stops": attraction_stops,
        "attraction_legs": attraction_legs,
        "caution_places": [p for p in caution_places if p],
        "fallback_places": [p for p in fallback_places if p],
        "map_provider": "Google Maps Platform Routes API v2 / OSRM",
    }
