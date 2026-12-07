"""
India-Wide Place Lookup & Open-Meteo Weather Service.

Flow:
  Place name -> find_indian_place() -> data/india_places.csv (lat/lon)
             -> get_weather_by_coordinates() -> Open-Meteo API (no API key)
             -> Clean weather object + travel suitability & activity suggestions.

Never fabricates geographic coordinates or live/forecast weather values.
"""

import csv
import os
import time
from datetime import datetime, timedelta
import requests

from services.recommendation import DEMO_ATTRACTIONS, find_attraction_by_name

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDIA_PLACES_CSV = os.path.join(PROJECT_ROOT, "data", "india_places.csv")

OPEN_METEO_API_URL = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT_SECONDS = 6
WEATHER_CACHE_TTL_SECONDS = 900  # 15 minutes

OUTDOOR_CATEGORIES = {"beaches", "adventure", "nature"}
INDOOR_CATEGORIES = {"history", "culture", "food", "shopping", "nightlife"}

GENERAL_INDOOR_ALTERNATIVES = [
    "Visit a museum",
    "Explore an indoor cultural attraction",
    "Try a local food experience",
    "Visit a shopping area",
]

# In-memory caches (never fetches weather for all Indian places on startup)
_PLACES_CACHE = None
_WEATHER_CACHE = {}

# WMO weather interpretation codes used by Open-Meteo
WMO_CODE_MAP = {
    0: ("Clear", "Clear Sky"),
    1: ("Clear", "Mainly Clear"),
    2: ("Cloudy", "Partly Cloudy"),
    3: ("Cloudy", "Overcast"),
    45: ("Cloudy", "Foggy"),
    48: ("Cloudy", "Rime Fog"),
    51: ("Rain", "Light Drizzle"),
    53: ("Rain", "Moderate Drizzle"),
    55: ("Rain", "Dense Drizzle"),
    56: ("Rain", "Freezing Drizzle"),
    57: ("Rain", "Heavy Freezing Drizzle"),
    61: ("Rain", "Light Rain"),
    63: ("Rain", "Moderate Rain"),
    65: ("Rain", "Heavy Rain"),
    66: ("Rain", "Freezing Rain"),
    67: ("Rain", "Heavy Freezing Rain"),
    71: ("Snow", "Light Snow"),
    73: ("Snow", "Moderate Snow"),
    75: ("Snow", "Heavy Snow"),
    77: ("Snow", "Snow Grains"),
    80: ("Rain", "Light Rain Showers"),
    81: ("Rain", "Moderate Rain Showers"),
    82: ("Rain", "Heavy Rain Showers"),
    85: ("Snow", "Light Snow Showers"),
    86: ("Snow", "Heavy Snow Showers"),
    95: ("Thunderstorm", "Thunderstorm"),
    96: ("Thunderstorm", "Thunderstorm with Hail"),
    99: ("Thunderstorm", "Severe Thunderstorm with Hail"),
}


def clear_weather_caches():
    """Clear cached places and weather API responses (helpful for testing)."""
    global _PLACES_CACHE
    _PLACES_CACHE = None
    _WEATHER_CACHE.clear()


def _format_display_name(place_name, district, state):
    """Format a place nicely as 'Place, District, State' (or 'Place, State' when identical)."""
    p = place_name.strip()
    d = district.strip()
    s = state.strip()
    if p.lower() == s.lower():
        return f"{p}, {d}" if d and d.lower() != p.lower() else p
    if not d or p.lower() == d.lower() or d.lower() == f"{p.lower()} district":
        return f"{p}, {s}"
    return f"{p}, {d}, {s}"


def load_india_places():
    """Load the local India-wide places CSV dataset into memory once."""
    global _PLACES_CACHE
    if _PLACES_CACHE is not None:
        return _PLACES_CACHE

    places = []
    if not os.path.exists(INDIA_PLACES_CSV):
        _PLACES_CACHE = places
        return _PLACES_CACHE

    with open(INDIA_PLACES_CSV, newline="", encoding="utf-8") as csvfile:
        reader = csv.DictReader(csvfile)
        for idx, row in enumerate(reader, 1):
            place_name = (row.get("place_name") or "").strip()
            state = (row.get("state") or "").strip()
            district = (row.get("district") or "").strip()
            if not place_name:
                continue

            place_id = (row.get("place_id") or f"IN-{idx:03d}").strip()

            try:
                lat = float(row.get("latitude", ""))
                lon = float(row.get("longitude", ""))
            except (TypeError, ValueError):
                lat = None
                lon = None

            aliases_raw = (row.get("aliases") or "").strip()
            aliases = [a.strip() for a in aliases_raw.split(";") if a.strip()]

            places.append({
                "place_id": place_id,
                "place_name": place_name,
                "district": district,
                "state": state,
                "latitude": lat,
                "longitude": lon,
                "place_type": (row.get("place_type") or "").strip(),
                "tourism_category": (row.get("tourism_category") or "").strip(),
                "aliases": aliases,
                "display_name": _format_display_name(place_name, district, state),
            })

    _PLACES_CACHE = places
    return _PLACES_CACHE


def get_india_dataset_stats():
    """Return count of places and states/UTs covered in data/india_places.csv."""
    places = load_india_places()
    return {
        "total_places": len(places),
        "states_count": len({p["state"] for p in places if p.get("state")}),
    }


def search_india_places(query, limit=12):
    """
    Search Indian places by place_name, aliases, district, or state.

    Returns up to `limit` matching place dicts ordered by relevance.
    """
    places = load_india_places()
    cleaned = " ".join(str(query or "").split()).lower()
    if not cleaned:
        return places[:limit]

    # Also support searching before comma if user pasted 'Place, District, State'
    head = cleaned.split(",")[0].strip()

    scored = []
    for place in places:
        pname = place["place_name"].lower()
        dist = place["district"].lower()
        state = place["state"].lower()
        aliases_lower = [a.lower() for a in place["aliases"]]
        disp = place["display_name"].lower()

        rank = None
        if pname == head or head in aliases_lower:
            rank = 0
        elif pname.startswith(head) or any(a.startswith(head) for a in aliases_lower):
            rank = 1
        elif head in pname or any(head in a for a in aliases_lower):
            rank = 2
        elif head in dist or head in state or cleaned in disp:
            rank = 3

        if rank is not None:
            scored.append((rank, place["place_name"], place))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored[:limit]]


def find_indian_place(place_query):
    """
    Find a single Indian place in data/india_places.csv by name, alias, or
    formatted 'Place, District, State' string.
    """
    cleaned = " ".join(str(place_query or "").split())
    if not cleaned:
        return None

    places = load_india_places()
    lower_full = cleaned.lower()
    parts = [p.strip().lower() for p in cleaned.split(",") if p.strip()]
    head = parts[0] if parts else lower_full

    # 1. Exact display_name match
    for place in places:
        if place["display_name"].lower() == lower_full:
            return place

    # 2. Exact place_name or alias match (disambiguate by state/district if provided)
    exact_matches = []
    for place in places:
        aliases_lower = [a.lower() for a in place["aliases"]]
        if place["place_name"].lower() == head or head in aliases_lower:
            exact_matches.append(place)

    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1 and len(parts) > 1:
        rest = " ".join(parts[1:])
        for m in exact_matches:
            if m["state"].lower() in rest or m["district"].lower() in rest:
                return m
        return exact_matches[0]
    if exact_matches:
        return exact_matches[0]

    # 3. Prefix / partial match on place_name or alias
    for place in places:
        if place["place_name"].lower().startswith(head):
            return place

    for place in places:
        if head in place["place_name"].lower() or any(head in a.lower() for a in place["aliases"]):
            return place

    return None


def interpret_weather_code(code):
    """Convert an Open-Meteo WMO weather code into (condition, description)."""
    try:
        int_code = int(code)
    except (TypeError, ValueError):
        return ("Unknown", "Weather Conditions")
    return WMO_CODE_MAP.get(int_code, ("Cloudy", "Variable Conditions"))


def _clean_num(value):
    """Format numeric value cleanly as int if whole, else rounded to 1 decimal."""
    if value is None:
        return None
    rounded = round(float(value), 1)
    return int(rounded) if rounded.is_integer() else rounded


def _fetch_open_meteo_raw(latitude, longitude):
    """Query Open-Meteo forecast API with simple TTL caching (no API key needed)."""
    cache_key = (round(float(latitude), 3), round(float(longitude), 3))
    now = time.time()

    cached = _WEATHER_CACHE.get(cache_key)
    if cached and (now - cached[0]) < WEATHER_CACHE_TTL_SECONDS:
        return cached[1], None

    try:
        response = requests.get(
            OPEN_METEO_API_URL,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "current": (
                    "temperature_2m,relative_humidity_2m,apparent_temperature,"
                    "precipitation,weather_code,wind_speed_10m"
                ),
                "daily": (
                    "weather_code,temperature_2m_max,temperature_2m_min,"
                    "apparent_temperature_max,apparent_temperature_min,precipitation_sum,"
                    "precipitation_probability_max,wind_speed_10m_max,"
                    "sunrise,sunset"
                ),
                "timezone": "Asia/Kolkata",
                "forecast_days": 16,
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        return None, "Live weather information is currently unavailable."

    if response.status_code != 200:
        return None, "Live weather information is currently unavailable."

    try:
        payload = response.json()
        if "current" not in payload or "daily" not in payload:
            return None, "Live weather information is currently unavailable."
    except ValueError:
        return None, "Live weather information is currently unavailable."

    _WEATHER_CACHE[cache_key] = (now, payload)
    return payload, None


def get_weather_by_coordinates(latitude, longitude, target_date=None):
    """
    Fetch current and forecast weather from Open-Meteo for the given coordinates.

    Handles future dates outside Open-Meteo's forecast range safely without
    fabricating future forecasts.
    """
    if latitude is None or longitude is None:
        return {
            "available": False,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": "Weather information is unavailable because coordinates are missing for this location.",
        }

    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return {
            "available": False,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": "Weather information is unavailable because coordinates are invalid.",
        }

    payload, err_msg = _fetch_open_meteo_raw(lat, lon)
    if err_msg or not payload:
        return {
            "available": False,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": err_msg or "Live weather information is currently unavailable.",
        }

    try:
        current = payload["current"]
        daily = payload["daily"]
        daily_times = daily.get("time") or []

        curr_cond, curr_desc = interpret_weather_code(current.get("weather_code"))
        curr_temp = _clean_num(current.get("temperature_2m"))
        curr_feels = _clean_num(current.get("apparent_temperature"))
        curr_humidity = int(round(float(current.get("relative_humidity_2m", 0))))
        curr_wind = _clean_num(current.get("wind_speed_10m"))
        curr_precip = _clean_num(current.get("precipitation", 0))
        curr_time = str(current.get("time") or "")
        today_str = curr_time[:10] if len(curr_time) >= 10 else (daily_times[0] if daily_times else "")

        # Today's rain probability from day 0 in daily forecast when available
        today_rain_prob = None
        if daily_times and daily.get("precipitation_probability_max"):
            prob_val = daily["precipitation_probability_max"][0]
            today_rain_prob = int(round(float(prob_val))) if prob_val is not None else None

        current_snapshot = {
            "temperature": curr_temp,
            "feels_like": curr_feels,
            "condition": curr_cond,
            "description": curr_desc,
            "humidity": curr_humidity,
            "wind_speed": curr_wind,
            "precipitation": curr_precip,
            "rain_probability": today_rain_prob,
            "observed_at": curr_time,
        }

        cleaned_date = str(target_date or "").strip()
        if cleaned_date and cleaned_date != today_str:
            if cleaned_date in daily_times:
                idx = daily_times.index(cleaned_date)
                d_code = (daily.get("weather_code") or [None])[idx]
                d_cond, d_desc = interpret_weather_code(d_code)
                d_temp_max = _clean_num((daily.get("temperature_2m_max") or [None])[idx])
                d_temp_min = _clean_num((daily.get("temperature_2m_min") or [None])[idx])
                d_feels = _clean_num((daily.get("apparent_temperature_max") or [None])[idx])
                d_precip = _clean_num((daily.get("precipitation_sum") or [0])[idx])
                d_prob_raw = (daily.get("precipitation_probability_max") or [None])[idx]
                d_prob = int(round(float(d_prob_raw))) if d_prob_raw is not None else None
                d_wind = _clean_num((daily.get("wind_speed_10m_max") or [0])[idx])

                weather_obj = {
                    "temperature": d_temp_max if d_temp_max is not None else curr_temp,
                    "temp_min": d_temp_min,
                    "temp_max": d_temp_max,
                    "feels_like": d_feels if d_feels is not None else d_temp_max,
                    "condition": d_cond,
                    "description": d_desc,
                    "humidity": None,
                    "wind_speed": d_wind,
                    "rain_probability": d_prob,
                    "precipitation": d_precip,
                    "weather_date": cleaned_date,
                    "observed_at": f"Forecast for {cleaned_date}",
                    "is_forecast": True,
                    "source": "Open-Meteo API",
                    "current_reference": current_snapshot,
                }
                return {
                    "available": True,
                    "weather": weather_obj,
                    "forecast_available": True,
                    "forecast_message": None,
                    "guidance_message": None,
                    "error_message": None,
                }

            # Requested date is outside the API's forecast range: NEVER fabricate forecast weather
            return {
                "available": False,
                "weather": None,
                "current_observation": current_snapshot,
                "forecast_available": False,
                "forecast_message": "Weather forecast is not currently available for this date.",
                "guidance_message": "General weather-based planning guidance is available.",
                "error_message": "Weather forecast is not currently available for this date.",
            }

        # Current / Today weather
        weather_obj = {
            "temperature": curr_temp,
            "temp_min": _clean_num((daily.get("temperature_2m_min") or [None])[0]) if daily_times else None,
            "temp_max": _clean_num((daily.get("temperature_2m_max") or [None])[0]) if daily_times else None,
            "feels_like": curr_feels,
            "condition": curr_cond,
            "description": curr_desc,
            "humidity": curr_humidity,
            "wind_speed": curr_wind,
            "rain_probability": today_rain_prob,
            "precipitation": curr_precip,
            "weather_date": today_str,
            "observed_at": curr_time or today_str,
            "is_forecast": False,
            "source": "Open-Meteo API",
            "current_reference": current_snapshot,
        }
        return {
            "available": True,
            "weather": weather_obj,
            "forecast_available": True,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": None,
        }
    except (KeyError, TypeError, ValueError, IndexError):
        return {
            "available": False,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": "Live weather information is currently unavailable.",
        }


def classify_weather_condition(
    condition,
    description="",
    temperature=None,
    feels_like=None,
    rain_probability=None,
):
    """
    Classify weather into one of five clear categories:
    'storm', 'rainy', 'very_hot', 'cloudy', or 'clear'.
    """
    text = f"{condition or ''} {description or ''}".lower()

    if any(word in text for word in ("thunderstorm", "storm", "squall", "tornado", "hail")):
        return "storm"
    if any(word in text for word in ("rain", "drizzle", "shower")) or (
        rain_probability is not None and float(rain_probability) >= 60
    ):
        return "rainy"
    if (temperature is not None and float(temperature) >= 36) or (
        feels_like is not None and float(feels_like) >= 38
    ):
        return "very_hot"
    if any(word in text for word in ("cloud", "overcast", "mist", "fog", "snow")):
        return "cloudy"
    return "clear"


def _is_outdoor_category(category):
    """Return True when an attraction category is primarily outdoors."""
    return str(category or "").strip().lower() in OUTDOOR_CATEGORIES


def _dataset_indoor_alternatives(destination, excluded_names=None):
    """Find indoor/sheltered attractions that actually exist in the demo dataset."""
    cleaned_dest = " ".join(str(destination or "").split()).lower()
    excluded = {name.lower() for name in (excluded_names or [])}
    matches = []

    for place in DEMO_ATTRACTIONS:
        if place["destination"].lower() != cleaned_dest:
            continue
        if place["name"].lower() in excluded:
            continue
        if str(place["category"]).strip().lower() in INDOOR_CATEGORIES:
            matches.append(
                f"{place['name']} ({place['category']} — from local demo dataset)"
            )
    return matches


def get_weather_suggestions(weather_data, destination, recommendations=None):
    """
    Generate travel suitability message and weather-aware activity suggestions
    connected to Phase 5 recommended attractions.
    """
    rec_list = recommendations if isinstance(recommendations, list) else []
    category_type = classify_weather_condition(
        weather_data.get("condition"),
        weather_data.get("description"),
        temperature=weather_data.get("temperature"),
        feels_like=weather_data.get("feels_like"),
        rain_probability=weather_data.get("rain_probability"),
    )

    safety_warning = None
    if category_type == "storm":
        suitability_message = "Weather conditions may affect outdoor activities — severe storm warning."
        safety_warning = (
            "Severe storm or thunderstorm conditions expected. Avoid outdoor travel and prioritize safe indoor attractions."
        )
        suitable_activities = [
            "Museums",
            "Indoor attractions",
            "Cultural centers",
            "Restaurants & cafes",
            "Indoor shopping areas",
        ]
        avoid_activities = [
            "Beaches and coastal activities",
            "Adventure sports and trekking",
            "Open-air sightseeing",
        ]
    elif category_type == "rainy":
        suitability_message = "Rain expected — consider indoor activities."
        suitable_activities = [
            "Museums",
            "Indoor attractions",
            "Shopping",
            "Restaurants",
            "Cultural activities",
        ]
        avoid_activities = [
            "Beaches",
            "Water sports and outdoor adventure",
            "Outdoor hiking and waterfalls",
        ]
    elif category_type == "very_hot":
        suitability_message = "Very hot weather — reduce afternoon outdoor activities."
        suitable_activities = [
            "Early-morning or evening sightseeing",
            "Museums and air-conditioned indoor attractions",
            "Indoor shopping and local restaurants during peak afternoon heat",
            "Cultural centers",
        ]
        avoid_activities = [
            "Strenuous afternoon hiking or trekking",
            "Unshaded midday outdoor sightseeing",
        ]
    elif category_type == "cloudy":
        suitability_message = "Good for outdoor sightseeing and mild-weather travel."
        suitable_activities = [
            "Outdoor sightseeing",
            "Shopping",
            "Nature activities",
            "Cultural walks",
        ]
        avoid_activities = [
            "High-altitude viewpoints if fog or low visibility occurs",
        ]
    else:
        suitability_message = "Good for outdoor activities."
        suitable_activities = [
            "Beaches",
            "Sightseeing",
            "Hiking",
            "Outdoor adventure",
        ]
        avoid_activities = []

    recommended_checks = []
    unsuitable_found = False

    for place in rec_list:
        if not isinstance(place, dict):
            continue
        place_name = place.get("name", "Attraction")
        place_category = place.get("category", "")
        is_outdoor = _is_outdoor_category(place_category)

        if category_type in ("rainy", "storm") and is_outdoor:
            unsuitable_found = True
            cat_lower = str(place_category).strip().lower()
            if cat_lower == "beaches":
                suggestion = "Outdoor beach activity may not be suitable during expected rain."
            else:
                suggestion = f"Outdoor {cat_lower} activity may not be suitable in current weather."
            recommended_checks.append({
                "name": place_name,
                "category": place_category,
                "suitable": False,
                "message": suggestion,
            })
            avoid_activities.append(f"{place_name} ({place_category})")
        elif category_type == "very_hot" and is_outdoor:
            unsuitable_found = True
            recommended_checks.append({
                "name": place_name,
                "category": place_category,
                "suitable": False,
                "message": "High heat expected — visit early morning or evening and prefer indoor options at midday.",
            })
        else:
            recommended_checks.append({
                "name": place_name,
                "category": place_category,
                "suitable": True,
                "message": "Suitable under expected weather conditions.",
            })

    alternative_activities = []
    if category_type in ("rainy", "storm", "very_hot") or unsuitable_found:
        alternative_activities.extend(GENERAL_INDOOR_ALTERNATIVES)
        rec_names = [p.get("name", "") for p in rec_list if isinstance(p, dict)]
        dataset_alts = _dataset_indoor_alternatives(destination, excluded_names=rec_names)
        alternative_activities.extend(dataset_alts)
    else:
        alternative_activities.append(
            "Weather supports outdoor exploration; indoor cultural or local dining stops remain great backup options."
        )

    return {
        "weather_category": category_type,
        "suitability_message": suitability_message,
        "safety_warning": safety_warning,
        "suitable_activities": suitable_activities,
        "avoid_activities": avoid_activities,
        "alternative_activities": alternative_activities,
        "recommended_checks": recommended_checks,
    }


def get_general_planning_guidance():
    """Return non-fabricated general guidance when forecast for a far future date is unavailable."""
    return {
        "weather_category": "unknown",
        "suitability_message": "General weather-based planning guidance is available.",
        "safety_warning": None,
        "suitable_activities": [
            "Keep a balanced mix of outdoor sightseeing and indoor cultural stops",
            "Plan outdoor activities for morning or late afternoon hours",
            "Check updated forecasts within 7–14 days before travel",
        ],
        "avoid_activities": [
            "Over-scheduling weather-sensitive outdoor treks without indoor backups",
        ],
        "alternative_activities": list(GENERAL_INDOOR_ALTERNATIVES),
        "recommended_checks": [],
    }


def get_weather_for_place(place_name, target_date=None, recommendations=None):
    """
    Full India-wide weather lookup:
    Place name -> Find place in data/india_places.csv -> Lat/Lon -> Open-Meteo API -> Clean response.
    """
    cleaned_query = " ".join(str(place_name or "").split())
    if not cleaned_query:
        return {
            "available": False,
            "place_found": False,
            "place": None,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": "Please select an Indian destination to view weather information.",
            "suggestions": None,
        }

    place = find_indian_place(cleaned_query)
    if place is None:
        return {
            "available": False,
            "place_found": False,
            "place": None,
            "weather": None,
            "forecast_available": False,
            "forecast_message": None,
            "guidance_message": None,
            "error_message": (
                f"'{cleaned_query}' was not found in the India destination dataset. "
                "Live weather information is currently unavailable for this input."
            ),
            "suggestions": get_general_planning_guidance(),
        }

    weather_res = get_weather_by_coordinates(
        place.get("latitude"),
        place.get("longitude"),
        target_date=target_date,
    )

    if not weather_res["available"]:
        return {
            "available": False,
            "place_found": True,
            "place": place,
            "weather": None,
            "current_observation": weather_res.get("current_observation"),
            "forecast_available": weather_res.get("forecast_available", False),
            "forecast_message": weather_res.get("forecast_message"),
            "guidance_message": weather_res.get("guidance_message"),
            "error_message": weather_res.get("error_message") or "Live weather information is currently unavailable.",
            "suggestions": get_general_planning_guidance(),
        }

    weather_obj = dict(weather_res["weather"])
    weather_obj["destination"] = place["place_name"]
    weather_obj["district"] = place["district"]
    weather_obj["state"] = place["state"]
    weather_obj["latitude"] = place["latitude"]
    weather_obj["longitude"] = place["longitude"]

    suggestions = get_weather_suggestions(
        weather_obj,
        place["place_name"],
        recommendations=recommendations,
    )
    return {
        "available": True,
        "place_found": True,
        "place": place,
        "weather": weather_obj,
        "forecast_available": True,
        "forecast_message": None,
        "guidance_message": None,
        "error_message": None,
        "suggestions": suggestions,
    }


def get_weather_and_suggestions(destination, recommendations=None, target_date=None):
    """Compatibility wrapper used by Flask routes and downstream services."""
    return get_weather_for_place(
        destination,
        target_date=target_date,
        recommendations=recommendations,
    )


UNAVAILABLE_DATE_MESSAGE = (
    "Weather forecast for this date is not available yet. "
    "Please check again when the date enters the forecast window."
)


def _format_display_date(date_str):
    """Return ('12 December 2026', '12 December') from YYYY-MM-DD."""
    try:
        dt = datetime.strptime(str(date_str).strip(), "%Y-%m-%d").date()
        day_no_pad = str(dt.day)
        return f"{day_no_pad} {dt.strftime('%B %Y')}", f"{day_no_pad} {dt.strftime('%B')}"
    except (TypeError, ValueError):
        return str(date_str), str(date_str)


def get_weather_icon(condition, description="", available=True):
    """Return a clean (emoji_icon, icon_key) pair for a weather condition."""
    if not available:
        return "📅", "unavailable"
    text = f"{condition or ''} {description or ''}".lower()
    if any(w in text for w in ("thunder", "storm", "hail", "squall")):
        return "⛈️", "storm"
    if "snow" in text:
        return "❄️", "snow"
    if any(w in text for w in ("rain", "drizzle", "shower")):
        return "🌧️", "rain"
    if "partly" in text:
        return "⛅", "cloudy"
    if any(w in text for w in ("cloud", "overcast", "fog", "mist")):
        return "☁️", "cloudy"
    return "☀️", "sunny"


def get_day_activity_advice(weather_category):
    """Return concise activity guidance aligned with Sunny/Rainy/Hot/Severe rules."""
    if weather_category == "storm":
        return "Severe weather warning: avoid outdoor travel and choose safe indoor alternatives."
    if weather_category == "rainy":
        return "Rain expected: prefer indoor activities, museums, shopping, and restaurants."
    if weather_category == "very_hot":
        return "Hot weather: avoid outdoor activities during peak afternoon hours; visit outdoors morning/evening."
    if weather_category in ("clear", "cloudy"):
        return "Good weather for outdoor activities and sightseeing."
    return "Forecast not available yet — keep indoor backup plans flexible."


def _daily_val(daily, key, idx):
    """Safely index a daily Open-Meteo array."""
    arr = daily.get(key)
    if isinstance(arr, list) and 0 <= idx < len(arr):
        return arr[idx]
    return None


def _format_hhmm(iso_ts):
    """Format ISO timestamp like '2026-12-03T06:15' into '06:15'."""
    if not iso_ts:
        return None
    text = str(iso_ts).strip()
    if "T" in text:
        return text.split("T", 1)[1][:5]
    return text[:5]


def _trip_date_range(start_date, end_date):
    """Return inclusive list of YYYY-MM-DD date strings between start_date and end_date."""
    try:
        start_dt = datetime.strptime(str(start_date).strip(), "%Y-%m-%d").date()
        end_dt = datetime.strptime(str(end_date).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return []

    if end_dt < start_dt:
        return []

    total_days = min(31, (end_dt - start_dt).days + 1)
    return [(start_dt + timedelta(days=offset)).isoformat() for offset in range(total_days)]


def get_weather_for_trip(latitude, longitude, start_date, end_date, location_name=""):
    """
    Fetch day-wise weather forecast from Open-Meteo for the selected date range.

    Only returns forecast data for dates actually covered by Open-Meteo's forecast
    window (~16 days). Dates outside range are marked unavailable honestly without
    extrapolation or fabrication.
    """
    date_list = _trip_date_range(start_date, end_date)
    if not date_list:
        single = get_weather_by_coordinates(latitude, longitude)
        return {
            "available": single.get("available", False),
            "forecast_status": "full" if single.get("available") else "api_unavailable",
            "forecast_available": single.get("available", False),
            "days": [],
            "forecast_message": None,
            "error_message": single.get("error_message"),
            "current_observation": single.get("weather"),
        }

    if latitude is None or longitude is None:
        days = []
        for idx, d_str in enumerate(date_list):
            disp_date, short_date = _format_display_date(d_str)
            icon_emoji, icon_key = get_weather_icon("", "", available=False)
            days.append({
                "day_number": idx + 1,
                "date": d_str,
                "display_date": disp_date,
                "short_date": short_date,
                "location": location_name,
                "temperature_min": None,
                "temperature_max": None,
                "apparent_temperature_min": None,
                "apparent_temperature_max": None,
                "feels_like_display": None,
                "precipitation_probability": None,
                "precipitation": None,
                "weather_condition": "Forecast unavailable",
                "description": "Coordinates missing for this location.",
                "weather_category": "unknown",
                "weather_icon": icon_emoji,
                "icon_key": icon_key,
                "activity_advice": get_day_activity_advice("unknown"),
                "wind_speed": None,
                "sunrise": None,
                "sunset": None,
                "available": False,
                "status_message": UNAVAILABLE_DATE_MESSAGE,
            })
        return {
            "available": False,
            "forecast_status": "api_unavailable",
            "forecast_available": False,
            "days": days,
            "forecast_message": "Live weather information is currently unavailable.",
            "error_message": "Coordinates missing for this location.",
            "current_observation": None,
        }

    payload, err_msg = _fetch_open_meteo_raw(float(latitude), float(longitude))
    if err_msg or not payload:
        days = []
        for idx, d_str in enumerate(date_list):
            disp_date, short_date = _format_display_date(d_str)
            icon_emoji, icon_key = get_weather_icon("", "", available=False)
            days.append({
                "day_number": idx + 1,
                "date": d_str,
                "display_date": disp_date,
                "short_date": short_date,
                "location": location_name,
                "temperature_min": None,
                "temperature_max": None,
                "apparent_temperature_min": None,
                "apparent_temperature_max": None,
                "feels_like_display": None,
                "precipitation_probability": None,
                "precipitation": None,
                "weather_condition": "Forecast unavailable",
                "description": err_msg or "Live weather information is currently unavailable.",
                "weather_category": "unknown",
                "weather_icon": icon_emoji,
                "icon_key": icon_key,
                "activity_advice": get_day_activity_advice("unknown"),
                "wind_speed": None,
                "sunrise": None,
                "sunset": None,
                "available": False,
                "status_message": err_msg or "Live weather information is currently unavailable.",
            })
        return {
            "available": False,
            "forecast_status": "api_unavailable",
            "forecast_available": False,
            "days": days,
            "forecast_message": err_msg or "Live weather information is currently unavailable.",
            "error_message": err_msg or "Live weather information is currently unavailable.",
            "current_observation": None,
        }

    current = payload.get("current") or {}
    daily = payload.get("daily") or {}
    daily_times = daily.get("time") or []

    curr_cond, curr_desc = interpret_weather_code(current.get("weather_code"))
    curr_rain_prob = _daily_val(daily, "precipitation_probability_max", 0)
    curr_icon, curr_icon_key = get_weather_icon(curr_cond, curr_desc, available=True)
    current_observation = {
        "temperature": _clean_num(current.get("temperature_2m")),
        "feels_like": _clean_num(current.get("apparent_temperature")),
        "condition": curr_cond,
        "description": curr_desc,
        "weather_icon": curr_icon,
        "icon_key": curr_icon_key,
        "humidity": int(round(float(current.get("relative_humidity_2m", 0)))) if current.get("relative_humidity_2m") is not None else None,
        "wind_speed": _clean_num(current.get("wind_speed_10m")),
        "precipitation": _clean_num(current.get("precipitation", 0)),
        "rain_probability": int(round(float(curr_rain_prob))) if curr_rain_prob is not None else None,
        "observed_at": str(current.get("time") or ""),
    }

    days = []
    available_count = 0
    for day_idx, d_str in enumerate(date_list, 1):
        disp_date, short_date = _format_display_date(d_str)
        if d_str in daily_times:
            idx = daily_times.index(d_str)
            d_code = _daily_val(daily, "weather_code", idx)
            d_cond, d_desc = interpret_weather_code(d_code)
            t_min = _clean_num(_daily_val(daily, "temperature_2m_min", idx))
            t_max = _clean_num(_daily_val(daily, "temperature_2m_max", idx))
            app_max = _clean_num(_daily_val(daily, "apparent_temperature_max", idx))
            app_min = _clean_num(_daily_val(daily, "apparent_temperature_min", idx))
            if app_min is not None and app_max is not None:
                feels_display = f"{app_min}°C – {app_max}°C" if app_min != app_max else f"{app_max}°C"
            elif app_max is not None:
                feels_display = f"{app_max}°C"
            elif app_min is not None:
                feels_display = f"{app_min}°C"
            else:
                feels_display = None
            prob_raw = _daily_val(daily, "precipitation_probability_max", idx)
            rain_prob = int(round(float(prob_raw))) if prob_raw is not None else None
            precip = _clean_num(_daily_val(daily, "precipitation_sum", idx))
            wind = _clean_num(_daily_val(daily, "wind_speed_10m_max", idx))
            sunrise = _format_hhmm(_daily_val(daily, "sunrise", idx))
            sunset = _format_hhmm(_daily_val(daily, "sunset", idx))
            category = classify_weather_condition(
                d_cond,
                d_desc,
                temperature=t_max,
                feels_like=app_max,
                rain_probability=rain_prob,
            )
            icon_emoji, icon_key = get_weather_icon(d_cond, d_desc, available=True)
            available_count += 1
            days.append({
                "day_number": day_idx,
                "date": d_str,
                "display_date": disp_date,
                "short_date": short_date,
                "location": location_name,
                "temperature_min": t_min,
                "temperature_max": t_max,
                "apparent_temperature_min": app_min,
                "apparent_temperature_max": app_max,
                "feels_like_display": feels_display,
                "precipitation_probability": rain_prob,
                "precipitation": precip,
                "weather_condition": d_cond,
                "description": d_desc,
                "weather_category": category,
                "weather_icon": icon_emoji,
                "icon_key": icon_key,
                "activity_advice": get_day_activity_advice(category),
                "wind_speed": wind,
                "sunrise": sunrise,
                "sunset": sunset,
                "available": True,
                "status_message": None,
            })
        else:
            icon_emoji, icon_key = get_weather_icon("", "", available=False)
            days.append({
                "day_number": day_idx,
                "date": d_str,
                "display_date": disp_date,
                "short_date": short_date,
                "location": location_name,
                "temperature_min": None,
                "temperature_max": None,
                "apparent_temperature_min": None,
                "apparent_temperature_max": None,
                "feels_like_display": None,
                "precipitation_probability": None,
                "precipitation": None,
                "weather_condition": "Forecast unavailable",
                "description": UNAVAILABLE_DATE_MESSAGE,
                "weather_category": "unknown",
                "weather_icon": icon_emoji,
                "icon_key": icon_key,
                "activity_advice": get_day_activity_advice("unknown"),
                "wind_speed": None,
                "sunrise": None,
                "sunset": None,
                "available": False,
                "status_message": UNAVAILABLE_DATE_MESSAGE,
            })

    if available_count == len(date_list):
        forecast_status = "full"
        forecast_message = None
    elif available_count > 0:
        forecast_status = "partial"
        forecast_message = (
            f"Weather forecast is available for {available_count} of {len(date_list)} travel days. "
            f"{UNAVAILABLE_DATE_MESSAGE}"
        )
    else:
        forecast_status = "unavailable_range"
        forecast_message = UNAVAILABLE_DATE_MESSAGE

    return {
        "available": available_count > 0,
        "forecast_available": available_count > 0,
        "forecast_status": forecast_status,
        "days": days,
        "forecast_message": forecast_message,
        "error_message": forecast_message if available_count == 0 else None,
        "current_observation": current_observation,
    }


def _resolve_place_coords(place_query, fallback_coords=None):
    """
    Resolve Indian place info from data/india_places.csv first, then known demo
    attractions (e.g., Solang Valley), then provided fallback coordinates.
    """
    place = find_indian_place(place_query)
    if place and place.get("latitude") is not None and place.get("longitude") is not None:
        return place

    attr = find_attraction_by_name(place_query)
    if attr and attr.get("lat") is not None and attr.get("lon") is not None:
        return {
            "place_id": "",
            "place_name": attr["name"],
            "display_name": f"{attr['name']}, {attr['destination']}",
            "district": "",
            "state": attr["destination"],
            "latitude": float(attr["lat"]),
            "longitude": float(attr["lon"]),
        }

    if fallback_coords and fallback_coords.get("lat") is not None and fallback_coords.get("lon") is not None:
        return {
            "place_id": fallback_coords.get("place_id", ""),
            "place_name": fallback_coords.get("name", place_query),
            "display_name": fallback_coords.get("display_name", place_query),
            "district": fallback_coords.get("district", ""),
            "state": fallback_coords.get("state", ""),
            "latitude": float(fallback_coords["lat"]),
            "longitude": float(fallback_coords["lon"]),
        }
    return None


def get_places_weather_forecasts(place_items, start_date, end_date, exclude_names=None, max_places=6):
    """
    Fetch Open-Meteo daily forecasts across [start_date, end_date] for selected or
    itinerary places (e.g., Solang Valley, Rohtang Pass, Baga Beach, Mysore Palace).
    """
    excluded = {str(n or "").strip().lower() for n in (exclude_names or []) if n}
    results = []
    seen = set()

    for item in (place_items or []):
        if len(results) >= max_places:
            break

        if isinstance(item, dict):
            name = (item.get("name") or item.get("place_name") or item.get("title") or "").strip()
            category = item.get("category", "Place to Visit")
            lat = item.get("lat") if item.get("lat") is not None else item.get("latitude")
            lon = item.get("lon") if item.get("lon") is not None else item.get("longitude")
            role = item.get("role", "Selected / Itinerary Place")
        else:
            name = " ".join(str(item or "").split()).strip()
            category = "Selected Place"
            lat = None
            lon = None
            role = "Selected Place"

        if not name or name.lower() in excluded or name.lower() in seen:
            continue
        seen.add(name.lower())

        resolved = None
        if lat is not None and lon is not None:
            resolved = {
                "place_name": name,
                "display_name": name,
                "latitude": float(lat),
                "longitude": float(lon),
            }
        else:
            resolved = _resolve_place_coords(name)

        if not resolved or resolved.get("latitude") is None or resolved.get("longitude") is None:
            results.append({
                "place_name": name,
                "display_name": name,
                "category": category,
                "role": role,
                "latitude": None,
                "longitude": None,
                "available": False,
                "forecast_status": "place_not_found",
                "forecast_message": "Coordinates are not available in our India dataset for this location.",
                "days": [],
            })
            continue

        trip_wx = get_weather_for_trip(
            resolved["latitude"],
            resolved["longitude"],
            start_date,
            end_date,
            location_name=resolved.get("place_name", name),
        )
        results.append({
            "place_name": resolved.get("place_name", name),
            "display_name": resolved.get("display_name", name),
            "category": category,
            "role": role,
            "latitude": resolved["latitude"],
            "longitude": resolved["longitude"],
            "available": trip_wx["available"],
            "forecast_status": trip_wx["forecast_status"],
            "forecast_message": trip_wx.get("forecast_message"),
            "current_observation": trip_wx.get("current_observation"),
            "days": trip_wx.get("days") or [],
        })

    return results


def attach_selected_places_weather(weather_result, place_items, start_date, end_date, extra_places=None):
    """Attach daily Open-Meteo forecasts for itinerary/selected places onto an existing weather_result."""
    if not weather_result:
        return weather_result
    combined = list(place_items or [])
    for extra in (extra_places or []):
        combined.append({"name": extra, "category": "Custom Place", "role": "Selected Place"})

    dest_name = (weather_result.get("place") or {}).get("place_name", "")
    places_forecasts = get_places_weather_forecasts(
        combined,
        start_date,
        end_date,
        exclude_names=[dest_name] if dest_name else [],
    )
    updated = dict(weather_result)
    updated["selected_places_weather"] = places_forecasts
    return updated


def get_route_and_destination_weather(
    origin_name,
    destination_name,
    start_date,
    end_date,
    route_result=None,
    recommendations=None,
    extra_places=None,
):
    """
    Build connected FROM -> TO trip weather covering:
    A. Travel Route Weather on start_date (Origin + Suggested/Intermediate stops + Destination)
    B. Origin & Selected / Itinerary Places daily weather (e.g., Solang Valley)
    C. Destination Day-Wise Weather across [start_date, end_date]
    D. Activity & packing suitability connected to recommendations.
    """
    route_result = route_result or {}
    dest_place = _resolve_place_coords(destination_name, route_result.get("destination_coords"))
    orig_place = _resolve_place_coords(origin_name, route_result.get("origin_coords"))

    # Origin full trip-window summary when origin is supplied
    origin_weather = None
    if orig_place and orig_place.get("latitude") is not None and orig_place.get("longitude") is not None:
        orig_trip = get_weather_for_trip(
            orig_place["latitude"],
            orig_place["longitude"],
            start_date,
            end_date,
            location_name=orig_place["display_name"],
        )
        origin_weather = {
            "place_name": orig_place["place_name"],
            "display_name": orig_place["display_name"],
            "role": "Origin",
            "latitude": orig_place["latitude"],
            "longitude": orig_place["longitude"],
            "available": orig_trip["available"],
            "forecast_status": orig_trip["forecast_status"],
            "forecast_message": orig_trip.get("forecast_message"),
            "days": orig_trip.get("days") or [],
        }

    # A. Travel route checkpoint weather (departure date = start_date)
    route_stops_weather = []
    checkpoints = []
    if orig_place:
        checkpoints.append(("Origin", orig_place))
    for stop in (route_result.get("suggested_stops") or [])[:3]:
        if stop.get("latitude") is not None and stop.get("longitude") is not None:
            checkpoints.append(("Suggested stop", stop))
    if dest_place:
        checkpoints.append(("Destination", dest_place))

    for role_label, cp in checkpoints:
        cp_label = cp.get("display_name") or cp.get("place_name") or ""
        cp_trip = get_weather_for_trip(
            cp.get("latitude"),
            cp.get("longitude"),
            start_date,
            start_date,
            location_name=cp_label,
        )
        day0 = cp_trip["days"][0] if cp_trip.get("days") else None
        route_stops_weather.append({
            "role": role_label,
            "place_name": cp.get("place_name", cp_label),
            "display_name": cp_label,
            "date": str(start_date),
            "display_date": day0.get("display_date", str(start_date)) if day0 else str(start_date),
            "available": bool(day0 and day0.get("available")),
            "temperature_min": day0.get("temperature_min") if day0 else None,
            "temperature_max": day0.get("temperature_max") if day0 else None,
            "feels_like_display": day0.get("feels_like_display") if day0 else None,
            "precipitation_probability": day0.get("precipitation_probability") if day0 else None,
            "precipitation": day0.get("precipitation") if day0 else None,
            "weather_condition": day0.get("weather_condition") if day0 else "Forecast unavailable",
            "description": day0.get("description") if day0 else "Forecast unavailable",
            "weather_icon": day0.get("weather_icon") if day0 else "📅",
            "wind_speed": day0.get("wind_speed") if day0 else None,
            "status_message": day0.get("status_message") if day0 else cp_trip.get("error_message"),
            "current_observation": cp_trip.get("current_observation"),
        })

    # Selected / itinerary places forecasts
    place_inputs = list(recommendations or [])
    for extra in (extra_places or []):
        place_inputs.append({"name": extra, "category": "Custom Place", "role": "Selected Place"})

    selected_places_weather = get_places_weather_forecasts(
        place_inputs,
        start_date,
        end_date,
        exclude_names=[dest_place["place_name"]] if dest_place else [],
    )

    # B. Destination day-wise forecast across all trip dates
    if not dest_place:
        return {
            "available": False,
            "place_found": False,
            "place": None,
            "origin_place": orig_place,
            "origin_weather": origin_weather,
            "selected_places_weather": selected_places_weather,
            "weather": None,
            "daily_weather": [],
            "route_stops_weather": route_stops_weather,
            "forecast_available": False,
            "forecast_status": "place_not_found",
            "forecast_message": None,
            "guidance_message": "General weather-based planning guidance is available.",
            "error_message": (
                f"'{destination_name}' was not found in the India destination dataset. "
                "Live weather information is currently unavailable for this input."
            ),
            "suggestions": get_general_planning_guidance(),
        }

    dest_trip = get_weather_for_trip(
        dest_place["latitude"],
        dest_place["longitude"],
        start_date,
        end_date,
        location_name=dest_place["display_name"],
    )

    daily_days = dest_trip.get("days") or []
    available_days = [d for d in daily_days if d.get("available")]

    # Build representative summary snapshot from first available forecast day (never fake out-of-range)
    if available_days:
        first_day = available_days[0]
        summary_weather = {
            "destination": dest_place["place_name"],
            "district": dest_place.get("district", ""),
            "state": dest_place.get("state", ""),
            "latitude": dest_place["latitude"],
            "longitude": dest_place["longitude"],
            "temperature": first_day["temperature_max"],
            "temp_min": first_day["temperature_min"],
            "temp_max": first_day["temperature_max"],
            "feels_like": first_day["apparent_temperature_max"] or first_day["temperature_max"],
            "feels_like_display": first_day.get("feels_like_display"),
            "condition": first_day["weather_condition"],
            "description": first_day["description"],
            "weather_icon": first_day.get("weather_icon", "☀️"),
            "wind_speed": first_day["wind_speed"],
            "rain_probability": first_day["precipitation_probability"],
            "precipitation": first_day["precipitation"],
            "sunrise": first_day["sunrise"],
            "sunset": first_day["sunset"],
            "weather_date": first_day["date"],
            "observed_at": f"Forecast starting {first_day['date']}",
            "is_forecast": True,
            "source": "Open-Meteo API",
            "current_reference": dest_trip.get("current_observation"),
        }
        suggestions = get_weather_suggestions(
            summary_weather,
            dest_place["place_name"],
            recommendations=recommendations,
        )
        # Attach day-by-day activity suitability notes
        for d in daily_days:
            if d.get("available"):
                day_sug = get_weather_suggestions(
                    {
                        "condition": d["weather_condition"],
                        "description": d["description"],
                        "temperature": d["temperature_max"],
                        "feels_like": d["apparent_temperature_max"],
                        "rain_probability": d["precipitation_probability"],
                    },
                    dest_place["place_name"],
                    recommendations=None,
                )
                d["suitability_message"] = day_sug["suitability_message"]
            else:
                d["suitability_message"] = UNAVAILABLE_DATE_MESSAGE

        return {
            "available": True,
            "place_found": True,
            "place": dest_place,
            "origin_place": orig_place,
            "origin_weather": origin_weather,
            "selected_places_weather": selected_places_weather,
            "weather": summary_weather,
            "current_observation": dest_trip.get("current_observation"),
            "daily_weather": daily_days,
            "route_stops_weather": route_stops_weather,
            "forecast_available": True,
            "forecast_status": dest_trip["forecast_status"],
            "forecast_message": dest_trip.get("forecast_message"),
            "guidance_message": (
                "General weather-based planning guidance applies to uncovered dates."
                if dest_trip["forecast_status"] == "partial" else None
            ),
            "error_message": None,
            "suggestions": suggestions,
        }

    # All dates out of forecast range OR Open-Meteo API unavailable
    for d in daily_days:
        d["suitability_message"] = d.get("status_message") or UNAVAILABLE_DATE_MESSAGE

    return {
        "available": False,
        "place_found": True,
        "place": dest_place,
        "origin_place": orig_place,
        "origin_weather": origin_weather,
        "selected_places_weather": selected_places_weather,
        "weather": None,
        "current_observation": dest_trip.get("current_observation"),
        "daily_weather": daily_days,
        "route_stops_weather": route_stops_weather,
        "forecast_available": False,
        "forecast_status": dest_trip["forecast_status"],
        "forecast_message": dest_trip.get("forecast_message"),
        "guidance_message": "General weather-based planning guidance is available.",
        "error_message": dest_trip.get("error_message") or UNAVAILABLE_DATE_MESSAGE,
        "suggestions": get_general_planning_guidance(),
    }
