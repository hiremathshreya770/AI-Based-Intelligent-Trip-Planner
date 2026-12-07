"""
Content-Based Recommendation Engine (Phase 5).

Uses local development/demo tourist attraction data and a transparent
weighted scoring formula based on interest match, budget suitability,
and destination match. Does not use live pricing, live availability,
or a trained machine-learning model.
"""

# Weights for the explainable content-based scoring formula
INTEREST_WEIGHT = 0.60
BUDGET_WEIGHT = 0.25
DESTINATION_WEIGHT = 0.15

OUTDOOR_CATEGORIES = {"beaches", "adventure", "nature"}

DESTINATION_ALIASES = {
    "goa": "goa",
    "panaji": "goa",
    "calangute": "goa",
    "baga": "goa",
    "palolem": "goa",
    "margao": "goa",
    "mysuru": "mysuru",
    "mysore": "mysuru",
    "manali": "manali",
    "bengaluru": "bengaluru",
    "bangalore": "bengaluru",
}

# Normalize minor singular/plural differences between UI labels and tags
TAG_ALIASES = {
    "beach": "beaches",
    "beaches": "beaches",
    "adventure": "adventure",
    "history": "history",
    "historical places": "history",
    "nature": "nature",
    "shopping": "shopping",
    "food": "food",
    "culture": "culture",
    "nightlife": "nightlife",
}

# Local development/demo dataset (NOT live prices or live availability)
# Landmark coordinates verified via OpenStreetMap Nominatim / India dataset
DEMO_ATTRACTIONS = [
    # --- Goa ---
    {
        "name": "Baga Beach",
        "destination": "Goa",
        "category": "Beaches",
        "tags": ["beaches", "food", "nightlife"],
        "approximate_cost": 500,
        "lat": 15.55737,
        "lon": 73.75098,
        "description": "Popular coastal stretch known for sandy shores, beachside shacks, and lively evening spots.",
    },
    {
        "name": "Calangute Water Sports Zone",
        "destination": "Goa",
        "category": "Adventure",
        "tags": ["adventure", "beaches"],
        "approximate_cost": 1800,
        "lat": 15.54249,
        "lon": 73.75556,
        "description": "Hub for coastal adventure activities such as parasailing, jet skiing, and banana boat rides.",
    },
    {
        "name": "Anjuna Flea Market & Coastal Cafes",
        "destination": "Goa",
        "category": "Food",
        "tags": ["food", "shopping", "beaches"],
        "approximate_cost": 600,
        "lat": 15.58514,
        "lon": 73.7416,
        "description": "Vibrant market area offering local street snacks, Goan seafood stalls, and handmade souvenirs.",
    },
    {
        "name": "Dudhsagar Waterfalls Excursion",
        "destination": "Goa",
        "category": "Nature",
        "tags": ["nature", "adventure"],
        "approximate_cost": 1500,
        "lat": 15.31562,
        "lon": 74.31425,
        "description": "Scenic four-tiered waterfall surrounded by lush forest trails on the Goa-Karnataka border.",
    },
    {
        "name": "Basilica of Bom Jesus",
        "destination": "Goa",
        "category": "History",
        "tags": ["history", "culture"],
        "approximate_cost": 100,
        "lat": 15.5007,
        "lon": 73.9117,
        "description": "Historic 16th-century landmark in Old Goa showcasing classic Baroque architecture.",
    },
    {
        "name": "Fontainhas Latin Quarter & Local Eateries",
        "destination": "Goa",
        "category": "Culture",
        "tags": ["culture", "history", "food"],
        "approximate_cost": 400,
        "lat": 15.49666,
        "lon": 73.83108,
        "description": "Heritage neighborhood with colorful Portuguese-style houses, art galleries, and traditional bakeries.",
    },
    # --- Mysuru ---
    {
        "name": "Mysore Palace",
        "destination": "Mysuru",
        "category": "History",
        "tags": ["history", "culture"],
        "approximate_cost": 150,
        "lat": 12.30522,
        "lon": 76.65538,
        "description": "Grand royal residence famous for Indo-Saracenic architecture, intricate halls, and heritage exhibits.",
    },
    {
        "name": "Jaganmohan Palace Art Gallery",
        "destination": "Mysuru",
        "category": "Culture",
        "tags": ["culture", "history"],
        "approximate_cost": 100,
        "lat": 12.30681,
        "lon": 76.65094,
        "description": "Historic palace converted into a museum displaying traditional paintings and musical instruments.",
    },
    {
        "name": "Chamundi Hill & Heritage Steps",
        "destination": "Mysuru",
        "category": "Culture",
        "tags": ["culture", "history", "nature"],
        "approximate_cost": 200,
        "lat": 12.2724,
        "lon": 76.67039,
        "description": "Hilltop landmark offering panoramic city views, scenic climbing steps, and cultural significance.",
    },
    {
        "name": "Devaraja Traditional Market",
        "destination": "Mysuru",
        "category": "Shopping",
        "tags": ["shopping", "culture", "food"],
        "approximate_cost": 400,
        "lat": 12.31102,
        "lon": 76.65202,
        "description": "Bustling century-old market known for silk, sandalwood crafts, spices, and local Mysuru snacks.",
    },
    {
        "name": "Brindavan Gardens",
        "destination": "Mysuru",
        "category": "Nature",
        "tags": ["nature"],
        "approximate_cost": 150,
        "lat": 12.43976,
        "lon": 76.38276,
        "description": "Terraced botanical gardens beside Krishnaraja Sagar Dam featuring landscaped lawns and fountains.",
    },
    {
        "name": "GRS Fantasy Park",
        "destination": "Mysuru",
        "category": "Adventure",
        "tags": ["adventure"],
        "approximate_cost": 950,
        "lat": 12.3541,
        "lon": 76.63381,
        "description": "Amusement and water park offering thrill rides and family-friendly outdoor attractions.",
    },
    # --- Manali ---
    {
        "name": "Solang Valley",
        "destination": "Manali",
        "category": "Adventure",
        "tags": ["adventure", "nature"],
        "approximate_cost": 2000,
        "lat": 32.3161,
        "lon": 77.15656,
        "description": "Alpine valley famous for paragliding, zorbing, ropeway views, and mountain meadows.",
    },
    {
        "name": "Jogini Waterfall Trek",
        "destination": "Manali",
        "category": "Nature",
        "tags": ["nature", "adventure"],
        "approximate_cost": 300,
        "lat": 32.27674,
        "lon": 77.19055,
        "description": "Refreshing forest and village trail leading to a multi-level mountain cascade near Vashisht.",
    },
    {
        "name": "Rohtang Pass Scenic Route",
        "destination": "Manali",
        "category": "Nature",
        "tags": ["nature", "adventure"],
        "approximate_cost": 2500,
        "lat": 32.371,
        "lon": 77.24627,
        "description": "High-altitude mountain pass offering dramatic Himalayan snow peaks and valley vistas.",
    },
    {
        "name": "Hadimba Devi Temple & Cedar Forest",
        "destination": "Manali",
        "category": "Culture",
        "tags": ["culture", "history", "nature"],
        "approximate_cost": 100,
        "lat": 32.24844,
        "lon": 77.18084,
        "description": "Ancient wooden pagoda-style temple nestled inside peaceful deodar cedar woods.",
    },
    {
        "name": "Old Manali Riverside Cafes",
        "destination": "Manali",
        "category": "Food",
        "tags": ["food", "nightlife", "nature"],
        "approximate_cost": 800,
        "lat": 32.25516,
        "lon": 77.17659,
        "description": "Relaxed mountain cafes along the Manalsu river serving Himachali dishes and acoustic music.",
    },
    {
        "name": "Mall Road Manali",
        "destination": "Manali",
        "category": "Shopping",
        "tags": ["shopping", "food"],
        "approximate_cost": 700,
        "lat": 32.24443,
        "lon": 77.18956,
        "description": "Central walking street packed with woolen handicraft shops, bakeries, and local food stalls.",
    },
    # --- Bengaluru ---
    {
        "name": "Lalbagh Botanical Garden",
        "destination": "Bengaluru",
        "category": "Nature",
        "tags": ["nature", "history"],
        "approximate_cost": 100,
        "lat": 12.97194,
        "lon": 77.59369,
        "description": "Historic 240-acre garden featuring rare tropical plants, walking trails, and an iconic glass house.",
    },
    {
        "name": "Bangalore Palace",
        "destination": "Bengaluru",
        "category": "History",
        "tags": ["history", "culture"],
        "approximate_cost": 300,
        "lat": 12.9986,
        "lon": 77.59201,
        "description": "Tudor-style heritage palace featuring carved wooden interiors and historical photographs.",
    },
    {
        "name": "VV Puram Food Street",
        "destination": "Bengaluru",
        "category": "Food",
        "tags": ["food", "culture"],
        "approximate_cost": 400,
        "lat": 12.95318,
        "lon": 77.57611,
        "description": "Famous evening food lane serving classic South Indian snacks, dosas, and traditional sweets.",
    },
    {
        "name": "Indiranagar 100 Feet Road",
        "destination": "Bengaluru",
        "category": "Nightlife",
        "tags": ["nightlife", "food", "shopping"],
        "approximate_cost": 1500,
        "lat": 12.97329,
        "lon": 77.64047,
        "description": "Lively neighborhood lined with music lounges, restaurants, and boutique retail stores.",
    },
    {
        "name": "Commercial Street",
        "destination": "Bengaluru",
        "category": "Shopping",
        "tags": ["shopping", "food"],
        "approximate_cost": 600,
        "lat": 12.98222,
        "lon": 77.60825,
        "description": "Busy heritage shopping district known for apparel, accessories, footwear, and quick street bites.",
    },
    {
        "name": "Nandi Hills Sunrise Trail",
        "destination": "Bengaluru",
        "category": "Adventure",
        "tags": ["adventure", "nature", "history"],
        "approximate_cost": 500,
        "lat": 13.53793,
        "lon": 77.73244,
        "description": "Popular hill fortress near Bengaluru offering early-morning trekking views and cycling routes.",
    },
]


def _normalize_tag(value):
    """Normalize an interest or tag name to a canonical lowercase label."""
    cleaned = str(value).strip().lower()
    return TAG_ALIASES.get(cleaned, cleaned)


def get_supported_destinations():
    """Return a sorted list of destinations available in the demo dataset."""
    return sorted({item["destination"] for item in DEMO_ATTRACTIONS})


def calculate_budget_score(approx_cost, total_budget, travellers=1):
    """
    Compute budget suitability between 0.0 and 1.0.

    Compares the attraction's approximate per-person cost against the user's
    per-person budget so higher costs relative to budget receive lower scores.
    """
    if total_budget is None or total_budget <= 0:
        return 0.0

    safe_travellers = max(int(travellers or 1), 1)
    per_person_budget = float(total_budget) / safe_travellers

    if approx_cost <= 0:
        return 1.0

    ratio = float(approx_cost) / per_person_budget
    if ratio <= 0.15:
        return 1.0
    if ratio <= 0.35:
        return 0.85
    if ratio <= 0.60:
        return 0.65
    if ratio <= 1.00:
        return 0.40
    return round(max(0.0, 0.25 * (per_person_budget / float(approx_cost))), 4)


def _format_interest_list(tags):
    """Format a list of matched interest tags into readable English."""
    if not tags:
        return ""
    if len(tags) == 1:
        return tags[0]
    if len(tags) == 2:
        return f"{tags[0]} and {tags[1]}"
    return f"{', '.join(tags[:-1])}, and {tags[-1]}"


def _build_reason(matched_tags, approx_cost, total_budget, budget_score):
    """Generate a simple, transparent explanation for why a place was recommended."""
    interest_phrase = _format_interest_list(matched_tags)

    if budget_score >= 0.85:
        budget_phrase = f"fits comfortably within your ₹{total_budget} budget"
    elif budget_score >= 0.50:
        budget_phrase = f"fits within your ₹{total_budget} budget"
    else:
        budget_phrase = (
            f"its estimated cost (₹{approx_cost}) is high relative to your ₹{total_budget} budget"
        )

    if budget_score >= 0.50:
        return f"Matches your interest in {interest_phrase} and {budget_phrase}."
    return f"Matches your interest in {interest_phrase}, though {budget_phrase}."


def _resolve_demo_destination(destination):
    """Map formatted India place strings or aliases (e.g. Panaji -> Goa) to demo destinations."""
    cleaned = " ".join(str(destination or "").split()).lower()
    if not cleaned:
        return ""
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    head = parts[0] if parts else cleaned
    if head in DESTINATION_ALIASES:
        return DESTINATION_ALIASES[head]
    for part in parts[1:]:
        if part in DESTINATION_ALIASES:
            return DESTINATION_ALIASES[part]
    return head


def _apply_weather_factor(place_category, weather_result):
    """
    Compute an optional weather suitability score delta and note.

    Weather acts as an additional factor alongside interest, budget, and
    destination match when weather information is available.
    """
    if not weather_result or not weather_result.get("available"):
        return 0.0, None

    suggestions = weather_result.get("suggestions") or {}
    weather_category = suggestions.get("weather_category", "clear")
    is_outdoor = str(place_category or "").strip().lower() in OUTDOOR_CATEGORIES

    if weather_category in ("rainy", "storm"):
        if is_outdoor:
            return -0.15, "Weather note: outdoor activity may be less suitable due to expected rain/storms."
        return 0.08, "Weather note: indoor-friendly choice suited for rainy weather."
    if weather_category == "very_hot":
        if is_outdoor:
            return -0.08, "Weather note: high heat expected — prefer morning or evening visits."
        return 0.05, "Weather note: good indoor option during peak afternoon heat."
    if weather_category in ("clear", "cloudy") and is_outdoor:
        return 0.04, "Weather note: well-suited for current outdoor conditions."
    return 0.0, None


def find_attraction_by_name(place_name):
    """Find a demo attraction entry by name or partial name (contains verified coordinates)."""
    cleaned = " ".join(str(place_name or "").split()).lower()
    if not cleaned:
        return None
    for place in DEMO_ATTRACTIONS:
        pname = place["name"].lower()
        if pname == cleaned or cleaned in pname or pname in cleaned:
            return dict(place)
    return None


def get_recommendations(destination, interests, budget, travellers=1, weather_result=None):
    """
    Recommend and rank attractions for a trip using content-based filtering.

    Returns a dictionary containing:
    - recommendations: ranked list of matching attraction dicts
    - status_message: helpful message when inputs are invalid or no matches exist
    - supported_destinations: available demo destinations
    """
    supported = get_supported_destinations()
    cleaned_destination = _resolve_demo_destination(destination)

    if not cleaned_destination:
        return {
            "recommendations": [],
            "status_message": "Please provide a destination to get recommendations.",
            "supported_destinations": supported,
        }

    try:
        numeric_budget = float(budget)
    except (TypeError, ValueError):
        numeric_budget = 0.0

    if numeric_budget <= 0:
        return {
            "recommendations": [],
            "status_message": "Please enter a valid budget greater than ₹0 to get recommendations.",
            "supported_destinations": supported,
        }

    normalized_interests = []
    seen = set()
    for item in interests or []:
        norm = _normalize_tag(item)
        if norm and norm not in seen:
            seen.add(norm)
            normalized_interests.append(norm)

    if not normalized_interests:
        return {
            "recommendations": [],
            "status_message": "Please select at least one interest to get tailored recommendations.",
            "supported_destinations": supported,
        }

    destination_places = [
        place for place in DEMO_ATTRACTIONS
        if place["destination"].lower() == cleaned_destination
    ]

    if not destination_places:
        return {
            "recommendations": [],
            "status_message": (
                f"We don't have demo attraction data for '{destination}' yet. "
                f"Currently available demo destinations: {', '.join(supported)}."
            ),
            "supported_destinations": supported,
        }

    results = []
    display_budget = int(numeric_budget) if numeric_budget.is_integer() else round(numeric_budget, 2)

    for place in destination_places:
        place_tags = [_normalize_tag(tag) for tag in place["tags"]]
        matched_tags = [tag for tag in normalized_interests if tag in place_tags]

        # Skip attractions that do not match any of the user's selected interests
        if not matched_tags:
            continue

        interest_score = len(matched_tags) / len(normalized_interests)
        budget_score = calculate_budget_score(place["approximate_cost"], numeric_budget, travellers)
        destination_score = 1.0

        final_score = (
            INTEREST_WEIGHT * interest_score
            + BUDGET_WEIGHT * budget_score
            + DESTINATION_WEIGHT * destination_score
        )
        weather_delta, weather_note = _apply_weather_factor(place["category"], weather_result)
        adjusted_score = max(0.0, min(1.0, final_score + weather_delta))
        score_percent = int(round(adjusted_score * 100))

        reason_text = _build_reason(
            matched_tags,
            place["approximate_cost"],
            display_budget,
            budget_score,
        )
        if weather_note:
            reason_text = f"{reason_text} {weather_note}"

        results.append({
            "name": place["name"],
            "destination": place["destination"],
            "category": place["category"],
            "description": place["description"],
            "approximate_cost": place["approximate_cost"],
            "lat": place.get("lat"),
            "lon": place.get("lon"),
            "score": score_percent,
            "matched_interests": matched_tags,
            "reason": reason_text,
        })

    if not results:
        return {
            "recommendations": [],
            "status_message": (
                f"No demo attractions in {destination_places[0]['destination']} matched "
                "your selected interests. Try adjusting your interests or destination."
            ),
            "supported_destinations": supported,
        }

    # Sort highest recommendation score first, then lower cost, then name
    results.sort(key=lambda item: (-item["score"], item["approximate_cost"], item["name"]))

    return {
        "recommendations": results,
        "status_message": None,
        "supported_destinations": supported,
    }
