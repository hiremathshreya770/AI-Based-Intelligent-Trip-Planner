"""
Local Food & Restaurant Recommendation Service (Phase 9 - Part B).

Uses clearly labelled local development/demo restaurant data (NOT live
restaurant availability or live prices). Recommends options based on
destination, food interest, budget, and route location proximity.
"""

# Local development/demo restaurant dataset (NOT live prices or live availability)
from services.recommendation import _resolve_demo_destination

DEMO_RESTAURANTS = [
    # --- Goa ---
    {
        "name": "Baga Beachside Shack & Grill",
        "destination": "Goa",
        "cuisine": "Goan Seafood & Coastal Grill",
        "price_category": "Moderate",
        "approximate_cost": 550,
        "location": "Baga",
        "is_indoor": False,
        "description": "Casual coastal spot serving fish curry rice, grilled prawns, and local beverages.",
    },
    {
        "name": "Fontainhas Heritage Cafe",
        "destination": "Goa",
        "cuisine": "Portuguese-Goan Bakery & Meals",
        "price_category": "Budget",
        "approximate_cost": 280,
        "location": "Panaji / Fontainhas",
        "is_indoor": True,
        "description": "Cozy indoor heritage cafe known for Goan poee sandwiches, bebinca, and filter coffee.",
    },
    {
        "name": "Panjim Coastal Spice Kitchen",
        "destination": "Goa",
        "cuisine": "Authentic Goan & Konkani",
        "price_category": "Moderate",
        "approximate_cost": 450,
        "location": "Panaji",
        "is_indoor": True,
        "description": "Popular indoor family restaurant serving traditional Konkani thalis and seafood platters.",
    },
    {
        "name": "Mapusa Street Snack Corner",
        "destination": "Goa",
        "cuisine": "Goan Street Food & Snacks",
        "price_category": "Budget",
        "approximate_cost": 180,
        "location": "Anjuna / Mapusa",
        "is_indoor": True,
        "description": "Quick local eatery offering cutlet pao, samosas, and fresh tropical juices.",
    },
    # --- Mysuru ---
    {
        "name": "Vinayaka Mylari Dosa House",
        "destination": "Mysuru",
        "cuisine": "Traditional South Indian",
        "price_category": "Budget",
        "approximate_cost": 150,
        "location": "Nazarbad",
        "is_indoor": True,
        "description": "Classic Mysuru eatery famous for soft butter-topped Mysore masala dosas and coffee.",
    },
    {
        "name": "Devaraja Heritage Sweet & Chat Corner",
        "destination": "Mysuru",
        "cuisine": "Mysore Pak & Local Street Snacks",
        "price_category": "Budget",
        "approximate_cost": 120,
        "location": "Devaraja Market",
        "is_indoor": True,
        "description": "Local food stop near Devaraja Market serving fresh Mysore Pak and South Indian snacks.",
    },
    {
        "name": "Palace Courtyard Thali Dining",
        "destination": "Mysuru",
        "cuisine": "Karnataka Vegetarian Thali",
        "price_category": "Moderate",
        "approximate_cost": 380,
        "location": "Near Mysore Palace",
        "is_indoor": True,
        "description": "Traditional indoor dining hall serving full Karnataka meals and regional sweets.",
    },
    {
        "name": "Chamundi View Bistro",
        "destination": "Mysuru",
        "cuisine": "South & North Indian",
        "price_category": "Moderate",
        "approximate_cost": 550,
        "location": "Jayalakshmipuram",
        "is_indoor": True,
        "description": "Comfortable indoor bistro offering regional curries, fresh breads, and desserts.",
    },
    # --- Manali ---
    {
        "name": "Himachali Dham Kitchen",
        "destination": "Manali",
        "cuisine": "Authentic Himachali & Tibetan",
        "price_category": "Budget",
        "approximate_cost": 250,
        "location": "Mall Road",
        "is_indoor": True,
        "description": "Warm indoor restaurant serving traditional Himachali siddu, rajma chawal, and soups.",
    },
    {
        "name": "Old Manali Riverbank Cafe",
        "destination": "Manali",
        "cuisine": "Cafe, Bakery & Mountain Fare",
        "price_category": "Moderate",
        "approximate_cost": 500,
        "location": "Old Manali",
        "is_indoor": True,
        "description": "Relaxed indoor-seating cafe known for fresh trout, hot chocolate, and wood-fired snacks.",
    },
    {
        "name": "Vashisht Hot-Spring Tea & Momos",
        "destination": "Manali",
        "cuisine": "Tibetan Momos & Thukpa",
        "price_category": "Budget",
        "approximate_cost": 180,
        "location": "Vashisht / Jogini Route",
        "is_indoor": True,
        "description": "Cozy mountain food stall near Jogini trail offering steaming momos and noodle soup.",
    },
    {
        "name": "Cedar Grove Mountain Grill",
        "destination": "Manali",
        "cuisine": "North Indian & Pahadi Grill",
        "price_category": "Premium",
        "approximate_cost": 950,
        "location": "Log Huts / Hadimba Area",
        "is_indoor": True,
        "description": "Heated indoor dining lodge serving North Indian specialties and local mountain platters.",
    },
    # --- Bengaluru ---
    {
        "name": "Mavalli Heritage Tiffin Room",
        "destination": "Bengaluru",
        "cuisine": "South Indian Tiffin & Filter Coffee",
        "price_category": "Budget",
        "approximate_cost": 180,
        "location": "Lalbagh Area",
        "is_indoor": True,
        "description": "Iconic indoor tiffin hall near Lalbagh serving crispy dosas, idlis, and filter coffee.",
    },
    {
        "name": "VV Puram Traditional Food Lane",
        "destination": "Bengaluru",
        "cuisine": "Karnataka Street Food & Sweets",
        "price_category": "Budget",
        "approximate_cost": 220,
        "location": "VV Puram",
        "is_indoor": False,
        "description": "Evening food street offering holige, akki rotti, chaats, and traditional sweets.",
    },
    {
        "name": "Indiranagar Craft Kitchen",
        "destination": "Bengaluru",
        "cuisine": "Modern South Indian & Asian",
        "price_category": "Moderate",
        "approximate_cost": 650,
        "location": "Indiranagar",
        "is_indoor": True,
        "description": "Lively indoor restaurant offering regional small plates, bowls, and desserts.",
    },
    {
        "name": "Lavelle Courtyard Dining",
        "destination": "Bengaluru",
        "cuisine": "Regional Fine Dining",
        "price_category": "Premium",
        "approximate_cost": 1100,
        "location": "Lavelle Road / MG Road",
        "is_indoor": True,
        "description": "Upscale indoor dining venue near Bangalore Palace and central shopping districts.",
    },
]


def _location_matches(restaurant_location, route_locations):
    """Check if any keyword from restaurant_location matches route place names/locations."""
    if not route_locations:
        return False
    tokens = [
        tok.strip().lower()
        for part in restaurant_location.split("/")
        for tok in part.split()
        if len(tok.strip()) >= 4
    ]
    combined_route = " ".join(str(loc).lower() for loc in route_locations)
    return any(tok in combined_route for tok in tokens)


def recommend_food(
    destination,
    interests=None,
    budget=0,
    travellers=1,
    days=1,
    route_locations=None,
    prefer_indoor=False,
):
    """
    Recommend local restaurants and food experiences based on destination,
    food interest, budget, weather preference, and nearby route locations.
    """
    cleaned_dest = _resolve_demo_destination(destination)
    if not cleaned_dest:
        return {
            "restaurants": [],
            "status_message": "Please select a destination to view food recommendations.",
        }

    matching = [r for r in DEMO_RESTAURANTS if r["destination"].lower() == cleaned_dest]
    if not matching:
        return {
            "restaurants": [],
            "status_message": f"No demo food data is currently available for '{destination}'.",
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

    # Target per-meal group budget heuristic (roughly 25% of total budget split across 2 meals/day)
    meal_budget = (safe_budget * 0.25) / max(safe_days * 2, 1) if safe_budget > 0 else 0.0
    has_food_interest = any("food" in str(item).lower() for item in (interests or []))

    scored = []
    for place in matching:
        group_meal_cost = place["approximate_cost"] * safe_travellers

        # 1. Budget suitability (45 points)
        if meal_budget > 0:
            if group_meal_cost <= meal_budget:
                budget_score = 45
                budget_note = "fits comfortably within your meal budget"
            elif group_meal_cost <= meal_budget * 1.6:
                budget_score = 28
                budget_note = "moderately fits your budget"
            else:
                budget_score = 10
                budget_note = "is on the pricier side for your target budget"
        else:
            budget_score = 15 if place["price_category"] == "Budget" else 5
            budget_note = "demo price estimate"

        # 2. Food interest relevance (30 points)
        if has_food_interest:
            interest_score = 30
            interest_note = "Matches your Food interest"
        else:
            interest_score = 15
            interest_note = "Recommended local dining option"

        # 3. Location proximity to recommended attractions (25 points)
        loc_match = _location_matches(place["location"], route_locations)
        location_score = 25 if loc_match else 5

        # 4. Indoor preference boost during rainy/storm weather (10 bonus points)
        weather_bonus = 10 if (prefer_indoor and place.get("is_indoor", True)) else 0

        total_score = budget_score + interest_score + location_score + weather_bonus

        item = dict(place)
        item["group_cost"] = int(round(group_meal_cost))
        item["score"] = total_score
        item["nearby_match"] = loc_match
        item["reason"] = f"{interest_note} and {budget_note}."
        scored.append(item)

    scored.sort(key=lambda r: (-r["score"], r["approximate_cost"], r["name"]))

    return {
        "restaurants": scored,
        "status_message": None,
    }
