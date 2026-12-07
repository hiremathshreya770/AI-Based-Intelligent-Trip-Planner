"""
Hotel Recommendation Service (Phase 9 - Part A).

Uses clearly labelled local development/demo hotel data (NOT live hotel
availability or live prices). Ranks hotels based on destination, user
accommodation preference, overall budget, and number of travellers.
"""

import math

from services.recommendation import _resolve_demo_destination

# Local development/demo hotel dataset (NOT live prices or live availability)
DEMO_HOTELS = [
    # --- Goa ---
    {
        "name": "Sea Breeze Hostel & Stay",
        "destination": "Goa",
        "price_per_night": 950,
        "category": "Budget",
        "rating": 4.1,
        "area": "Calangute",
        "description": "Clean budget coastal stay within walking distance of North Goa beaches and bus stops.",
    },
    {
        "name": "Palm Grove Coastal Inn",
        "destination": "Goa",
        "price_per_night": 1150,
        "category": "Budget",
        "rating": 4.2,
        "area": "Baga",
        "description": "Simple guesthouse with bright rooms close to Baga Beach and local cafes.",
    },
    {
        "name": "Azure Bay Residency",
        "destination": "Goa",
        "price_per_night": 2100,
        "category": "Moderate",
        "rating": 4.4,
        "area": "Candolim",
        "description": "Comfortable mid-range hotel featuring airy balconies and easy coastal road access.",
    },
    {
        "name": "Heritage Panaji Suites",
        "destination": "Goa",
        "price_per_night": 2300,
        "category": "Moderate",
        "rating": 4.5,
        "area": "Panaji",
        "description": "Charming boutique stay near Fontainhas Latin Quarter and central Goa transit hubs.",
    },
    {
        "name": "Mandovi Waterfront Resort",
        "destination": "Goa",
        "price_per_night": 4400,
        "category": "Premium",
        "rating": 4.7,
        "area": "Dona Paula",
        "description": "Upscale sea-facing resort with spacious suites, garden lounge, and leisure amenities.",
    },
    # --- Mysuru ---
    {
        "name": "Palace View Lodge",
        "destination": "Mysuru",
        "price_per_night": 900,
        "category": "Budget",
        "rating": 4.1,
        "area": "Near Mysore Palace",
        "description": "Affordable centrally located lodge offering easy access to Mysuru heritage landmarks.",
    },
    {
        "name": "Devaraja Heritage Inn",
        "destination": "Mysuru",
        "price_per_night": 1100,
        "category": "Budget",
        "rating": 4.2,
        "area": "Devaraja Mohalla",
        "description": "Value stay steps away from Devaraja Market and major city bus routes.",
    },
    {
        "name": "Chamundi Courtyard Hotel",
        "destination": "Mysuru",
        "price_per_night": 1950,
        "category": "Moderate",
        "rating": 4.4,
        "area": "Nazarbad",
        "description": "Welcoming mid-range hotel located between Mysore Palace and Chamundi Hill road.",
    },
    {
        "name": "Royal Mysore Residency",
        "destination": "Mysuru",
        "price_per_night": 2200,
        "category": "Moderate",
        "rating": 4.5,
        "area": "Jayalakshmipuram",
        "description": "Quiet neighborhood hotel with family rooms and convenient local transport links.",
    },
    {
        "name": "Lalitha Grand Retreat",
        "destination": "Mysuru",
        "price_per_night": 4200,
        "category": "Premium",
        "rating": 4.7,
        "area": "Siddhartha Layout",
        "description": "Premium heritage-inspired property with landscaped gardens and full-service dining.",
    },
    # --- Manali ---
    {
        "name": "Beas River Backpacker Inn",
        "destination": "Manali",
        "price_per_night": 950,
        "category": "Budget",
        "rating": 4.2,
        "area": "Old Manali",
        "description": "Cozy mountain budget stay near riverside cafes and village walking trails.",
    },
    {
        "name": "Pinecrest Cozy Stay",
        "destination": "Manali",
        "price_per_night": 1200,
        "category": "Budget",
        "rating": 4.1,
        "area": "Mall Road",
        "description": "Warm budget rooms located close to Manali bus stand and Mall Road shops.",
    },
    {
        "name": "Snowline Cedar Lodge",
        "destination": "Manali",
        "price_per_night": 2000,
        "category": "Moderate",
        "rating": 4.5,
        "area": "Vashisht Road",
        "description": "Mid-range mountain lodge with valley views and easy access to Jogini and Solang routes.",
    },
    {
        "name": "Himalayan Orchard Hotel",
        "destination": "Manali",
        "price_per_night": 2400,
        "category": "Moderate",
        "rating": 4.4,
        "area": "Log Huts Area",
        "description": "Peaceful pine-surrounded hotel offering comfortable family stays near Hadimba Temple.",
    },
    {
        "name": "Solang Alpine Resort",
        "destination": "Manali",
        "price_per_night": 4500,
        "category": "Premium",
        "rating": 4.8,
        "area": "Solang Valley Road",
        "description": "Premium mountain retreat featuring panoramic Himalayan views and heated rooms.",
    },
    # --- Bengaluru ---
    {
        "name": "Garden City Budget Inn",
        "destination": "Bengaluru",
        "price_per_night": 1000,
        "category": "Budget",
        "rating": 4.0,
        "area": "Majestic",
        "description": "Practical budget stay close to central metro, railway station, and city buses.",
    },
    {
        "name": "Indiranagar Studio Stay",
        "destination": "Bengaluru",
        "price_per_night": 2100,
        "category": "Moderate",
        "rating": 4.4,
        "area": "Indiranagar",
        "description": "Modern mid-range hotel near metro connectivity, cafes, and dining streets.",
    },
    {
        "name": "Cubbon Park Boutique Hotel",
        "destination": "Bengaluru",
        "price_per_night": 2400,
        "category": "Moderate",
        "rating": 4.5,
        "area": "MG Road",
        "description": "Well-connected stay near Commercial Street, Bangalore Palace, and central parks.",
    },
    {
        "name": "Lavelle Executive Suites",
        "destination": "Bengaluru",
        "price_per_night": 4300,
        "category": "Premium",
        "rating": 4.7,
        "area": "Lavelle Road",
        "description": "Upscale central hotel offering luxury rooms near Cubbon Park and heritage avenues.",
    },
]

CATEGORY_ORDER = {"budget": 0, "moderate": 1, "premium": 2}


def recommend_hotels(destination, budget=0, accommodation_preference="Moderate", travellers=1, days=2):
    """
    Recommend and rank demo hotels for the user's destination and preferences.

    Returns a dictionary containing:
    - hotels (list): top ranked hotel dicts (with estimated total stay cost)
    - primary_hotel (dict or None): best-matching hotel
    - status_message (str or None)
    """
    cleaned_dest = _resolve_demo_destination(destination)
    if not cleaned_dest:
        return {
            "hotels": [],
            "primary_hotel": None,
            "status_message": "Please select a destination to view hotel recommendations.",
        }

    matching = [h for h in DEMO_HOTELS if h["destination"].lower() == cleaned_dest]
    if not matching:
        return {
            "hotels": [],
            "primary_hotel": None,
            "status_message": f"No demo hotel data is currently available for '{destination}'.",
        }

    try:
        safe_travellers = max(int(float(travellers or 1)), 1)
    except (TypeError, ValueError):
        safe_travellers = 1

    try:
        safe_days = max(int(float(days or 1)), 1)
    except (TypeError, ValueError):
        safe_days = 1

    try:
        safe_budget = max(float(budget or 0), 0.0)
    except (TypeError, ValueError):
        safe_budget = 0.0

    rooms = math.ceil(safe_travellers / 2)
    nights = max(safe_days - 1, 1)

    pref_clean = str(accommodation_preference or "Moderate").strip().lower()
    if pref_clean not in CATEGORY_ORDER:
        pref_clean = "moderate"
    pref_idx = CATEGORY_ORDER[pref_clean]

    scored = []
    for hotel in matching:
        cat_idx = CATEGORY_ORDER.get(hotel["category"].lower(), 1)
        diff = abs(pref_idx - cat_idx)

        # 1. Preference match (50 points)
        if diff == 0:
            pref_score = 50
            pref_note = f"Matches your {hotel['category']} accommodation preference"
        elif diff == 1:
            pref_score = 25
            pref_note = f"Close alternative to your {accommodation_preference} preference"
        else:
            pref_score = 5
            pref_note = "Alternative price tier"

        # 2. Budget fit (35 points)
        estimated_stay_cost = int(round(hotel["price_per_night"] * rooms * nights))
        if safe_budget > 0:
            if estimated_stay_cost <= safe_budget * 0.45:
                budget_score = 35
                budget_note = "fits comfortably within your overall budget"
            elif estimated_stay_cost <= safe_budget * 0.70:
                budget_score = 22
                budget_note = "moderately fits your overall budget"
            elif estimated_stay_cost <= safe_budget:
                budget_score = 10
                budget_note = "uses most of your available budget"
            else:
                budget_score = 0
                budget_note = "exceeds your overall budget for the full stay"
        else:
            budget_score = 0
            budget_note = "budget not specified"

        # 3. Rating score (15 points)
        rating_score = round((hotel["rating"] / 5.0) * 15, 2)
        total_score = round(pref_score + budget_score + rating_score, 2)

        item = dict(hotel)
        item["rooms"] = rooms
        item["nights"] = nights
        item["estimated_stay_cost"] = estimated_stay_cost
        item["match_score"] = total_score
        item["reason"] = f"{pref_note} and {budget_note}."
        scored.append(item)

    scored.sort(key=lambda h: (-h["match_score"], h["price_per_night"], -h["rating"]))
    top_hotels = scored[:3]

    return {
        "hotels": top_hotels,
        "primary_hotel": top_hotels[0] if top_hotels else None,
        "status_message": None,
    }
