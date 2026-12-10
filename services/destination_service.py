"""
Real Destination Explorer & Rich POI Service.

Fetches destination-specific attractions, famous places, local experiences,
hotels, food places/restaurants, and things to do for ANY selected destination
without fabricating live prices, ratings, or availability.

Data sources (graceful layered pipeline):
1. Google Places API (New v1) when GOOGLE_PLACES_API_KEY or GOOGLE_MAPS_API_KEY is set.
2. Wikipedia API (geosearch, tourism pages, Wikimedia Commons images, summaries).
3. Wikivoyage API (structured See/Do/Eat/Buy/Sleep listings & regional cuisine notes).
4. OpenStreetMap Photon bounding-box POI API (hotels, resorts, homestays, hostels,
   restaurants, cafes, markets, museums, waterfalls, parks).
5. Project demo datasets (Goa, Mysuru, Manali, Bengaluru) strictly marked as
   indicative demo entries when included as baseline context.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
import math
import os
import re
import time
from urllib.parse import quote, urlencode

import requests

from services.food_service import DEMO_RESTAURANTS
from services.hotel_service import DEMO_HOTELS
from services.maps_service import geocode_place, haversine_km
from services.recommendation import DEMO_ATTRACTIONS, _resolve_demo_destination
from services.weather_service import INDOOR_CATEGORIES, OUTDOOR_CATEGORIES

GOOGLE_PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
WIKIVOYAGE_API_URL = "https://en.wikivoyage.org/w/api.php"
PHOTON_API_URL = "https://photon.komoot.io/api/"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"

FAMOUS_FOOD_DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "famous_local_food.json",
)

HTTP_HEADERS = {
    "User-Agent": "AIIntelligentTripPlanner/1.0 (https://localhost; academic-project)"
}

UNAVAILABLE_TEXT = "Information currently unavailable"
CHECK_PRICE_TEXT = "Check price and availability"

_DESTINATION_CACHE = {}
_MEDIA_PROXY_CACHE = {}
_FAMOUS_FOOD_DATASET = None
DESTINATION_CACHE_TTL_SECONDS = 1800
MEDIA_PROXY_TTL_SECONDS = 21600

_DINING_PHOTO_PREFIX = "/static/images/fallbacks/dining/"
_STAY_PHOTO_PREFIX = "/static/images/fallbacks/stays/"


def _clean_wikimedia_url(raw_url):
    """Strip tracking query params from Wikimedia/Wikipedia URLs and enforce HTTPS."""
    txt = str(raw_url or "").strip()
    if not txt:
        return ""
    if txt.startswith("http://upload.wikimedia.org/") or txt.startswith("http://thumb.wikimedia.org/"):
        txt = "https://" + txt.split("://", 1)[1]
    if "upload.wikimedia.org/" in txt or "thumb.wikimedia.org/" in txt:
        return txt.split("?")[0]
    return txt


def _to_media_proxy_url(raw_url, fallback_url):
    """Route Wikimedia CDN images through the cached backend proxy to eliminate 429/CORS client failures."""
    cleaned = _clean_wikimedia_url(raw_url)
    if cleaned.startswith(("https://upload.wikimedia.org/", "https://thumb.wikimedia.org/")):
        return "/api/media-proxy?" + urlencode({"url": cleaned, "fallback": fallback_url})
    return raw_url


def fetch_cached_external_image_bytes(raw_url):
    """Fetch & cache Wikimedia Commons/Wikipedia raster thumbnails safely on the server."""
    cleaned = _clean_wikimedia_url(raw_url)
    if not cleaned.startswith(("https://upload.wikimedia.org/", "https://thumb.wikimedia.org/")):
        return None, None
    now = time.time()
    cached = _MEDIA_PROXY_CACHE.get(cleaned)
    if cached and (now - cached[0]) < MEDIA_PROXY_TTL_SECONDS:
        return cached[1], cached[2]

    for attempt in range(2):
        try:
            r = requests.get(cleaned, headers=HTTP_HEADERS, timeout=10)
            ct = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200 and r.content and ct.startswith("image/") and "svg" not in ct:
                if len(_MEDIA_PROXY_CACHE) >= 240:
                    oldest_key = next(iter(_MEDIA_PROXY_CACHE))
                    _MEDIA_PROXY_CACHE.pop(oldest_key, None)
                _MEDIA_PROXY_CACHE[cleaned] = (now, r.content, r.headers.get("Content-Type", "image/jpeg"))
                return r.content, r.headers.get("Content-Type", "image/jpeg")
            if r.status_code == 429 and attempt == 0:
                time.sleep(0.55)
                continue
            break
        except requests.RequestException:
            break
    return None, None


def _pick_dining_fallback(name="", speciality="", dishes="", cuisine="", venue_type="", city_name="", state_name="", idx=0):
    """Return a varied, dish- or category-matched 16:9 dining preview image + honest label."""
    name_low = str(name or "").lower()
    meta_low = f"{speciality} {dishes} {cuisine}".lower()
    blob = f"{name_low} {meta_low}".strip()
    city_low = f"{city_name} {state_name}".lower()

    dish_rules = [
        (("vada pav", "vadapav", "batata vada"), "vada_pav.jpg", "Dish Preview · Vada Pav"),
        (("pav bhaji",), "pav_bhaji.jpg", "Dish Preview · Pav Bhaji"),
        (("misal",), "misal_pav.jpg", "Dish Preview · Misal Pav"),
        (("sandwich",), "sandwich.jpg", "Dish Preview · Street Sandwich"),
        (("dhokla", "khaman", "locho"), "dhokla.jpg", "Dish Preview · Dhokla"),
        (("khandvi",), "khandvi.jpg", "Dish Preview · Khandvi"),
        (("thepla",), "thepla.jpg", "Dish Preview · Thepla"),
        (("fafda", "jalebi", "farsan"), "fafda.jpg", "Dish Preview · Gujarati Farsan"),
        (("gujarati",), "gujarati_thali.jpg", "Dish Preview · Gujarati Thali"),
        (("mysore masala", "masala dosa", "dosa", "udupi", "darshini"), "masala_dosa.jpg", "Dish Preview · Masala Dosa"),
        (("bisi bele",), "bisi_bele_bath.jpg", "Dish Preview · Bisi Bele Bath"),
        (("idli", "thatte"), "idli_sambar.jpg", "Dish Preview · Idli Sambar"),
        (("maddur",), "maddur_vada.jpg", "Dish Preview · Maddur Vada"),
        (("medu vada", "vada"), "medu_vada.jpg", "Dish Preview · Medu Vada"),
        (("filter coffee", "kaapi"), "filter_coffee.jpg", "Cafe Preview · Filter Coffee"),
        (("mysore pak",), "mysore_pak.jpg", "Dish Preview · Mysore Pak"),
        (("fish curry", "seafood", "xit kodi", "konkani", "coastal", "prawn"), "goan_fish_curry.jpg", "Dish Preview · Coastal Seafood"),
        (("bebinca",), "bebinca.jpg", "Dish Preview · Bebinca"),
        (("balchao",), "prawn_balchao.jpg", "Dish Preview · Prawn Balchao"),
        (("cafreal", "xacuti"), "cafreal.jpg", "Dish Preview · Goan Cafreal"),
        (("omelette", "ross"), "ros_omelette.jpg", "Dish Preview · Ros Omelette"),
        (("chole", "bhature"), "chole_bhature.jpg", "Dish Preview · Chole Bhature"),
        (("paratha", "paranthe"), "paratha.jpg", "Dish Preview · Stuffed Paratha"),
        (("chaat", "bhalla", "pani puri", "puchka"), "aloo_chaat.jpg", "Dish Preview · Chaat"),
        (("butter chicken", "mughlai", "tandoori", "kebab", "north indian"), "butter_chicken.jpg", "Dish Preview · North Indian"),
        (("biryani", "haleem"), "hyderabadi_biryani.jpg", "Dish Preview · Biryani"),
        (("kathi", "roll"), "kathi_roll.jpg", "Dish Preview · Kathi Roll"),
        (("dal baati", "rajasthani"), "dal_baati.jpg", "Dish Preview · Dal Baati"),
        (("siddu",), "siddu.jpg", "Dish Preview · Himachali Siddu"),
        (("madra", "dham", "himachali"), "chana_madra.jpg", "Dish Preview · Himachali Dham"),
        (("thali",), "gujarati_thali.jpg" if ("gujarat" in city_low or "ahmedabad" in city_low) else "indian_thali.jpg", "Dish Preview · Regional Thali"),
    ]
    for scope in (name_low, meta_low):
        for keywords, fname, label in dish_rules:
            if any(k in scope for k in keywords):
                return _DINING_PHOTO_PREFIX + fname, label

    v_low = str(venue_type or "").lower()
    if "cafe" in v_low or any(k in blob for k in ("cafe", "coffee", "bakery", "bakkery", "cake", "pastry", "tea")):
        pool = [
            ("bakery_cafe.jpg", "Cafe Preview · Not venue photo"),
            ("filter_coffee.jpg", "Cafe Preview · Filter Coffee"),
            ("sandwich.jpg", "Cafe Preview · Light Bites"),
        ]
    elif "street" in v_low or any(k in blob for k in ("street", "stall", "fast_food", "chat", "chaat", "snack", "sweets")):
        if "goa" in city_low:
            pool = [("ros_omelette.jpg", "Local Food Preview"), ("bebinca.jpg", "Local Food Preview"), ("prawn_balchao.jpg", "Local Food Preview")]
        elif "gujarat" in city_low or "ahmedabad" in city_low:
            pool = [("dhokla.jpg", "Local Food Preview"), ("fafda.jpg", "Local Food Preview"), ("khandvi.jpg", "Local Food Preview")]
        elif "mumbai" in city_low or "maharashtra" in city_low:
            pool = [("vada_pav.jpg", "Local Food Preview"), ("pav_bhaji.jpg", "Local Food Preview"), ("misal_pav.jpg", "Local Food Preview")]
        elif "karnataka" in city_low or "bengaluru" in city_low or "mysuru" in city_low:
            pool = [("masala_dosa.jpg", "Local Food Preview"), ("idli_sambar.jpg", "Local Food Preview"), ("maddur_vada.jpg", "Local Food Preview")]
        else:
            pool = [("street_stall.jpg", "Street Food Preview"), ("aloo_chaat.jpg", "Local Food Preview"), ("chole_bhature.jpg", "Local Food Preview")]
    else:
        if "goa" in city_low:
            pool = [("goan_fish_curry.jpg", "Goan Dining Preview"), ("cafreal.jpg", "Goan Dining Preview"), ("prawn_balchao.jpg", "Goan Dining Preview"), ("bakery_cafe.jpg", "Goan Cafe Preview")]
        elif "gujarat" in city_low or "ahmedabad" in city_low:
            pool = [("gujarati_thali.jpg", "Gujarati Dining Preview"), ("dhokla.jpg", "Gujarati Snack Preview"), ("thepla.jpg", "Gujarati Kitchen Preview")]
        elif "mumbai" in city_low or "maharashtra" in city_low:
            pool = [("indian_thali.jpg", "Dining Preview"), ("pav_bhaji.jpg", "Mumbai Dining Preview"), ("vada_pav.jpg", "Mumbai Food Preview")]
        elif "karnataka" in city_low or "bengaluru" in city_low or "mysuru" in city_low:
            pool = [("tiffin_platter.jpg", "Karnataka Tiffin Preview"), ("masala_dosa.jpg", "Karnataka Dining Preview"), ("bisi_bele_bath.jpg", "Karnataka Meal Preview")]
        else:
            pool = [("indian_thali.jpg", "Dining Preview"), ("butter_chicken.jpg", "Restaurant Preview"), ("paratha.jpg", "Local Kitchen Preview")]

    choice_idx = abs(hash(name) + idx) % len(pool) if name else (idx % len(pool))
    return _DINING_PHOTO_PREFIX + pool[choice_idx][0], pool[choice_idx][1]


def _pick_stay_fallback(name="", acc_type="Mid-Range Hotels", idx=0):
    """Return a varied, accommodation-category-matched 16:9 stay preview image + honest label."""
    pools = {
        "Luxury Hotels": [
            ("luxury_1.jpg", "Stay Preview · Luxury Suite"),
            ("luxury_2.jpg", "Stay Preview · Luxury Stay"),
            ("luxury_3.jpg", "Stay Preview · Heritage Luxury"),
        ],
        "Resorts": [
            ("resort_1.jpg", "Stay Preview · Resort Pool"),
            ("resort_2.jpg", "Stay Preview · Villa Resort"),
        ],
        "Homestays": [
            ("homestay_1.jpg", "Stay Preview · Heritage Homestay"),
            ("homestay_2.jpg", "Stay Preview · Villa Homestay"),
        ],
        "Budget Hotels": [
            ("budget_2.jpg", "Stay Preview · Guesthouse Room"),
            ("budget_1.jpg", "Stay Preview · Budget Hostel"),
        ],
        "Mid-Range Hotels": [
            ("midrange_1.jpg", "Stay Preview · Boutique Room"),
            ("midrange_2.jpg", "Stay Preview · Hotel Suite"),
        ],
    }
    pool = pools.get(acc_type, pools["Mid-Range Hotels"])
    choice_idx = abs(hash(name) + idx) % len(pool) if name else (idx % len(pool))
    return _STAY_PHOTO_PREFIX + pool[choice_idx][0], pool[choice_idx][1]

# State-level destination hints so entering a state name resolves clearly to a city & prompts user
STATE_CITY_HINTS = {
    "gujarat": {
        "state": "Gujarat",
        "default_city": "Ahmedabad",
        "cities": ["Ahmedabad", "Surat", "Vadodara", "Rajkot"],
    },
    "maharashtra": {
        "state": "Maharashtra",
        "default_city": "Mumbai",
        "cities": ["Mumbai", "Pune", "Nashik", "Nagpur"],
    },
    "telangana": {
        "state": "Telangana",
        "default_city": "Hyderabad",
        "cities": ["Hyderabad", "Warangal"],
    },
    "west bengal": {
        "state": "West Bengal",
        "default_city": "Kolkata",
        "cities": ["Kolkata", "Darjeeling", "Siliguri"],
    },
    "karnataka": {
        "state": "Karnataka",
        "default_city": "Bengaluru",
        "cities": ["Bengaluru", "Mysuru", "Hampi", "Mangaluru"],
    },
    "tamil nadu": {
        "state": "Tamil Nadu",
        "default_city": "Chennai",
        "cities": ["Chennai", "Madurai", "Ooty", "Coimbatore"],
    },
    "rajasthan": {
        "state": "Rajasthan",
        "default_city": "Jaipur",
        "cities": ["Jaipur", "Udaipur", "Jodhpur", "Jaisalmer"],
    },
    "kerala": {
        "state": "Kerala",
        "default_city": "Kochi",
        "cities": ["Kochi", "Munnar", "Thiruvananthapuram", "Alappuzha"],
    },
    "himachal pradesh": {
        "state": "Himachal Pradesh",
        "default_city": "Manali",
        "cities": ["Manali", "Shimla", "Dharamshala"],
    },
}

# Canonical Wikipedia landmark articles so iconic must-visit sights always rank first
MUST_VISIT_LANDMARKS = {
    "manali": [
        ("Solang Valley", "Solang Valley", "Adventure", 32.3161, 77.15656, "High-altitude alpine valley famous for cable car views, paragliding, and snow meadows."),
        ("Hadimba Devi Temple", "Hidimba Devi Temple", "Culture", 32.24844, 77.18084, "16th-century pagoda-style wooden temple set amidst ancient deodar cedar forest."),
        ("Rohtang Pass", "Rohtang Pass", "Nature", 32.371, 77.24627, "High mountain pass on the Pir Panjal Range connecting Kullu Valley with Lahaul and Spiti."),
        ("Old Manali", "Manali, Himachal Pradesh", "Culture", 32.25516, 77.17659, "Historic quarter across Manalsu Nallah known for wooden houses, orchards, and riverside cafes."),
        ("Jogini Waterfall", "Jogini Falls", "Nature", 32.27674, 77.19055, "Multi-tiered mountain waterfall reachable by a scenic pine forest trail near Vashisht."),
        ("Atal Tunnel", "Atal Tunnel", "Landmark", 32.3642, 77.1331, "Engineering landmark highway tunnel beneath Rohtang Pass linking Manali and Lahaul Valley year-round."),
    ],
    "goa": [
        ("Baga Beach", "Baga, Goa", "Beaches", 15.55737, 73.75098, "Signature North Goa beach famed for water sports, coastal shacks, and lively evenings."),
        ("Calangute Beach", "Calangute", "Beaches", 15.5439, 73.7553, "North Goa's longest sandy stretch popular for parasailing, swimming, and boardwalk shopping."),
        ("Fort Aguada", "Fort Aguada", "History", 15.4920, 73.7737, "17th-century coastal Portuguese fort overlooking the Arabian Sea and Mandovi river mouth."),
        ("Basilica of Bom Jesus", "Basilica of Bom Jesus", "History", 15.5007, 73.9117, "UNESCO World Heritage Baroque church in Old Goa dating back to 1605."),
        ("Dudhsagar Falls", "Dudhsagar Falls", "Nature", 15.3144, 74.3143, "Four-tiered 310-metre waterfall on the Mandovi River along the Bhagwan Mahaveer Sanctuary."),
        ("Anjuna Beach", "Anjuna", "Beaches", 15.5736, 73.7410, "Rocky cove coastline known for dramatic sunsets, cliff cafes, and historic Wednesday Flea Market."),
    ],
    "bengaluru": [
        ("Lalbagh Botanical Garden", "Lalbagh", "Nature", 12.9507, 77.5848, "Historic 240-acre botanical garden housing rare tropical flora and a 19th-century Glass House."),
        ("Bangalore Palace", "Bangalore Palace", "History", 12.9986, 77.59201, "19th-century Tudor Revival royal palace inspired by Windsor Castle with landscaped grounds."),
        ("Cubbon Park", "Cubbon Park", "Nature", 12.9764, 77.5929, "Sprawling urban green sanctuary anchoring central Bengaluru beside heritage civic buildings."),
        ("ISKCON Temple Bengaluru", "ISKCON Temple Bangalore", "Culture", 13.0098, 77.5511, "Prominent hilltop Vaishnava temple and cultural complex overlooking Rajajinagar."),
        ("Vidhana Soudha", "Vidhana Soudha", "History", 12.9797, 77.5907, "Neo-Dravidian granite legislative landmark facing Cubbon Park."),
        ("Bannerghatta Biological Park", "Bannerghatta National Park", "Nature", 12.8009, 77.5775, "Lush forested wildlife reserve and safari park on Bengaluru's southern edge."),
    ],
    "mysuru": [
        ("Mysore Palace", "Mysore Palace", "History", 12.30522, 76.65538, "Grand Indo-Saracenic royal palace of the Wadiyar dynasty illuminated each Sunday evening."),
        ("Chamundi Hill", "Chamundi Hills", "Culture", 12.2724, 76.67039, "Sacred hilltop overlooking Mysuru city, home to Chamundeshwari Temple and historic stone steps."),
        ("Brindavan Gardens", "Brindavan Gardens", "Nature", 12.4217, 76.5728, "Symmetric terraced botanical gardens beside Krishnaraja Sagar Dam with musical fountains."),
        ("Mysuru Zoo", "Mysore Zoo", "Nature", 12.3022, 76.6639, "Historic 1892 zoological park renowned for spacious naturalized habitats near the city center."),
        ("Jaganmohan Palace Art Gallery", "Jaganmohan Palace", "Culture", 12.30681, 76.65094, "19th-century palace museum displaying classic Raja Ravi Varma works and royal artifacts."),
        ("Devaraja Market", "Devaraja Market", "Shopping", 12.31102, 76.65202, "Vibrant heritage market famous for flowers, sandalwood incense, kumkum pyramids, and silk."),
    ],
}

# Wikivoyage parent/sub-page mapping for large cities/regions where listings split across districts
WIKIVOYAGE_PAGE_MAP = {
    "goa": ["Panaji", "Calangute", "Anjuna", "South Goa"],
    "panaji": ["Panaji", "Calangute", "Anjuna"],
    "bengaluru": ["Bengaluru/East", "Bengaluru/South", "Bengaluru/North"],
    "bangalore": ["Bengaluru/East", "Bengaluru/South", "Bengaluru/North"],
    "manali": ["Manali"],
    "mysuru": ["Mysore"],
    "mysore": ["Mysore"],
    "jaipur": ["Jaipur"],
    "mumbai": ["Mumbai/Fort", "Mumbai/South", "Mumbai/Western Suburbs"],
    "ahmedabad": ["Ahmedabad/Central Zone", "Ahmedabad/West Zone", "Ahmedabad"],
    "hyderabad": ["Hyderabad/Central", "Hyderabad/Old City", "Hyderabad"],
    "kolkata": ["Kolkata/Esplanade", "Kolkata/South", "Kolkata/BBD Bagh"],
    "chennai": ["Chennai/Central", "Chennai/South", "Chennai"],
    "delhi": ["Delhi/Old Delhi", "Delhi/South", "Delhi"],
    "new delhi": ["Delhi/South", "Delhi/Old Delhi", "Delhi"],
    "kochi": ["Kochi"],
    "munnar": ["Munnar"],
    "udaipur": ["Udaipur"],
    "shimla": ["Shimla"],
    "ooty": ["Ooty"],
    "darjeeling": ["Darjeeling"],
    "varanasi": ["Varanasi"],
    "rishikesh": ["Rishikesh"],
    "pondicherry": ["Pondicherry"],
    "puducherry": ["Pondicherry"],
}

# Category fallback SVGs stored reliably in static/images/categories/
CATEGORY_IMAGE_MAP = {
    "beach": "/static/images/categories/beach.svg",
    "beaches": "/static/images/categories/beach.svg",
    "nature": "/static/images/categories/mountain.svg",
    "mountain": "/static/images/categories/mountain.svg",
    "hill station": "/static/images/categories/mountain.svg",
    "waterfall": "/static/images/categories/mountain.svg",
    "lake": "/static/images/categories/mountain.svg",
    "history": "/static/images/categories/heritage.svg",
    "historical": "/static/images/categories/heritage.svg",
    "heritage": "/static/images/categories/heritage.svg",
    "landmark": "/static/images/categories/heritage.svg",
    "museum": "/static/images/categories/heritage.svg",
    "culture": "/static/images/categories/temple.svg",
    "temple": "/static/images/categories/temple.svg",
    "spiritual": "/static/images/categories/temple.svg",
    "shopping": "/static/images/categories/shopping.svg",
    "market": "/static/images/categories/shopping.svg",
    "food": "/static/images/categories/food.svg",
    "dining": "/static/images/categories/food.svg",
    "adventure": "/static/images/categories/adventure.svg",
    "nightlife": "/static/images/categories/adventure.svg",
    "hotel": "/static/images/categories/hotel.svg",
    "resort": "/static/images/categories/hotel.svg",
    "homestay": "/static/images/categories/hotel.svg",
    "hostel": "/static/images/categories/hotel.svg",
}

NOISY_TITLE_TERMS = (
    "constituency",
    "lok sabha",
    "vidhan sabha",
    "municipal",
    "tehsil",
    "taluka",
    "subdivision",
    "census",
    "school",
    "college",
    "university",
    "institute of",
    "medical",
    "hospital",
    "ward ",
    "election",
    "railway station",
    "junction",
    "bus stand",
    "list of ",
    "tourism in ",
    "demographics",
    "airport",
)

GENERIC_OSM_NAMES = {
    "hotel",
    "resort",
    "hostel",
    "guest house",
    "guesthouse",
    "restaurant",
    "cafe",
    "café",
    "temple",
    "church",
    "mosque",
    "park",
    "market",
    "waterfall",
    "beach",
    "museum",
    "bakery",
    "mall",
}


def clear_destination_caches():
    """Clear cached live API destination responses (useful for isolated tests)."""
    _DESTINATION_CACHE.clear()


def _get_famous_food_dataset():
    """Load verified local dish guide from data/famous_local_food.json once cleanly."""
    global _FAMOUS_FOOD_DATASET
    if _FAMOUS_FOOD_DATASET is not None:
        return _FAMOUS_FOOD_DATASET
    try:
        with open(FAMOUS_FOOD_DATA_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        _FAMOUS_FOOD_DATASET = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        _FAMOUS_FOOD_DATASET = {}
    return _FAMOUS_FOOD_DATASET


def _resolve_famous_food_dishes(city_name, state_name, restaurants_list=None, fetch_images=True):
    """
    Resolve destination-specific famous local dishes (never shows the same dish list
    for unrelated destinations) and attach Wikimedia dish images when available.
    """
    dataset = _get_famous_food_dataset()
    c_key = " ".join(str(city_name or "").split()).strip().lower()
    s_key = " ".join(str(state_name or "").split()).strip().lower()
    alias_key = _resolve_demo_destination(city_name)

    matched_entry = None
    match_scope = "Local Speciality"
    if c_key in dataset:
        matched_entry = dataset[c_key]
    elif alias_key in dataset:
        matched_entry = dataset[alias_key]
    elif s_key:
        for val in dataset.values():
            if str(val.get("state") or "").strip().lower() == s_key:
                matched_entry = val
                match_scope = "Regional Speciality"
                break

    if not matched_entry:
        return []

    raw_dishes = matched_entry.get("dishes") or []
    wiki_titles = [d.get("wiki_title") for d in raw_dishes if d.get("wiki_title")]
    img_map = _enrich_items_with_wikipedia_images(wiki_titles) if (fetch_images and wiki_titles) else {}

    city_region_label = (
        matched_entry.get("display_name")
        or (f"{city_name}, {state_name}".strip(", ") if state_name else city_name)
    )

    dishes_out = []
    for d_idx, dish in enumerate(raw_dishes):
        wtitle = str(dish.get("wiki_title") or "").strip().lower()
        img_entry = img_map.get(wtitle) or {}
        fallback_img, _ = _pick_dining_fallback(
            name=dish["name"],
            speciality=dish["name"],
            city_name=city_name,
            state_name=state_name,
            idx=d_idx,
        )
        img_raw = img_entry.get("image_url")
        img = _to_media_proxy_url(img_raw, fallback_img) if img_raw else fallback_img
        where_txt = dish.get("where_to_try") or f"Local eateries in {city_name}"
        matching_spots = []
        if restaurants_list:
            terms_lower = [t.lower() for t in (dish.get("search_terms") or [dish["name"]]) if len(t) >= 3]
            for r in restaurants_list:
                r_blob = f"{r.get('name', '')} {r.get('food_speciality', '')} {r.get('famous_dishes', '')}".lower()
                if r.get("food_speciality") == dish["name"] or any(tl in r_blob for tl in terms_lower):
                    matching_spots.append(r["name"])
            if not matching_spots:
                matching_spots = [r["name"] for r in restaurants_list if r.get("name")][:2]
        if matching_spots:
            where_txt = f"{where_txt} (Try nearby: {', '.join(list(dict.fromkeys(matching_spots))[:3])})"
        dishes_out.append({
            "name": dish["name"],
            "image_url": img,
            "fallback_image": fallback_img,
            "has_verified_photo": bool(img_raw),
            "short_description": dish.get("short_description", ""),
            "city_region_label": city_region_label,
            "why_famous": dish.get("why_famous", ""),
            "approx_price": dish.get("approx_price") or "Check local vendor menu",
            "main_ingredients": dish.get("main_ingredients") or UNAVAILABLE_TEXT,
            "category": dish.get("category", "Local Speciality"),
            "speciality_type": dish.get("speciality_type") or match_scope,
            "diet_type": dish.get("diet_type", "Check venue"),
            "search_terms": dish.get("search_terms") or [dish["name"]],
            "where_to_try": where_txt,
        })
    return dishes_out


def _infer_dish_speciality(shop_name, extra_text, dish_specs):
    """Identify which signature local food matches an eatery, or describe its cuisine speciality."""
    blob = f"{shop_name} {extra_text}".lower()
    for dish in (dish_specs or []):
        dish_name = dish.get("name", "")
        dish_terms = [t.lower() for t in (dish.get("search_terms") or []) if len(t) >= 3]
        main_word = dish_name.split("(")[0].strip().lower()
        if main_word and len(main_word) >= 4:
            dish_terms.append(main_word)
        for dt in dish_terms:
            if dt in blob:
                return dish_name
    return ""


def _search_nominatim_dish_shops(city_name, dish_specs, city_lat, city_lon, max_dishes=3):
    """
    Search OpenStreetMap Nominatim for real existing local shops/eateries serving the
    destination's famous traditional dishes when Google Places API key is not configured.
    Respects rate limits with sequential throttled calls & stops immediately when offline.
    """
    if not dish_specs or city_lat is None or city_lon is None:
        return []

    valid_classes = {"amenity", "shop", "tourism"}
    valid_food_types = {
        "restaurant",
        "fast_food",
        "cafe",
        "bakery",
        "confectionery",
        "ice_cream",
        "food_court",
        "sweets",
        "snacks",
        "beverages",
        "tea",
        "coffee",
        "deli",
        "pastry",
    }

    collected = []
    seen_shop_keys = set()
    queries_executed = 0

    for dish in dish_specs[:max_dishes]:
        terms = [t.strip() for t in (dish.get("search_terms") or [dish["name"]]) if t and t.strip()]
        if not terms:
            continue

        dish_found = False
        for term in terms[:2]:
            if queries_executed > 0:
                time.sleep(0.45)
            queries_executed += 1
            try:
                resp = requests.get(
                    NOMINATIM_SEARCH_URL,
                    params={
                        "q": f"{term} {city_name} India",
                        "format": "jsonv2",
                        "addressdetails": 1,
                        "extratags": 1,
                        "countrycodes": "in",
                        "limit": 5,
                    },
                    headers=HTTP_HEADERS,
                    timeout=8,
                )
            except requests.RequestException:
                return collected

            if resp.status_code != 200:
                continue
            try:
                rows = resp.json()
            except ValueError:
                continue
            if not isinstance(rows, list):
                continue

            for row in rows:
                if not isinstance(row, dict):
                    continue
                cls = (row.get("class") or "").lower()
                ptype = (row.get("type") or "").lower()
                if cls and cls not in valid_classes:
                    continue
                if ptype and ptype not in valid_food_types and cls != "shop":
                    continue
                try:
                    rlat = float(row.get("lat"))
                    rlon = float(row.get("lon"))
                except (TypeError, ValueError):
                    continue
                if haversine_km(float(city_lat), float(city_lon), rlat, rlon) > 45.0:
                    continue

                addr_obj = row.get("address") or {}
                raw_name = (
                    (row.get("name") or "").strip()
                    or (row.get("display_name") or "").split(",")[0].strip()
                )
                if not raw_name or _is_noisy_title(raw_name):
                    continue
                skey = re.sub(r"[^a-z0-9]", "", raw_name.lower())
                if not skey or skey in seen_shop_keys:
                    continue

                area_parts = [
                    addr_obj.get("neighbourhood") or addr_obj.get("suburb") or addr_obj.get("city_district"),
                    addr_obj.get("city") or addr_obj.get("town") or city_name,
                ]
                area_clean = ", ".join(str(x).strip() for x in area_parts if x and str(x).strip())
                addr_parts = [
                    addr_obj.get("house_number"),
                    addr_obj.get("road"),
                    addr_obj.get("neighbourhood") or addr_obj.get("suburb") or addr_obj.get("city_district"),
                    addr_obj.get("city") or addr_obj.get("town") or city_name,
                    addr_obj.get("state"),
                ]
                full_addr = ", ".join(str(x).strip() for x in addr_parts if x and str(x).strip())
                if not full_addr:
                    full_addr = row.get("display_name") or city_name

                extra = row.get("extratags") or {}
                cuisine_raw = (extra.get("cuisine") or "").replace(";", ", ").replace("_", " ").strip()
                cuisine_txt = cuisine_raw.title() if cuisine_raw else dish.get("category", "Local Speciality")
                v_type = (
                    "Cafe"
                    if ptype in ("cafe", "bakery", "coffee", "tea", "ice_cream")
                    else ("Street Food & Snacks" if ptype in ("fast_food", "food_court", "confectionery", "sweets", "snacks") else "Restaurant")
                )
                diet_osm = (extra.get("diet:vegetarian") or "").lower()
                is_veg = False
                if diet_osm in ("only", "yes"):
                    veg_txt = "Vegetarian options / Pure Veg (OSM)"
                    is_veg = True
                elif "veg" in raw_name.lower() or "bhavan" in raw_name.lower() or "farsan" in raw_name.lower() or "sweets" in raw_name.lower():
                    veg_txt = f"Vegetarian-friendly ({dish.get('diet_type', 'Vegetarian')})"
                    is_veg = True
                else:
                    veg_txt = f"Speciality dish: {dish.get('diet_type', 'Check shop menu')}"
                    is_veg = str(dish.get("diet_type") or "").lower() == "vegetarian" and not any(
                        nv in f"{raw_name} {cuisine_raw}".lower() for nv in ("chicken", "mutton", "fish", "seafood", "kebab", "meat", "biryani")
                    )

                seen_shop_keys.add(skey)
                collected.append({
                    "name": raw_name,
                    "food_speciality": dish["name"],
                    "area": area_clean or city_name,
                    "location": full_addr,
                    "lat": round(rlat, 5),
                    "lon": round(rlon, 5),
                    "cuisine": cuisine_txt,
                    "famous_dishes": f"Famous for {dish['name']}" + (f" · OpenStreetMap tag: {cuisine_raw}" if cuisine_raw else ""),
                    "price_range": CHECK_PRICE_TEXT,
                    "rating": "Check customer reviews on Google Maps",
                    "vegetarian_options": veg_txt,
                    "is_veg_friendly": is_veg,
                    "venue_type": v_type,
                    "image_url": _fallback_image_for("food"),
                    "fallback_image": _fallback_image_for("food"),
                    "has_verified_photo": False,
                    "photo_credit": "Food Category Fallback",
                    "is_curated_example": False,
                    "google_maps_url": _build_gmaps_place_url(raw_name, city_name, rlat, rlon),
                    "is_indoor": v_type != "Street Food & Snacks",
                    "source": "OpenStreetMap Nominatim",
                    "_osm_image_url": (extra.get("image") or "").strip(),
                    "_wiki_file_title": (extra.get("wikimedia_commons") or "").strip(),
                    "_wiki_page_title": (extra.get("wikipedia") or "").strip(),
                    "_wikidata_qid": (extra.get("wikidata") or "").strip(),
                })
                dish_found = True

            if dish_found:
                break

    return collected


def _get_places_api_key():
    """Return configured Google Places / Maps key (server-side only)."""
    return (
        os.getenv("GOOGLE_PLACES_API_KEY")
        or os.getenv("GOOGLE_MAPS_API_KEY")
        or ""
    ).strip()


def _fallback_image_for(category_or_type):
    """Return guaranteed-loading static category SVG URL."""
    cleaned = str(category_or_type or "").strip().lower()
    for key, img_path in CATEGORY_IMAGE_MAP.items():
        if key in cleaned:
            return img_path
    return "/static/images/categories/attraction.svg"


def _clean_wiki_text(raw):
    """Strip MediaWiki templates, links, bold/italic quotes, and HTML comments cleanly."""
    if not raw:
        return ""
    txt = str(raw)
    txt = re.sub(r"<!--.*?-->", " ", txt, flags=re.S)
    txt = re.sub(r"<ref[^>]*>.*?</ref>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    # Replace [[page|label]] -> label and [[page]] -> page
    txt = re.sub(r"\[\[[^|\]]*\|([^\]]+)\]\]", r"\1", txt)
    txt = re.sub(r"\[\[([^\]]+)\]\]", r"\1", txt)
    # Replace external links [http... label] -> label
    txt = re.sub(r"\[https?://[^\s\]]+\s+([^\]]+)\]", r"\1", txt)
    txt = re.sub(r"\[https?://[^\s\]]+\]", "", txt)
    txt = re.sub(r"'{2,3}", "", txt)
    txt = " ".join(txt.split()).strip()
    return txt


def _build_gmaps_place_url(name, city="", lat=None, lon=None):
    """Build legitimate Google Maps location search URL (using exact coords when known)."""
    if lat is not None and lon is not None:
        return "https://www.google.com/maps/search/?" + urlencode({
            "api": "1",
            "query": f"{lat},{lon}",
        })
    q = f"{name}, {city}, India".strip(", ")
    return "https://www.google.com/maps/search/?" + urlencode({"api": "1", "query": q})


def _build_gmaps_dir_url(origin_name, dest_name, dest_lat=None, dest_lon=None, origin_lat=None, origin_lon=None):
    """Build legitimate Google Maps directions link."""
    params = {"api": "1"}
    if origin_lat is not None and origin_lon is not None:
        params["origin"] = f"{origin_lat},{origin_lon}"
    elif origin_name:
        params["origin"] = origin_name
    if dest_lat is not None and dest_lon is not None:
        params["destination"] = f"{dest_lat},{dest_lon}"
    else:
        params["destination"] = dest_name
    params["travelmode"] = "driving"
    return "https://www.google.com/maps/dir/?" + urlencode(params)


def build_hotel_booking_url(hotel_name, destination, start_date=None, end_date=None, travellers=1, official_website=None):
    """
    Build a legitimate external booking link (official hotel website if known, otherwise
    Booking.com / Google Travel Hotels pre-filled with destination & travel dates).
    Never invents prices or simulates a booking.
    """
    site = (official_website or "").strip()
    if site.startswith(("http://", "https://")):
        return site

    query = f"{hotel_name}, {destination}".strip(", ")
    params = {"ss": query}
    if start_date:
        params["checkin"] = str(start_date).strip()
    if end_date:
        params["checkout"] = str(end_date).strip()
    try:
        adults = max(int(travellers or 1), 1)
    except (TypeError, ValueError):
        adults = 1
    params["group_adults"] = str(adults)
    return "https://www.booking.com/searchresults.html?" + urlencode(params)


def _google_hotels_search_url(hotel_name, destination):
    """Secondary legitimate hotel lookup via Google Travel Hotels."""
    return "https://www.google.com/travel/hotels?" + urlencode({"q": f"{hotel_name} {destination}".strip()})


def _is_noisy_title(title):
    """Filter non-tourist administrative or educational entries."""
    low = str(title or "").strip().lower()
    if not low or len(low) < 3:
        return True
    if low in GENERIC_OSM_NAMES:
        return True
    if any(term in low for term in NOISY_TITLE_TERMS):
        return True
    return False


def _infer_famous_type(name, description="", raw_type=""):
    """Classify a sight cleanly into user-facing attraction/famous-place category tags."""
    blob = f"{name} {description} {raw_type}".lower()
    if any(k in blob for k in ("waterfall", "falls", "cascade")):
        return "Lake & Waterfall", "Nature"
    if any(k in blob for k in ("lake", "dam", "reservoir", "river")):
        return "Lake & Waterfront", "Nature"
    if any(k in blob for k in ("beach", "coast", "bay", "island", "cove")):
        return "Beach", "Beaches"
    if any(k in blob for k in ("temple", "church", "basilica", "mosque", "shrine", "monastery", "cathedral", "gurudwara")):
        return "Temple & Monument", "Culture"
    if any(k in blob for k in ("museum", "gallery", "art ", "planetarium", "heritage centre")):
        return "Museum", "Culture"
    if any(k in blob for k in ("palace", "fort", "ruins", "memorial", "heritage", "historic", "vidhana", "monument")):
        return "Historical Place", "History"
    if any(k in blob for k in ("market", "bazaar", "bazar", "mall", "street", "shopping", "souvenir")):
        return "Shopping Street & Market", "Shopping"
    if any(k in blob for k in ("pass", "peak", "hill", "valley", "sanctuary", "national park", "botanical", "garden", "park", "viewpoint")):
        return "Hill & Nature Spot", "Nature"
    if any(k in blob for k in ("paragliding", "rafting", "trek", "water sport", "amusement", "theme park", "adventure", "zip")):
        return "Outdoor Adventure", "Adventure"
    if any(k in blob for k in ("cafe", "food", "restaurant", "cuisine", "tiffin", "bakery", "shack")):
        return "Culinary Hub", "Food"
    return "Famous Landmark", "Culture"


def _default_best_time(category, destination=""):
    """Return sensible best time of day / season advice (explicitly marked advisory)."""
    cat = str(category or "").lower()
    if any(k in cat for k in ("beach", "lake", "waterfall", "hill", "nature", "adventure")):
        return "Early morning or late afternoon (clear daylight)"
    if any(k in cat for k in ("market", "shopping", "food", "nightlife")):
        return "Late afternoon to evening"
    if any(k in cat for k in ("museum", "palace", "temple", "history", "culture")):
        return "Morning to afternoon hours"
    return "Daytime visiting hours"


def _weather_note_for_item(category, weather_result):
    """Apply existing Open-Meteo weather context transparently to attractions & activities."""
    if not weather_result or not weather_result.get("available"):
        return "Neutral", "Check live forecast before heading out."
    suggestions = weather_result.get("suggestions") or {}
    wcat = suggestions.get("weather_category", "clear")
    is_outdoor = (
        str(category or "").strip().lower() in OUTDOOR_CATEGORIES
        or any(k in str(category or "").lower() for k in ("beach", "hill", "nature", "waterfall", "lake", "adventure", "outdoor", "viewpoint"))
    )
    if wcat in ("rainy", "storm"):
        if is_outdoor:
            return "Caution", f"Outdoor spot — check rain forecast ({weather_result['weather'].get('description', 'rain')}) before visiting."
        return "Recommended", "Indoor-friendly choice suitable even during rainy weather."
    if wcat == "very_hot":
        if is_outdoor:
            return "Timing Advisory", "High heat forecast — prefer early morning or post-4:30 PM visits."
        return "Recommended", "Good indoor relief during hot afternoon hours."
    if wcat in ("clear", "cloudy") and is_outdoor:
        return "Ideal Today", "Well-suited for current outdoor sightseeing weather."
    return "Suitable", "Comfortable for planned sightseeing."


# ============================================================
# 1. GOOGLE PLACES API (NEW v1) CONNECTOR (WHEN API KEY SET)
# ============================================================

def _search_google_places(text_query, lat=None, lon=None, max_results=8):
    """Call Google Places API (New v1) Text Search server-side when API key is configured."""
    api_key = _get_places_api_key()
    if not api_key:
        return []

    payload = {
        "textQuery": text_query,
        "pageSize": min(max(int(max_results), 1), 15),
        "languageCode": "en",
    }
    if lat is not None and lon is not None:
        payload["locationBias"] = {
            "circle": {
                "center": {"latitude": float(lat), "longitude": float(lon)},
                "radius": 25000.0,
            }
        }

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": (
            "places.displayName,places.formattedAddress,places.location,"
            "places.rating,places.userRatingCount,places.regularOpeningHours,"
            "places.priceLevel,places.editorialSummary,places.primaryTypeDisplayName,"
            "places.types,places.googleMapsUri,places.websiteUri,places.photos"
        ),
    }
    try:
        resp = requests.post(GOOGLE_PLACES_SEARCH_URL, json=payload, headers=headers, timeout=10)
        if resp.status_code != 200:
            return []
        return resp.json().get("places") or []
    except (requests.RequestException, ValueError):
        return []


def _format_google_price_level(price_level):
    """Map Google Places priceLevel enum honestly without inventing rupee numbers."""
    mapping = {
        "PRICE_LEVEL_FREE": "Free entry",
        "PRICE_LEVEL_INEXPENSIVE": "Budget-friendly ($)",
        "PRICE_LEVEL_MODERATE": "Moderate ($$)",
        "PRICE_LEVEL_EXPENSIVE": "Upscale ($$$)",
        "PRICE_LEVEL_VERY_EXPENSIVE": "Luxury ($$$$)",
    }
    return mapping.get(str(price_level or "").strip(), UNAVAILABLE_TEXT)


def _google_photo_proxy_url(place_obj, fallback="attraction"):
    """Return backend proxy path for Google Places photo if available (keeps API key secret)."""
    photos = place_obj.get("photos") or []
    if photos and isinstance(photos[0], dict) and photos[0].get("name"):
        params = {"name": photos[0]["name"]}
        if fallback and fallback != "attraction":
            params["fallback"] = fallback
        return "/api/place-photo?" + urlencode(params)
    return None


def fetch_google_place_photo_bytes(photo_name):
    """Fetch image bytes from Google Places Media API strictly server-side."""
    api_key = _get_places_api_key()
    if not api_key or not photo_name or not str(photo_name).startswith("places/"):
        return None, None
    media_url = f"https://places.googleapis.com/v1/{str(photo_name).strip()}/media"
    try:
        resp = requests.get(
            media_url,
            params={"maxWidthPx": 640, "key": api_key},
            timeout=10,
        )
        if resp.status_code == 200 and resp.content:
            return resp.content, resp.headers.get("Content-Type", "image/jpeg")
    except requests.RequestException:
        pass
    return None, None


# ============================================================
# 2. WIKIVOYAGE STRUCTURED LISTING PARSER
# ============================================================

def _extract_template_blocks(wikitext, template_names=("see", "do", "eat", "drink", "buy", "sleep")):
    """Extract Wikivoyage {{see|...}}, {{eat|...}}, {{sleep|...}} listings plus ==Sleep== tier headings."""
    listings = []
    if not wikitext:
        return listings

    tier_spans = []
    for hm in re.finditer(r"^===\s*(Budget|Mid-?range|Splurge|Luxury)\s*===\s*$", wikitext, re.I | re.M):
        label = hm.group(1).lower()
        if "budget" in label:
            tier_spans.append((hm.start(), "Budget Hotels"))
        elif "mid" in label:
            tier_spans.append((hm.start(), "Mid-Range Hotels"))
        else:
            tier_spans.append((hm.start(), "Luxury Hotels"))

    def _tier_at(offset):
        cur_tier = ""
        for pos_t, tier_name in tier_spans:
            if pos_t <= offset:
                cur_tier = tier_name
            else:
                break
        return cur_tier

    pattern = re.compile(r"\{\{\s*(" + "|".join(template_names) + r")\s*\|", re.I)
    pos = 0
    n = len(wikitext)
    while pos < n:
        m = pattern.search(wikitext, pos)
        if not m:
            break
        kind = m.group(1).lower()
        match_offset = m.start()
        start = m.end()
        depth = 2
        idx = start
        while idx < n and depth > 0:
            if wikitext[idx:idx + 2] == "{{":
                depth += 2
                idx += 2
            elif wikitext[idx:idx + 2] == "}}":
                depth -= 2
                idx += 2
            else:
                idx += 1
        body = wikitext[start:max(start, idx - 2)]
        pos = idx

        fields = {"_kind": kind, "_sleep_tier": _tier_at(match_offset) if kind == "sleep" else ""}
        # Split top-level | key=value pairs (avoiding [[link|text]])
        parts = []
        cur = []
        b_depth = 0
        for ch_i, ch in enumerate(body):
            if body[ch_i:ch_i + 2] == "[[":
                b_depth += 1
            elif body[ch_i:ch_i + 2] == "]]" and b_depth > 0:
                b_depth -= 1
            if ch == "|" and b_depth == 0:
                parts.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        if cur:
            parts.append("".join(cur))

        for part in parts:
            if "=" in part:
                k, v = part.split("=", 1)
                fields[k.strip().lower()] = _clean_wiki_text(v)

        name = fields.get("name", "").strip()
        if name and len(name) >= 3 and not _is_noisy_title(name):
            listings.append(fields)
    return listings


def _extract_eat_intro_summary(wikitext):
    """Extract regional local-food overview paragraph from Wikivoyage ==Eat== section."""
    if not wikitext:
        return ""
    m = re.search(r"==\s*Eat\s*==\s*(.*?)(?=\n==[^=])", wikitext, re.I | re.S)
    if not m:
        return ""
    section = m.group(1)
    # Strip complete {{...}} listing templates first so multi-line template params never leak into prose
    stripped = []
    depth = 0
    idx = 0
    n = len(section)
    while idx < n:
        if section[idx:idx + 2] == "{{":
            depth += 2
            idx += 2
        elif section[idx:idx + 2] == "}}" and depth > 0:
            depth -= 2
            idx += 2
        else:
            if depth == 0:
                stripped.append(section[idx])
            idx += 1
    clean_section = "".join(stripped)

    lines = []
    for line in clean_section.splitlines():
        s = line.strip()
        if not s or s.startswith("*") or s.startswith("|") or s.startswith("[[File:") or s.startswith("[[Image:") or s.startswith("="):
            continue
        cleaned = _clean_wiki_text(s)
        if len(cleaned) > 35 and "=" not in cleaned[:30]:
            lines.append(cleaned)
        if len(lines) >= 2:
            break
    return " ".join(lines)[:420].strip()


def _fetch_single_wikivoyage_page(page_title):
    """Fetch one Wikivoyage page's raw wikitext safely."""
    try:
        resp = requests.get(
            WIKIVOYAGE_API_URL,
            params={"action": "parse", "page": page_title, "prop": "wikitext", "format": "json"},
            headers=HTTP_HEADERS,
            timeout=9,
        )
        if resp.status_code != 200:
            return ""
        data = resp.json()
        return ((data.get("parse") or {}).get("wikitext") or {}).get("*", "") or ""
    except (requests.RequestException, ValueError, TypeError):
        return ""


def _fetch_wikivoyage_data(destination_name, canonical_city):
    """Fetch structured travel listings and local cuisine summary from Wikivoyage."""
    key = (canonical_city or destination_name or "").strip().lower()
    pages = list(WIKIVOYAGE_PAGE_MAP.get(key) or [])
    short_city = destination_name.split(",")[0].strip()
    if short_city and short_city not in pages:
        pages.append(short_city)
    pages = pages[:3]  # Cap at 3 pages for fast parallel fetch

    all_listings = []
    eat_summary = ""
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_fetch_single_wikivoyage_page, p) for p in pages]
        for fut in as_completed(futs):
            wt = fut.result()
            if wt:
                all_listings.extend(_extract_template_blocks(wt))
                if not eat_summary:
                    eat_summary = _extract_eat_intro_summary(wt)
    return all_listings, eat_summary


# ============================================================
# 3. WIKIPEDIA API: GEOSEARCH + IMAGES + ATTRACTION SUMMARIES
# ============================================================

def _fetch_wikipedia_places(city_name, lat, lon):
    """Fetch nearby tourist attractions & Wikimedia thumbnails around (lat, lon)."""
    if lat is None or lon is None:
        return []
    places = []
    seen = set()

    def _run_geo():
        try:
            r = requests.get(
                WIKIPEDIA_API_URL,
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "geosearch",
                    "ggscoord": f"{lat}|{lon}",
                    "ggsradius": 18000,
                    "ggslimit": 20,
                    "prop": "coordinates|pageimages|extracts",
                    "pithumbsize": 560,
                    "exintro": 1,
                    "explaintext": 1,
                    "exsentences": 2,
                },
                headers=HTTP_HEADERS,
                timeout=9,
            )
            if r.status_code == 200:
                return list(((r.json().get("query") or {}).get("pages") or {}).values())
        except (requests.RequestException, ValueError):
            pass
        return []

    def _run_attr_list():
        short_c = city_name.split(",")[0].strip()
        try:
            r = requests.get(
                WIKIPEDIA_API_URL,
                params={
                    "action": "query",
                    "format": "json",
                    "titles": f"List of tourist attractions in {short_c}",
                    "generator": "links",
                    "gpllimit": 24,
                    "prop": "coordinates|pageimages|extracts",
                    "pithumbsize": 560,
                    "exintro": 1,
                    "explaintext": 1,
                    "exsentences": 2,
                },
                headers=HTTP_HEADERS,
                timeout=9,
            )
            if r.status_code == 200:
                return list(((r.json().get("query") or {}).get("pages") or {}).values())
        except (requests.RequestException, ValueError):
            pass
        return []

    raw_pages = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for fut in as_completed([pool.submit(_run_geo), pool.submit(_run_attr_list)]):
            raw_pages.extend(fut.result() or [])

    for p in raw_pages:
        title = (p.get("title") or "").strip()
        if not title or title.lower() in seen or _is_noisy_title(title):
            continue
        # Skip the city main article itself
        if title.lower().split(",")[0].strip() == city_name.split(",")[0].strip().lower():
            continue
        extract = " ".join((p.get("extract") or "").split()).strip()
        if not extract or len(extract) < 25:
            continue
        coords_list = p.get("coordinates") or []
        plat = coords_list[0].get("lat") if coords_list else None
        plon = coords_list[0].get("lon") if coords_list else None
        if plat is not None and plon is not None:
            if haversine_km(float(lat), float(lon), float(plat), float(plon)) > 55.0:
                continue
        thumb = (p.get("thumbnail") or {}).get("source")
        seen.add(title.lower())
        places.append({
            "name": title,
            "lat": float(plat) if plat is not None else None,
            "lon": float(plon) if plon is not None else None,
            "extract": extract,
            "image_url": thumb,
        })
    return places


def _fetch_must_visit_wikipedia_landmarks(city_name, canonical_demo):
    """Fetch verified summaries, coordinates, and Wikimedia photos for iconic must-visit landmarks."""
    key = (canonical_demo or city_name or "").strip().lower()
    specs = MUST_VISIT_LANDMARKS.get(key)
    if not specs:
        return []

    titles = [spec[1] for spec in specs]
    wiki_map = {}
    try:
        r = requests.get(
            WIKIPEDIA_API_URL,
            params={
                "action": "query",
                "format": "json",
                "titles": "|".join(titles),
                "redirects": 1,
                "prop": "coordinates|pageimages|extracts",
                "pithumbsize": 560,
                "exintro": 1,
                "explaintext": 1,
                "exsentences": 2,
            },
            headers=HTTP_HEADERS,
            timeout=9,
        )
        if r.status_code == 200:
            data = r.json().get("query") or {}
            redirects = {
                item["to"]: item["from"]
                for item in (data.get("redirects") or []) + (data.get("normalized") or [])
                if item.get("to") and item.get("from")
            }
            for p in (data.get("pages") or {}).values():
                if p.get("missing") is not None:
                    continue
                t = p.get("title") or ""
                coords = p.get("coordinates") or []
                info = {
                    "extract": " ".join((p.get("extract") or "").split()).strip(),
                    "image_url": (p.get("thumbnail") or {}).get("source"),
                    "lat": float(coords[0]["lat"]) if coords else None,
                    "lon": float(coords[0]["lon"]) if coords else None,
                }
                wiki_map[t.lower()] = info
                if t in redirects:
                    wiki_map[redirects[t].lower()] = info
    except (requests.RequestException, ValueError):
        pass

    out = []
    for display_name, wtitle, fallback_cat, off_lat, off_lon, off_note in specs:
        w = wiki_map.get(wtitle.lower()) or {}
        out.append({
            "name": display_name,
            "category": fallback_cat,
            "lat": w.get("lat") if w.get("lat") is not None else off_lat,
            "lon": w.get("lon") if w.get("lon") is not None else off_lon,
            "extract": w.get("extract") or off_note,
            "image_url": w.get("image_url"),
        })
    return out


def _clean_lookup_name(name):
    """Strip UI suffixes like 'Excursion', 'Sunrise Trail', or '& Local Eateries' for Wikipedia lookup."""
    base = re.split(r"\s+&\s+|\s+-\s+", str(name or "").strip())[0].strip()
    base = re.sub(
        r"\b(Excursion|Water Sports Zone|Scenic Route|Sunrise Trail|Traditional Food Lane|Traditional|Art Gallery|100 Feet Road|Botanical Garden|Biological Park|Zoo|Waterfall|Trek|Steps|Beach)\b",
        "",
        base,
        flags=re.I,
    )
    return " ".join(base.split()).strip()


KNOWN_VENUE_WIKI_ALIASES = {
    "karim's": "Karim's",
    "karims": "Karim's",
    "mavalli tiffin rooms": "Mavalli Tiffin Rooms",
    "mtr": "Mavalli Tiffin Rooms",
    "mtr 1924": "Mavalli Tiffin Rooms",
    "vidyarthi bhavan": "Vidyarthi Bhavan",
    "koshy's": "Koshy's",
    "koshys": "Koshy's",
    "leopold cafe": "Leopold Cafe",
    "leopold cafe & bar": "Leopold Cafe",
    "cafe mondegar": "Cafe Mondegar",
    "flurys": "Flurys",
    "paradise biryani": "Paradise Food Court",
    "paradise food court": "Paradise Food Court",
    "haldiram's": "Haldiram's",
    "haldirams": "Haldiram's",
    "paranthe wali gali": "Gali Paranthe Wali",
    "gali paranthe wali": "Gali Paranthe Wali",
    "yazdani bakery": "Yazdani Bakery",
    "yazdani restaurant & bakery": "Yazdani Bakery",
}


def _extract_commons_filename(raw_value):
    """Extract a canonical Wikimedia Commons File:... title from File:/Image:/commons URL strings."""
    txt = str(raw_value or "").strip()
    if not txt:
        return ""
    if "commons.wikimedia.org/wiki/" in txt.lower():
        txt = txt.split("commons.wikimedia.org/wiki/")[-1].split("?")[0].split("#")[0]
        txt = re.sub(r"%20|_", " ", txt)
    low = txt.lower()
    if low.startswith("file:") or low.startswith("image:"):
        clean = txt.split(":", 1)[1].strip()
        return f"File:{clean}" if clean else ""
    if low.startswith("category:"):
        return ""
    if re.search(r"\.(jpe?g|png|webp)$", low) and "://" not in txt:
        return f"File:{txt}"
    return ""


def _is_direct_raster_image_url(raw_url):
    """Return True if raw_url is a safe HTTP(S) direct image asset URL (never an HTML webpage)."""
    txt = str(raw_url or "").strip()
    if not txt.lower().startswith(("https://", "http://")):
        return False
    low = txt.lower().split("?")[0]
    if "upload.wikimedia.org/" in low or "thumb.wikimedia.org/" in low:
        return True
    return bool(re.search(r"\.(jpe?g|png|webp)$", low))


def _resolve_commons_file_urls(file_titles):
    """Resolve Wikimedia Commons File:... titles into verified HTTPS thumbnail URLs."""
    results = {}
    cleaned_map = {}
    for raw in (file_titles or []):
        fn = _extract_commons_filename(raw)
        if fn:
            cleaned_map[fn] = str(raw).strip().lower()
    canon_list = list(dict.fromkeys(cleaned_map.keys()))[:25]
    if not canon_list:
        return results
    try:
        r = requests.get(
            COMMONS_API_URL,
            params={
                "action": "query",
                "format": "json",
                "prop": "imageinfo",
                "iiprop": "url|mime",
                "iiurlwidth": 640,
                "titles": "|".join(canon_list),
            },
            headers=HTTP_HEADERS,
            timeout=9,
        )
        if r.status_code != 200:
            return results
        data = r.json().get("query") or {}
        alias_map = {}
        for item in (data.get("normalized") or []) + (data.get("redirects") or []):
            if item.get("from") and item.get("to"):
                alias_map[item["from"].lower()] = item["to"].lower()
        page_urls = {}
        for p in (data.get("pages") or {}).values():
            if p.get("missing") is not None:
                continue
            ii = (p.get("imageinfo") or [{}])[0]
            mime = (ii.get("mime") or "").lower()
            if mime and not mime.startswith("image/"):
                continue
            if "svg" in mime or "pdf" in mime:
                continue
            img_u = ii.get("thumburl") or ii.get("url")
            if img_u and (p.get("title") or ""):
                page_urls[(p["title"]).lower()] = img_u
        for fn, raw_low in cleaned_map.items():
            cur = fn.lower()
            for _ in range(4):
                if cur in page_urls:
                    results[fn.lower()] = page_urls[cur]
                    results[raw_low] = page_urls[cur]
                    break
                if cur in alias_map and alias_map[cur] != cur:
                    cur = alias_map[cur]
                else:
                    break
    except (requests.RequestException, ValueError):
        pass
    return results


def _resolve_wikidata_p18_files(qids):
    """Resolve Wikidata Q-IDs' P18 (image) claims via Wikimedia Commons."""
    valid_qids = list(dict.fromkeys([
        str(q).strip().upper()
        for q in (qids or [])
        if re.match(r"^Q\d+$", str(q).strip().upper())
    ]))[:20]
    if not valid_qids:
        return {}
    qid_to_file = {}
    try:
        r = requests.get(
            WIKIDATA_API_URL,
            params={
                "action": "wbgetentities",
                "format": "json",
                "props": "claims",
                "ids": "|".join(valid_qids),
            },
            headers=HTTP_HEADERS,
            timeout=9,
        )
        if r.status_code != 200:
            return {}
        entities = (r.json().get("entities") or {})
        for qid, ent in entities.items():
            p18_claims = (ent.get("claims") or {}).get("P18") or []
            if not p18_claims:
                continue
            val = ((p18_claims[0].get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if val and isinstance(val, str):
                fn = _extract_commons_filename(val)
                if fn:
                    qid_to_file[qid.upper()] = fn
    except (requests.RequestException, ValueError):
        return {}
    if not qid_to_file:
        return {}
    resolved = _resolve_commons_file_urls(list(qid_to_file.values()))
    return {
        qid: resolved[fn.lower()]
        for qid, fn in qid_to_file.items()
        if fn.lower() in resolved
    }


def _enrich_items_with_wikipedia_images(names_to_lookup, wiki_places=None):
    """Fetch Wikimedia thumbnails & short extracts for a batch of landmark/dish names."""
    wiki_img_map = {}
    for wp in (wiki_places or []):
        if wp.get("image_url"):
            wiki_img_map[wp["name"].lower()] = {"image_url": wp["image_url"], "extract": wp.get("extract", "")}

    commons_pairs = []
    clean_pairs = []
    for raw_name in (names_to_lookup or [])[:25]:
        if not raw_name:
            continue
        raw_str = str(raw_name).strip()
        commons_fn = _extract_commons_filename(raw_str)
        if commons_fn:
            commons_pairs.append((raw_str, commons_fn))
            continue
        short_n = _clean_lookup_name(raw_str)
        matched = False
        low_raw = raw_str.lower()
        low_short = short_n.lower()
        for wkey, wval in wiki_img_map.items():
            if wkey == low_raw or wkey == low_short or (len(low_short) >= 5 and (low_short in wkey or wkey in low_raw)):
                wiki_img_map[low_raw] = wval
                matched = True
                break
        if not matched:
            clean_pairs.append((raw_str, short_n or raw_str))

    if commons_pairs:
        commons_urls = _resolve_commons_file_urls([cf for _, cf in commons_pairs])
        for orig_raw, cf in commons_pairs:
            u = commons_urls.get(cf.lower()) or commons_urls.get(orig_raw.lower())
            if u:
                wiki_img_map[orig_raw.lower()] = {"image_url": u, "extract": ""}

    if not clean_pairs:
        return wiki_img_map

    titles = list(dict.fromkeys([r for r, _ in clean_pairs] + [s for _, s in clean_pairs]))[:25]
    try:
        r = requests.get(
            WIKIPEDIA_API_URL,
            params={
                "action": "query",
                "format": "json",
                "titles": "|".join(titles),
                "redirects": 1,
                "prop": "pageimages|extracts",
                "pithumbsize": 560,
                "exintro": 1,
                "explaintext": 1,
                "exsentences": 2,
            },
            headers=HTTP_HEADERS,
            timeout=9,
        )
        if r.status_code != 200:
            return wiki_img_map
        data = r.json().get("query") or {}
        alias_map = {}
        for item in (data.get("normalized") or []) + (data.get("redirects") or []):
            if item.get("from") and item.get("to"):
                alias_map[item["from"].lower()] = item["to"].lower()
        title_results = {}
        for p in (data.get("pages") or {}).values():
            if p.get("missing") is not None:
                continue
            title = p.get("title") or ""
            thumb = (p.get("thumbnail") or {}).get("source")
            extract = " ".join((p.get("extract") or "").split()).strip()
            info = {"image_url": thumb, "extract": extract, "resolved_title": title}
            title_results[title.lower()] = info

        def _lookup_chain(key_low):
            cur = key_low
            for _ in range(5):
                if cur in title_results:
                    return title_results[cur]
                nxt = alias_map.get(cur)
                if nxt and nxt != cur:
                    cur = nxt
                else:
                    break
            return None

        for orig_name, short_n in clean_pairs:
            found = _lookup_chain(orig_name.lower()) or _lookup_chain(short_n.lower())
            if found and found.get("image_url"):
                wiki_img_map[orig_name.lower()] = found
        return wiki_img_map
    except (requests.RequestException, ValueError):
        return wiki_img_map


KNOWN_HOTEL_WIKI_ALIASES = {
    "taj mahal palace": "Taj Mahal Palace Hotel",
    "the taj mahal palace": "Taj Mahal Palace Hotel",
    "taj mahal palace hotel": "Taj Mahal Palace Hotel",
    "the leela palace": "The Leela Palace Bengaluru",
    "the leela palace bengaluru": "The Leela Palace Bengaluru",
    "lalitha mahal": "Lalitha Mahal",
    "lalitha mahal palace": "Lalitha Mahal",
    "lalitha mahal palace hotel": "Lalitha Mahal",
    "rambagh palace": "Rambagh Palace",
    "itc windsor": "ITC Windsor, Bengaluru",
    "taj west end": "Taj West End",
    "the oberoi": "The Oberoi, Mumbai",
    "the imperial": "The Imperial, New Delhi",
    "taj fort aguada": "Taj Fort Aguada Resort & Spa",
    "house of mg": "The House of MG",
    "the house of mg": "The House of MG",
}

_CULINARY_EXTRACT_RE = re.compile(
    r"\b(?:restaurant|caf[eé]|eatery|bakery|tiffin|dhaba|sweet shop|chaat|biryani|"
    r"dosa|paratha|vada|coffee house|tea house|dining|food court|confectionery)\b",
    re.I,
)
_HOTEL_EXTRACT_RE = re.compile(
    r"\b(?:luxury hotel|heritage hotel|5-star hotel|five-star hotel|palace hotel|"
    r"hotel|resort|hostel|guest house|guesthouse|homestay|lodge|hospitality)\b",
    re.I,
)
_NON_PLACE_EXTRACT_RE = re.compile(
    r"\b(?:is a (?:coastal|geographical |administrative )?(?:region|district|village|state|city|town|river|beach|division)|"
    r"was an? (?:indian|british|american)? ?(?:politician|actor|actress|singer|cricketer|writer|film))\b",
    re.I,
)


def _enrich_entities_with_verified_photos(
    items,
    fallback_resolver,
    alias_map,
    extract_regex,
    wiki_credit="Wikipedia Venue Photo",
    stop_tokens=None,
):
    """
    Attach authentic property/venue photos from OSM/Wikivoyage tags, Wikidata P18, Wikimedia Commons,
    and strict word-boundary Wikipedia matching. Deduplicates photo URLs across distinct entities and
    assigns distinct category/dish-matched 16:9 previews cleanly when an exact photo is unavailable.
    """
    commons_queue = []
    wikidata_queue = []
    wiki_title_queue = {}
    used_clean_urls = set()

    for idx, item in enumerate(items or []):
        fb_url, fb_label = fallback_resolver(item, idx)
        item["fallback_image"] = fb_url
        if item.get("has_verified_photo") and item.get("image_url"):
            continue
        raw_img = str(item.get("_osm_image_url") or "").strip()
        if raw_img:
            if _is_direct_raster_image_url(raw_img):
                clean_raw = _clean_wikimedia_url(raw_img)
                if clean_raw not in used_clean_urls:
                    used_clean_urls.add(clean_raw)
                    item["image_url"] = _to_media_proxy_url(clean_raw, fb_url)
                    item["has_verified_photo"] = True
                    item["photo_credit"] = "OpenStreetMap / Wikimedia"
                    continue
            c_fn = _extract_commons_filename(raw_img)
            if c_fn:
                commons_queue.append((item, fb_url, c_fn, "Wikimedia Commons"))
        c_tag = _extract_commons_filename(item.get("_wiki_file_title") or "")
        if c_tag:
            commons_queue.append((item, fb_url, c_tag, "Wikimedia Commons"))
        qid = str(item.get("_wikidata_qid") or "").strip().upper()
        if re.match(r"^Q\d+$", qid):
            wikidata_queue.append((item, fb_url, qid))
        wpage = str(item.get("_wiki_page_title") or "").strip()
        if wpage:
            clean_wp = wpage.split(":", 1)[1].strip() if wpage.lower().startswith("en:") else wpage
            if clean_wp:
                wiki_title_queue[clean_wp] = True
        nm = str(item.get("name") or "").strip()
        alias = alias_map.get(nm.lower())
        if alias:
            wiki_title_queue[alias] = True
        elif nm and len(wiki_title_queue) < 18:
            wiki_title_queue[nm] = True

    if commons_queue:
        c_urls = _resolve_commons_file_urls([fn for _, _, fn, _ in commons_queue])
        for item, fb_url, fn, credit in commons_queue:
            if not item.get("has_verified_photo") and fn.lower() in c_urls:
                clean_u = _clean_wikimedia_url(c_urls[fn.lower()])
                if clean_u not in used_clean_urls:
                    used_clean_urls.add(clean_u)
                    item["image_url"] = _to_media_proxy_url(clean_u, fb_url)
                    item["has_verified_photo"] = True
                    item["photo_credit"] = credit

    if wikidata_queue:
        need_wd = [(item, fb_url, q) for item, fb_url, q in wikidata_queue if not item.get("has_verified_photo")]
        if need_wd:
            wd_urls = _resolve_wikidata_p18_files([q for _, _, q in need_wd])
            for item, fb_url, q in need_wd:
                if q in wd_urls:
                    clean_u = _clean_wikimedia_url(wd_urls[q])
                    if clean_u not in used_clean_urls:
                        used_clean_urls.add(clean_u)
                        item["image_url"] = _to_media_proxy_url(clean_u, fb_url)
                        item["has_verified_photo"] = True
                        item["photo_credit"] = "Wikidata / Wikimedia Commons"

    if wiki_title_queue:
        wiki_results = _enrich_items_with_wikipedia_images(list(wiki_title_queue.keys()))
        stop = stop_tokens or {"the", "and", "hotel", "restaurant", "cafe", "sweets", "bar", "resort"}
        for idx, item in enumerate(items or []):
            if item.get("has_verified_photo"):
                continue
            nm = str(item.get("name") or "").strip()
            wpage = str(item.get("_wiki_page_title") or "").strip()
            explicit_wp = (wpage.split(":", 1)[1].strip() if wpage.lower().startswith("en:") else wpage)
            alias_wp = alias_map.get(nm.lower())

            matched = None
            if explicit_wp and explicit_wp.lower() in wiki_results:
                matched = wiki_results[explicit_wp.lower()]
            elif alias_wp and alias_wp.lower() in wiki_results:
                matched = wiki_results[alias_wp.lower()]
            elif nm.lower() in wiki_results:
                cand = wiki_results[nm.lower()]
                ext = cand.get("extract") or ""
                res_title = (cand.get("resolved_title") or nm).lower()
                toks = [t for t in re.findall(r"[a-z0-9]{3,}", nm.lower()) if t not in stop]
                title_ok = not toks or all(t in res_title for t in toks)
                if title_ok and extract_regex.search(ext) and not _NON_PLACE_EXTRACT_RE.search(ext):
                    matched = cand

            if matched and matched.get("image_url"):
                clean_u = _clean_wikimedia_url(matched["image_url"])
                if clean_u not in used_clean_urls:
                    used_clean_urls.add(clean_u)
                    item["image_url"] = _to_media_proxy_url(clean_u, item["fallback_image"])
                    item["has_verified_photo"] = True
                    item["photo_credit"] = wiki_credit

    for idx, item in enumerate(items or []):
        if not item.get("has_verified_photo"):
            fb_url, fb_label = fallback_resolver(item, idx)
            item["image_url"] = fb_url
            item["fallback_image"] = fb_url
            item["has_verified_photo"] = False
            item["photo_credit"] = fb_label
        for tmp_key in ("_osm_image_url", "_wiki_file_title", "_wiki_page_title", "_wikidata_qid"):
            item.pop(tmp_key, None)


def _enrich_restaurants_with_verified_photos(food_items, city_name, state_name=""):
    """Enrich restaurants/food shops using verified venue images and dish/category 16:9 previews."""
    def _food_fb(item, idx):
        return _pick_dining_fallback(
            name=item.get("name", ""),
            speciality=item.get("food_speciality", ""),
            dishes=item.get("famous_dishes", ""),
            cuisine=item.get("cuisine", ""),
            venue_type=item.get("venue_type", ""),
            city_name=city_name,
            state_name=state_name,
            idx=idx,
        )

    _enrich_entities_with_verified_photos(
        food_items,
        fallback_resolver=_food_fb,
        alias_map=KNOWN_VENUE_WIKI_ALIASES,
        extract_regex=_CULINARY_EXTRACT_RE,
        wiki_credit="Wikipedia Venue Photo",
    )


def _enrich_hotels_with_verified_photos(hotel_items, city_name):
    """Enrich recommended hotels using verified property photos and stay-category 16:9 previews."""
    def _stay_fb(item, idx):
        return _pick_stay_fallback(
            name=item.get("name", ""),
            acc_type=item.get("accommodation_type", "Mid-Range Hotels"),
            idx=idx,
        )

    _enrich_entities_with_verified_photos(
        hotel_items,
        fallback_resolver=_stay_fb,
        alias_map=KNOWN_HOTEL_WIKI_ALIASES,
        extract_regex=_HOTEL_EXTRACT_RE,
        wiki_credit="Verified Property Photo",
    )


# ============================================================
# 4. OPENSTREETMAP PHOTON GEOGRAPHIC BBOX POI QUERIES
# ============================================================

def _query_photon_bbox(query, bbox_str, city_lat, city_lon, limit=8):
    """Execute one bounded Photon POI search returning verified Indian OSM POIs."""
    try:
        r = requests.get(
            PHOTON_API_URL,
            params={"q": query, "bbox": bbox_str, "limit": limit},
            headers=HTTP_HEADERS,
            timeout=8,
        )
        if r.status_code != 200:
            return []
        feats = r.json().get("features") or []
    except (requests.RequestException, ValueError):
        return []

    results = []
    for f in feats:
        props = f.get("properties") or {}
        if props.get("countrycode") != "IN":
            continue
        name = " ".join(str(props.get("name") or "").split()).strip()
        if not name or _is_noisy_title(name):
            continue
        osm_key = (props.get("osm_key") or "").lower()
        osm_val = (props.get("osm_value") or "").lower()
        if osm_key in ("highway", "boundary", "place", "building", "landuse", "railway"):
            continue
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        plon, plat = float(coords[0]), float(coords[1])
        dist_km = haversine_km(float(city_lat), float(city_lon), plat, plon)
        if dist_km > 45.0:
            continue
        loc_parts = [props.get("street"), props.get("district") or props.get("locality"), props.get("city")]
        addr = ", ".join(str(x).strip() for x in loc_parts if x and str(x).strip())
        results.append({
            "name": name,
            "osm_key": osm_key,
            "osm_value": osm_val,
            "lat": round(plat, 5),
            "lon": round(plon, 5),
            "distance_km": round(dist_km, 1),
            "location": addr or props.get("state") or "Destination Area",
        })
    return results


def _fetch_photon_destination_pois(city_name, lat, lon):
    """Fetch categorized stays, restaurants, and local sights around destination via Photon."""
    if lat is None or lon is None:
        return {"stays": [], "food": [], "sights": []}

    bbox_str = f"{lon - 0.25:.4f},{lat - 0.25:.4f},{lon + 0.25:.4f},{lat + 0.25:.4f}"
    query_specs = {
        "hotel": "stays",
        "budget hotel": "stays",
        "luxury hotel": "stays",
        "resort": "stays",
        "guest house": "stays",
        "restaurant": "food",
        "cafe": "food",
    }

    buckets = {"stays": [], "food": [], "sights": []}
    with ThreadPoolExecutor(max_workers=7) as pool:
        fut_map = {
            pool.submit(_query_photon_bbox, q, bbox_str, lat, lon, 7): bucket
            for q, bucket in query_specs.items()
        }
        for fut in as_completed(fut_map):
            bucket = fut_map[fut]
            buckets[bucket].extend(fut.result() or [])

    return buckets


# ============================================================
# 5. UNIFIED DESTINATION GUIDE ORCHESTRATOR
# ============================================================

def _classify_hotel_type(name, osm_val="", raw_desc="", sleep_tier="", price_level=""):
    """Classify accommodation cleanly into: Budget Hotels, Mid-Range Hotels, Luxury Hotels, Resorts, Homestays."""
    blob = f"{name} {osm_val} {raw_desc}".replace("_", " ").lower()
    if "resort" in blob:
        return "Resorts"
    if any(k in blob for k in ("homestay", "home stay", "guest house", "guesthouse", "cottage", "villa", "bnb", "b&b")):
        return "Homestays"
    if sleep_tier in ("Budget Hotels", "Mid-Range Hotels", "Luxury Hotels"):
        return sleep_tier
    if price_level in ("PRICE_LEVEL_INEXPENSIVE", "PRICE_LEVEL_FREE"):
        return "Budget Hotels"
    if price_level in ("PRICE_LEVEL_EXPENSIVE", "PRICE_LEVEL_VERY_EXPENSIVE"):
        return "Luxury Hotels"
    if price_level == "PRICE_LEVEL_MODERATE":
        return "Mid-Range Hotels"
    if any(
        k in blob
        for k in (
            "luxury",
            "5 star",
            "5-star",
            "palace hotel",
            "marriott",
            "taj ",
            "taj mahal",
            "oberoi",
            "hyatt",
            "radisson",
            "itc ",
            "sheraton",
            "leela",
            "trident",
            "st. regis",
            "st regis",
            "four seasons",
            "sofitel",
            "novotel",
            "westin",
            "conrad",
            "ritz",
        )
    ):
        return "Luxury Hotels"
    if any(
        k in blob
        for k in (
            "budget",
            "lodge",
            "inn",
            "hostel",
            "backpacker",
            "zostel",
            "dharamshala",
            "yatri",
            "oyo",
            "fabhotel",
            "treebo",
            "ginger",
            "dormitory",
        )
    ):
        return "Budget Hotels"
    return "Mid-Range Hotels"


def _safe_trip_nights(start_date, end_date):
    """Compute hotel nights safely from YYYY-MM-DD dates (minimum 1)."""
    if start_date and end_date:
        try:
            d1 = datetime.strptime(str(start_date).strip(), "%Y-%m-%d")
            d2 = datetime.strptime(str(end_date).strip(), "%Y-%m-%d")
            return max((d2 - d1).days, 1)
        except ValueError:
            pass
    return 1


def _rank_hotels_by_budget(hotels_list, budget=0, accommodation="Moderate", start_date=None, end_date=None, travellers=1):
    """
    Prioritize hotels according to the trip's budget per room per night and stay preference:
    - Low budget: Budget Hotels & Homestays first
    - Moderate budget: Mid-Range Hotels, Homestays, Budget Hotels first
    - High budget: Luxury Hotels & Resorts first
    Never invents live nightly hotel prices.
    """
    try:
        user_budget = float(budget or 0)
    except (TypeError, ValueError):
        user_budget = 0.0
    try:
        trav_cnt = max(int(travellers or 1), 1)
    except (TypeError, ValueError):
        trav_cnt = 1

    nights = _safe_trip_nights(start_date, end_date)
    rooms = max(math.ceil(trav_cnt / 2), 1)
    est_nightly_room_budget = (user_budget * 0.40) / (nights * rooms) if user_budget > 0 else 0.0
    acc_pref = str(accommodation or "Moderate").strip().lower()

    if (user_budget > 0 and est_nightly_room_budget <= 2500) or (
        acc_pref == "budget" and (user_budget <= 0 or est_nightly_room_budget <= 4000)
    ):
        target_tier = "low"
        tier_rank = {"Budget Hotels": 0, "Homestays": 1, "Mid-Range Hotels": 2, "Resorts": 3, "Luxury Hotels": 4}
        preferred_types = {"Budget Hotels", "Homestays"}
    elif (user_budget > 0 and est_nightly_room_budget >= 6500) or (
        acc_pref == "premium" and (user_budget <= 0 or est_nightly_room_budget >= 4000)
    ):
        target_tier = "high"
        tier_rank = {"Luxury Hotels": 0, "Resorts": 1, "Mid-Range Hotels": 2, "Homestays": 3, "Budget Hotels": 4}
        preferred_types = {"Luxury Hotels", "Resorts"}
    else:
        target_tier = "moderate"
        tier_rank = {"Mid-Range Hotels": 0, "Homestays": 1, "Budget Hotels": 2, "Resorts": 3, "Luxury Hotels": 4}
        preferred_types = {"Mid-Range Hotels", "Homestays", "Budget Hotels"}

    pref_map = {
        "budget": "Budget Hotels",
        "moderate": "Mid-Range Hotels",
        "premium": "Luxury Hotels",
    }
    pref_cat = pref_map.get(acc_pref, "")

    def _sort_key(item_pair):
        orig_idx, h = item_pair
        atype = h.get("accommodation_type") or "Mid-Range Hotels"
        base_r = tier_rank.get(atype, 5)
        pref_bonus = 0 if atype == pref_cat else 1
        # Keep genuine live/verified stays ahead of indicative benchmark rows within the same tier
        live_bonus = 0 if h.get("is_live_api") else 1
        return (base_r, pref_bonus, live_bonus, orig_idx)

    ranked = []
    for _, h in sorted(enumerate(hotels_list), key=_sort_key):
        copy_h = dict(h)
        atype = copy_h.get("accommodation_type") or "Mid-Range Hotels"
        if atype in preferred_types:
            badge_label = {
                "low": "Budget-Friendly Match",
                "moderate": "Mid-Range / Balanced Fit",
                "high": "Premium & Luxury Pick",
            }[target_tier]
        else:
            badge_label = ""
        copy_h["budget_fit_badge"] = badge_label
        ranked.append(copy_h)

    return ranked, target_tier


def get_destination_guide(
    destination,
    origin=None,
    start_date=None,
    end_date=None,
    budget=0,
    accommodation="Moderate",
    travellers=1,
    interests=None,
    weather_result=None,
    route_result=None,
):
    """
    Build a comprehensive, dynamically fetched destination guide containing:
    - famous_local_food (signature regional dishes with verified Wikipedia images & prices/info)
    - restaurants / famous food shops (real shops via Google Places / Nominatim / Wikivoyage / Photon)
    - hotels (budget-ranked live stays across 5 categories + honest booking links)
    - state detection metadata when user submits a state name such as Gujarat
    - internal attractions/things metadata for itinerary & routing context

    Never invents fake live hotel prices, ratings, shop names, or availability.
    """
    dest_clean = " ".join(str(destination or "").split()).strip()
    if not dest_clean:
        return {
            "destination": "",
            "state": "",
            "is_state_input": False,
            "state_prompt": "",
            "state_city_choices": [],
            "resolved_city_label": "",
            "center_coords": None,
            "tourist_attractions": [],
            "famous_places": [],
            "local_experiences": [],
            "hotels": [],
            "hotel_budget_tier": "moderate",
            "famous_local_food": [],
            "food_highlights": "",
            "restaurants": [],
            "things_to_do": [],
            "api_sources": [],
            "google_places_configured": bool(_get_places_api_key()),
            "accommodation_categories": ["All", "Budget Hotels", "Mid-Range Hotels", "Luxury Hotels", "Resorts", "Homestays"],
            "food_categories": ["All", "Restaurant", "Cafe", "Street Food & Snacks"],
        }

    short_input = dest_clean.split(",")[0].strip()
    state_hint = STATE_CITY_HINTS.get(short_input.lower()) if "," not in dest_clean else None
    is_state_input = bool(state_hint)

    if state_hint:
        city_name = state_hint["default_city"]
        state_name = state_hint["state"]
        dest_coords = geocode_place(f"{city_name}, {state_name}")
        clat = dest_coords.get("lat") if dest_coords else None
        clon = dest_coords.get("lon") if dest_coords else None
        state_city_choices = list(state_hint["cities"])
        state_prompt = (
            f"You selected the state '{dest_clean}'. Showing city-labelled results for "
            f"{city_name}, {state_name}. For city-specific planning, select a city such as "
            f"{', '.join(state_city_choices)} in Modify Trip."
        )
    else:
        dest_coords = geocode_place(dest_clean)
        city_name = (
            "Goa"
            if short_input.lower() == "goa"
            else ((dest_coords.get("name") if dest_coords else short_input).strip())
        )
        state_name = (dest_coords.get("state") if dest_coords else "").strip()
        clat = dest_coords.get("lat") if dest_coords else None
        clon = dest_coords.get("lon") if dest_coords else None
        state_city_choices = []
        state_prompt = ""

    resolved_city_label = f"{city_name}, {state_name}".strip(", ")
    canonical_demo = _resolve_demo_destination(city_name or dest_clean)
    dish_specs_initial = _resolve_famous_food_dishes(city_name, state_name, fetch_images=False)

    cache_key = (
        city_name.lower(),
        str(state_name).lower(),
        bool(_get_places_api_key()),
    )
    now = time.time()
    cached = _DESTINATION_CACHE.get(cache_key)

    if cached and (now - cached[0]) < DESTINATION_CACHE_TTL_SECONDS:
        base_bundle = cached[1]
    else:
        api_sources = []
        places_key = _get_places_api_key()

        google_buckets = {"attractions": [], "hotels": [], "restaurants": [], "things": [], "dish_shops": []}
        wiki_must = []
        wiki_places = []
        wv_listings = []
        wv_eat_summary = ""
        photon_buckets = {"stays": [], "food": [], "sights": []}
        nominatim_dish_shops = []

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {}
            futs[pool.submit(_fetch_must_visit_wikipedia_landmarks, city_name, canonical_demo)] = "wiki_must"
            if clat is not None and clon is not None:
                futs[pool.submit(_fetch_wikipedia_places, city_name, clat, clon)] = "wiki"
                futs[pool.submit(_fetch_photon_destination_pois, city_name, clat, clon)] = "photon"
            futs[pool.submit(_fetch_wikivoyage_data, city_name, canonical_demo)] = "wikivoyage"

            if places_key:
                futs[pool.submit(_search_google_places, f"famous tourist attractions and landmarks in {city_name}", clat, clon, 10)] = "gp_attr"
                futs[pool.submit(_search_google_places, f"hotels resorts hostels homestays in {city_name}", clat, clon, 12)] = "gp_hotel"
                futs[pool.submit(_search_google_places, f"famous restaurants cafes and local street food in {city_name}", clat, clon, 12)] = "gp_food"
                futs[pool.submit(_search_google_places, f"things to do markets adventure and cultural activities in {city_name}", clat, clon, 8)] = "gp_todo"
                for d_idx, dish in enumerate(dish_specs_initial[:3]):
                    futs[pool.submit(_search_google_places, f"famous {dish['name']} shops and restaurants in {city_name}", clat, clon, 6)] = f"gp_dish_{d_idx}"
            else:
                if dish_specs_initial and clat is not None and clon is not None:
                    futs[pool.submit(_search_nominatim_dish_shops, city_name, dish_specs_initial, clat, clon, 3)] = "nominatim_dishes"

            for fut, kind in [(f, futs[f]) for f in as_completed(futs)]:
                try:
                    val = fut.result()
                except Exception:
                    val = None
                if kind == "wiki_must" and val:
                    wiki_must = val
                elif kind == "wiki" and val:
                    wiki_places = val
                    api_sources.append("Wikipedia API & Wikimedia Commons")
                elif kind == "photon" and val:
                    photon_buckets = val
                    if any(val.values()):
                        api_sources.append("OpenStreetMap Photon POI API")
                elif kind == "wikivoyage" and val:
                    wv_listings, wv_eat_summary = val
                    if wv_listings or wv_eat_summary:
                        api_sources.append("Wikivoyage Travel Guide API")
                elif kind == "nominatim_dishes" and val:
                    nominatim_dish_shops = val
                    api_sources.append("OpenStreetMap Nominatim Food Search")
                elif kind == "gp_attr" and val:
                    google_buckets["attractions"] = val
                    api_sources.append("Google Places API (v1)")
                elif kind == "gp_hotel" and val:
                    google_buckets["hotels"] = val
                elif kind == "gp_food" and val:
                    google_buckets["restaurants"] = val
                elif kind == "gp_todo" and val:
                    google_buckets["things"] = val
                elif kind.startswith("gp_dish_") and val:
                    d_i = int(kind.split("_")[-1])
                    d_nm = dish_specs_initial[d_i]["name"] if d_i < len(dish_specs_initial) else ""
                    for gitem in val:
                        copy_gp = dict(gitem)
                        copy_gp["_dish_speciality"] = d_nm
                        google_buckets["dish_shops"].append(copy_gp)
                    api_sources.append("Google Places API (v1)")

        # Deduplicate sources preserving order
        api_sources = list(dict.fromkeys(api_sources))

        # --- Build Attractions / Famous Places pool (Must-Visit Landmarks FIRST) ---
        raw_attractions = []
        seen_attr = set()

        def _add_attr(item):
            k = re.sub(r"[^a-z0-9]", "", item["name"].lower())
            k_base = re.sub(r"[^a-z0-9]", "", _clean_lookup_name(item["name"]).lower())
            if not k or k in seen_attr or (k_base and k_base in seen_attr) or _is_noisy_title(item["name"]):
                return
            seen_attr.add(k)
            if k_base:
                seen_attr.add(k_base)
            raw_attractions.append(item)

        # 0) Iconic Must-Visit Landmarks fetched from Wikipedia (ensures Solang Valley, Atal Tunnel, Fort Aguada, Lalbagh, Cubbon Park, Mysore Palace etc. appear first)
        for mv in wiki_must:
            nm = mv["name"]
            famous_type, norm_cat = _infer_famous_type(nm, mv["extract"], mv.get("category", ""))
            demo_match = next(
                (d for d in DEMO_ATTRACTIONS if d["destination"].lower() == canonical_demo and _clean_lookup_name(d["name"]).lower() in nm.lower()),
                None,
            )
            _add_attr({
                "name": nm,
                "category": demo_match["category"] if demo_match else norm_cat,
                "famous_type": famous_type,
                "location": f"{nm}, {city_name}, {state_name}".strip(", "),
                "short_description": mv["extract"][:220] + ("..." if len(mv["extract"]) > 220 else ""),
                "why_famous": mv["extract"],
                "entry_fee": f"~₹{demo_match['approximate_cost']}/person (indicative estimate)" if (demo_match and demo_match.get("approximate_cost")) else UNAVAILABLE_TEXT,
                "opening_hours": UNAVAILABLE_TEXT,
                "best_time_to_visit": _default_best_time(norm_cat, city_name),
                "google_maps_url": _build_gmaps_place_url(nm, city_name, mv.get("lat"), mv.get("lon")),
                "image_url": mv.get("image_url"),
                "fallback_image": _fallback_image_for(famous_type),
                "lat": mv.get("lat"),
                "lon": mv.get("lon"),
                "is_must_visit": True,
                "is_hidden_gem": False,
                "source": "Wikipedia Landmarks",
            })

        # 1) Google Places Attractions (richest live metadata)
        for gp in google_buckets["attractions"]:
            nm = (gp.get("displayName") or {}).get("text") or ""
            loc = gp.get("location") or {}
            glat, glon = loc.get("latitude"), loc.get("longitude")
            summary = ((gp.get("editorialSummary") or {}).get("text") or "").strip()
            ptype = ((gp.get("primaryTypeDisplayName") or {}).get("text") or "Tourist Attraction").strip()
            famous_type, norm_cat = _infer_famous_type(nm, summary, ptype)
            hours_list = ((gp.get("regularOpeningHours") or {}).get("weekdayDescriptions") or [])
            hours_txt = hours_list[0] if hours_list else UNAVAILABLE_TEXT
            rating_val = gp.get("rating")
            rating_cnt = gp.get("userRatingCount")
            photo_proxy = _google_photo_proxy_url(gp)
            _add_attr({
                "name": nm,
                "category": norm_cat,
                "famous_type": famous_type,
                "location": gp.get("formattedAddress") or f"{city_name}, {state_name}".strip(", "),
                "short_description": summary or f"{ptype} in {city_name}.",
                "why_famous": (
                    f"{summary} (Rated {rating_val}★ from {rating_cnt} Google reviews)."
                    if summary and rating_val
                    else (summary or f"Popular {ptype.lower()} in {city_name}.")
                ),
                "entry_fee": _format_google_price_level(gp.get("priceLevel")),
                "opening_hours": hours_txt,
                "best_time_to_visit": _default_best_time(norm_cat, city_name),
                "google_maps_url": gp.get("googleMapsUri") or _build_gmaps_place_url(nm, city_name, glat, glon),
                "image_url": photo_proxy,
                "fallback_image": _fallback_image_for(famous_type),
                "lat": glat,
                "lon": glon,
                "is_hidden_gem": len(raw_attractions) >= 6,
                "source": "Google Places API",
            })

        # 2) Project Demo Attractions enriched cleanly (for Goa/Mysuru/Manali/Bengaluru)
        for da in DEMO_ATTRACTIONS:
            if da["destination"].lower() != canonical_demo:
                continue
            famous_type, _ = _infer_famous_type(da["name"], da["description"], da["category"])
            _add_attr({
                "name": da["name"],
                "category": da["category"],
                "famous_type": famous_type,
                "location": f"{da['name']}, {da['destination']}",
                "short_description": da["description"],
                "why_famous": da["description"],
                "entry_fee": f"~₹{da['approximate_cost']}/person (indicative estimate)" if da.get("approximate_cost") else UNAVAILABLE_TEXT,
                "opening_hours": UNAVAILABLE_TEXT,
                "best_time_to_visit": _default_best_time(da["category"], city_name),
                "google_maps_url": _build_gmaps_place_url(da["name"], da["destination"], da.get("lat"), da.get("lon")),
                "image_url": None,
                "fallback_image": _fallback_image_for(famous_type),
                "lat": da.get("lat"),
                "lon": da.get("lon"),
                "is_hidden_gem": False,
                "source": "Local Guide + Wikipedia Images",
            })

        # 3) Wikivoyage {{see}} and {{buy}} listings
        for wv in wv_listings:
            if wv["_kind"] not in ("see", "buy"):
                continue
            nm = wv.get("name", "")
            content = wv.get("content") or wv.get("directions") or ""
            famous_type, norm_cat = _infer_famous_type(nm, content, wv["_kind"])
            if wv["_kind"] == "buy":
                famous_type, norm_cat = "Shopping Street & Market", "Shopping"
            try:
                wlat = float(wv["lat"]) if wv.get("lat") else None
                wlon = float(wv["long"]) if wv.get("long") else None
            except ValueError:
                wlat, wlon = None, None
            loc = wv.get("address") or wv.get("directions") or f"{city_name}, {state_name}".strip(", ")
            raw_fee = wv.get("price") or ""
            fee_txt = (raw_fee[:115] + "...") if len(raw_fee) > 115 else (raw_fee or UNAVAILABLE_TEXT)
            raw_hrs = wv.get("hours") or ""
            hrs_txt = (raw_hrs[:95] + "...") if len(raw_hrs) > 95 else (raw_hrs or UNAVAILABLE_TEXT)
            _add_attr({
                "name": nm,
                "category": norm_cat,
                "famous_type": famous_type,
                "location": loc,
                "short_description": (content[:210] + "..." if len(content) > 210 else content) or f"Notable {famous_type.lower()} in {city_name}.",
                "why_famous": content or f"Listed on Wikivoyage guide for {city_name}.",
                "entry_fee": fee_txt,
                "opening_hours": hrs_txt,
                "best_time_to_visit": _default_best_time(norm_cat, city_name),
                "google_maps_url": _build_gmaps_place_url(nm, city_name, wlat, wlon),
                "image_url": None,
                "fallback_image": _fallback_image_for(famous_type),
                "lat": wlat,
                "lon": wlon,
                "is_hidden_gem": len(raw_attractions) >= 6,
                "source": "Wikivoyage Travel Guide",
            })

        # 4) Wikipedia Geosearch Attractions (with real Wikimedia images + descriptions)
        for wp in wiki_places:
            nm = wp["name"]
            famous_type, norm_cat = _infer_famous_type(nm, wp["extract"], "")
            _add_attr({
                "name": nm,
                "category": norm_cat,
                "famous_type": famous_type,
                "location": f"{city_name}, {state_name}".strip(", "),
                "short_description": wp["extract"][:220] + ("..." if len(wp["extract"]) > 220 else ""),
                "why_famous": wp["extract"],
                "entry_fee": UNAVAILABLE_TEXT,
                "opening_hours": UNAVAILABLE_TEXT,
                "best_time_to_visit": _default_best_time(norm_cat, city_name),
                "google_maps_url": _build_gmaps_place_url(nm, city_name, wp.get("lat"), wp.get("lon")),
                "image_url": wp.get("image_url"),
                "fallback_image": _fallback_image_for(famous_type),
                "lat": wp.get("lat"),
                "lon": wp.get("lon"),
                "is_hidden_gem": len(raw_attractions) >= 6,
                "source": "Wikipedia API",
            })

        # 5) OpenStreetMap Photon Attractions / Waterfalls / Museums / Markets (hidden gems!)
        for ph in photon_buckets["sights"]:
            if ph["osm_value"] in ("hotel", "resort", "hostel", "guest_house", "restaurant", "cafe"):
                continue
            famous_type, norm_cat = _infer_famous_type(ph["name"], ph["osm_value"], ph["osm_key"])
            _add_attr({
                "name": ph["name"],
                "category": norm_cat,
                "famous_type": famous_type,
                "location": f"{ph['location']} ({ph['distance_km']} km from center)",
                "short_description": f"Local {ph['osm_value'].replace('_', ' ')} mapped in {city_name} via OpenStreetMap.",
                "why_famous": f"Worth exploring for {famous_type.lower()} scenery near {ph['location']}.",
                "entry_fee": UNAVAILABLE_TEXT,
                "opening_hours": UNAVAILABLE_TEXT,
                "best_time_to_visit": _default_best_time(norm_cat, city_name),
                "google_maps_url": _build_gmaps_place_url(ph["name"], city_name, ph["lat"], ph["lon"]),
                "image_url": None,
                "fallback_image": _fallback_image_for(famous_type),
                "lat": ph["lat"],
                "lon": ph["lon"],
                "is_hidden_gem": True,
                "source": "OpenStreetMap Photon",
            })

        # Enrich attractions missing photos in one parallel batch call to Wikipedia
        missing_photo_names = [a["name"] for a in raw_attractions[:15] if not a.get("image_url")]
        wiki_img_map = _enrich_items_with_wikipedia_images(missing_photo_names, wiki_places=wiki_places)
        for item in raw_attractions:
            if not item.get("image_url"):
                match = wiki_img_map.get(item["name"].lower())
                if match and match.get("image_url"):
                    item["image_url"] = match["image_url"]
            if not item.get("image_url"):
                item["image_url"] = item["fallback_image"]

        # --- Build Hotels & Accommodation Pool (NO fake live rates or ratings) ---
        raw_hotels = []
        seen_hotels = set()
        main_sights_with_coords = [
            (a["name"], float(a["lat"]), float(a["lon"]))
            for a in raw_attractions[:6]
            if a.get("lat") is not None and a.get("lon") is not None
        ]

        def _nearest_attraction_distance(hlat, hlon):
            if hlat is not None and hlon is not None and main_sights_with_coords:
                closest = min(
                    main_sights_with_coords,
                    key=lambda s: haversine_km(float(hlat), float(hlon), s[1], s[2]),
                )
                d_km = round(haversine_km(float(hlat), float(hlon), closest[1], closest[2]), 1)
                return f"{d_km} km from {closest[0]}"
            if hlat is not None and hlon is not None and clat is not None and clon is not None:
                d_km = round(haversine_km(float(hlat), float(hlon), float(clat), float(clon)), 1)
                return f"{d_km} km from {city_name} center"
            return "Check distance on Google Maps"

        def _add_hotel(h):
            k = re.sub(r"[^a-z0-9]", "", h["name"].lower())
            if not k or k in seen_hotels or _is_noisy_title(h["name"]):
                return
            seen_hotels.add(k)
            raw_hotels.append(h)

        # 1) Google Places Hotels
        for gp in google_buckets["hotels"]:
            nm = (gp.get("displayName") or {}).get("text") or ""
            loc = gp.get("location") or {}
            glat, glon = loc.get("latitude"), loc.get("longitude")
            dist_c = _nearest_attraction_distance(glat, glon)
            p_lvl = str(gp.get("priceLevel") or "").strip()
            acc_type = _classify_hotel_type(
                nm,
                str(gp.get("types") or ""),
                str((gp.get("primaryTypeDisplayName") or {}).get("text") or ""),
                price_level=p_lvl,
            )
            rating_val = gp.get("rating")
            rating_cnt = gp.get("userRatingCount")
            rating_txt = f"{rating_val} ★ ({rating_cnt} reviews)" if rating_val else "Check reviews on booking site"
            price_txt = _format_google_price_level(p_lvl) if p_lvl else CHECK_PRICE_TEXT
            if price_txt == UNAVAILABLE_TEXT:
                price_txt = CHECK_PRICE_TEXT
            hotel_fb_map = {
                "Luxury Hotels": "luxury",
                "Resorts": "resort",
                "Homestays": "homestay",
                "Budget Hotels": "budget",
                "Mid-Range Hotels": "midrange",
            }
            gp_hotel_photo = _google_photo_proxy_url(gp, fallback=hotel_fb_map.get(acc_type, "hotel"))
            fb_stay_url, fb_stay_label = _pick_stay_fallback(nm, acc_type, len(raw_hotels))
            _add_hotel({
                "name": nm,
                "image_url": gp_hotel_photo or fb_stay_url,
                "fallback_image": fb_stay_url,
                "has_verified_photo": bool(gp_hotel_photo),
                "photo_credit": "Google Places Photo" if gp_hotel_photo else fb_stay_label,
                "location": gp.get("formattedAddress") or city_name,
                "distance_from_center": dist_c,
                "short_description": ((gp.get("editorialSummary") or {}).get("text") or f"{acc_type} accommodation in {city_name}."),
                "price_per_night": price_txt,
                "rating_display": rating_txt,
                "accommodation_type": acc_type,
                "google_maps_url": gp.get("googleMapsUri") or _build_gmaps_place_url(nm, city_name, glat, glon),
                "official_website": gp.get("websiteUri") or "",
                "lat": glat,
                "lon": glon,
                "is_live_api": True,
                "source": "Google Places API",
            })

        # 2) Wikivoyage {{sleep}} listings (with Budget / Mid-range / Splurge subsections!)
        for wv in wv_listings:
            if wv["_kind"] != "sleep":
                continue
            nm = wv.get("name", "")
            content = wv.get("content") or ""
            acc_type = _classify_hotel_type(nm, "", content, sleep_tier=wv.get("_sleep_tier", ""))
            try:
                wlat = float(wv["lat"]) if wv.get("lat") else None
                wlon = float(wv["long"]) if wv.get("long") else None
            except ValueError:
                wlat, wlon = None, None
            dist_c = _nearest_attraction_distance(wlat, wlon)
            raw_price = wv.get("price") or ""
            price_txt = (raw_price[:95] + "...") if len(raw_price) > 95 else raw_price
            fb_stay_url, fb_stay_label = _pick_stay_fallback(nm, acc_type, len(raw_hotels))
            _add_hotel({
                "name": nm,
                "image_url": fb_stay_url,
                "fallback_image": fb_stay_url,
                "has_verified_photo": False,
                "photo_credit": fb_stay_label,
                "location": wv.get("address") or wv.get("directions") or city_name,
                "distance_from_center": dist_c,
                "short_description": (content[:200] + "..." if len(content) > 200 else content) or f"{acc_type} listed in {city_name} travel guide.",
                "price_per_night": f"{price_txt} (guide reference — check live availability)" if price_txt else CHECK_PRICE_TEXT,
                "rating_display": "Check reviews on booking site",
                "accommodation_type": acc_type,
                "google_maps_url": _build_gmaps_place_url(nm, city_name, wlat, wlon),
                "official_website": wv.get("url") or "",
                "lat": wlat,
                "lon": wlon,
                "is_live_api": True,
                "source": "Wikivoyage Travel Guide",
                "_wiki_file_title": (wv.get("image") or "").strip(),
                "_wiki_page_title": (wv.get("wikipedia") or "").strip(),
                "_wikidata_qid": (wv.get("wikidata") or "").strip(),
            })

        # 3) OpenStreetMap Photon Real Stays (Hotels, Resorts, Homestays/Guest Houses, Hostels)
        for ph in photon_buckets["stays"]:
            if ph["osm_value"] not in ("hotel", "resort", "hostel", "guest_house", "motel", "chalet", "apartment"):
                continue
            acc_type = _classify_hotel_type(ph["name"], ph["osm_value"])
            dist_c = _nearest_attraction_distance(ph.get("lat"), ph.get("lon"))
            fb_stay_url, fb_stay_label = _pick_stay_fallback(ph["name"], acc_type, len(raw_hotels))
            _add_hotel({
                "name": ph["name"],
                "image_url": fb_stay_url,
                "fallback_image": fb_stay_url,
                "has_verified_photo": False,
                "photo_credit": fb_stay_label,
                "location": ph["location"],
                "distance_from_center": dist_c,
                "short_description": f"{acc_type} located in {ph['location']}, verified via OpenStreetMap.",
                "price_per_night": CHECK_PRICE_TEXT,
                "rating_display": "Check reviews on booking site",
                "accommodation_type": acc_type,
                "google_maps_url": _build_gmaps_place_url(ph["name"], city_name, ph["lat"], ph["lon"]),
                "official_website": "",
                "lat": ph["lat"],
                "lon": ph["lon"],
                "is_live_api": True,
                "source": "OpenStreetMap Photon",
            })

        # 4) Include project demo benchmark hotels only as clearly labelled indicative estimates
        for dh in DEMO_HOTELS:
            if dh["destination"].lower() != canonical_demo:
                continue
            tier_map = {"Budget": "Budget Hotels", "Moderate": "Mid-Range Hotels", "Premium": "Luxury Hotels"}
            acc_type = _classify_hotel_type(dh["name"], "", dh["description"], sleep_tier=tier_map.get(dh["category"], "Mid-Range Hotels"))
            fb_stay_url, fb_stay_label = _pick_stay_fallback(dh["name"], acc_type, len(raw_hotels))
            _add_hotel({
                "name": dh["name"],
                "image_url": fb_stay_url,
                "fallback_image": fb_stay_url,
                "has_verified_photo": False,
                "photo_credit": fb_stay_label,
                "location": f"{dh['area']}, {dh['destination']}",
                "distance_from_center": f"Near {dh['area']} tourist belt (indicative)",
                "short_description": dh["description"],
                "price_per_night": f"~₹{dh['price_per_night']}/night (budget estimate — check provider for live rates)",
                "rating_display": f"{dh['rating']} ★ (sample benchmark)",
                "accommodation_type": acc_type,
                "google_maps_url": _build_gmaps_place_url(dh["name"], dh["destination"]),
                "official_website": "",
                "lat": None,
                "lon": None,
                "is_live_api": False,
                "source": "Budget Reference Stay",
            })

        _enrich_hotels_with_verified_photos(raw_hotels, city_name)

        # --- Build Famous Food Shops & Restaurants Pool ---
        raw_food = []
        seen_food = set()

        def _add_food(fd):
            k = re.sub(r"[^a-z0-9]", "", fd["name"].lower())
            if not k or k in seen_food or _is_noisy_title(fd["name"]):
                return
            seen_food.add(k)
            raw_food.append(fd)

        # 1) Google Places Dish Shops & Restaurants (live Google ratings, photos, addresses)
        for gp in google_buckets["dish_shops"] + google_buckets["restaurants"]:
            nm = (gp.get("displayName") or {}).get("text") or ""
            loc = gp.get("location") or {}
            glat, glon = loc.get("latitude"), loc.get("longitude")
            summary = ((gp.get("editorialSummary") or {}).get("text") or "").strip()
            ptype = ((gp.get("primaryTypeDisplayName") or {}).get("text") or "Restaurant").strip()
            inferred_spec = gp.get("_dish_speciality") or _infer_dish_speciality(nm, f"{summary} {ptype}", dish_specs_initial)
            v_type = "Cafe" if "cafe" in nm.lower() or "coffee" in nm.lower() or "bakery" in ptype.lower() else ("Street Food & Snacks" if "fast" in ptype.lower() or "street" in nm.lower() or gp.get("_dish_speciality") else "Restaurant")
            rating_val = gp.get("rating")
            rating_cnt = gp.get("userRatingCount")
            full_addr = gp.get("formattedAddress") or city_name
            area_guess = full_addr.split(",")[0].strip() if "," in full_addr else city_name
            gp_photo = _google_photo_proxy_url(gp, fallback="food")
            is_veg = ("veg" in f"{nm} {summary} {ptype}".lower()) and not any(
                nv in f"{nm} {summary}".lower() for nv in ("non-veg", "seafood", "steak", "mutton", "chicken", "fish")
            )
            _add_food({
                "name": nm,
                "image_url": gp_photo or _fallback_image_for("food"),
                "fallback_image": _fallback_image_for("food"),
                "has_verified_photo": bool(gp_photo),
                "photo_credit": "Google Places Photo" if gp_photo else "Food Category Fallback",
                "is_curated_example": False,
                "location": full_addr,
                "area": area_guess,
                "food_speciality": inferred_spec or ptype,
                "cuisine": ptype,
                "famous_dishes": (f"Known for {inferred_spec}. {summary}".strip() if inferred_spec else (summary or UNAVAILABLE_TEXT)),
                "price_range": _format_google_price_level(gp.get("priceLevel")),
                "rating": f"{rating_val} ★ ({rating_cnt} reviews)" if rating_val else "Check reviews on Google Maps",
                "rating_num": float(rating_val) if rating_val else 0.0,
                "vegetarian_options": "Pure Vegetarian / Veg options noted" if is_veg else "Check venue menu for vegetarian choices",
                "is_veg_friendly": is_veg,
                "venue_type": v_type,
                "google_maps_url": gp.get("googleMapsUri") or _build_gmaps_place_url(nm, city_name, glat, glon),
                "lat": glat,
                "lon": glon,
                "is_indoor": v_type != "Street Food & Snacks",
                "source": "Google Places API",
            })

        # 2) OpenStreetMap Nominatim Real Dish-Specific Shops & Stalls (free live API fallback)
        for nshop in nominatim_dish_shops:
            _add_food(nshop)

        # 3) Wikivoyage {{eat}} and {{drink}} listings (authentic cuisines & dishes!)
        for wv in wv_listings:
            if wv["_kind"] not in ("eat", "drink"):
                continue
            nm = wv.get("name", "")
            content = wv.get("content") or ""
            try:
                wlat = float(wv["lat"]) if wv.get("lat") else None
                wlon = float(wv["long"]) if wv.get("long") else None
            except ValueError:
                wlat, wlon = None, None
            inferred_spec = _infer_dish_speciality(nm, content, dish_specs_initial)
            v_type = (
                "Cafe"
                if any(w in (nm + " " + content).lower() for w in ("cafe", "bakery", "coffee", "tea"))
                else ("Street Food & Snacks" if any(w in content.lower() for w in ("street", "stall", "chaat", "snack")) else "Restaurant")
            )
            low_wv_txt = f"{nm} {content}".lower()
            is_veg = any(w in low_wv_txt for w in ("vegetarian", "pure veg", "thali", "idli", "dosa", "sweets", "chaat", "kake di hatti", "haldiram")) and not any(
                nv in low_wv_txt for nv in ("meat", "mutton", "seafood", "beef", "pork", "kebab lane")
            )
            veg_txt = "Vegetarian options noted in guide" if is_veg else "Check menu with venue"
            addr_val = wv.get("address") or wv.get("directions") or city_name
            _add_food({
                "name": nm,
                "image_url": _fallback_image_for("food"),
                "fallback_image": _fallback_image_for("food"),
                "has_verified_photo": False,
                "photo_credit": "Food Category Fallback",
                "is_curated_example": False,
                "location": addr_val,
                "area": addr_val.split(",")[0].strip() if "," in addr_val else city_name,
                "food_speciality": inferred_spec or (f"Local {city_name} Cuisine" if wv["_kind"] == "eat" else "Tea, Coffee & Drinks"),
                "cuisine": f"Local {city_name} Dining" if wv["_kind"] == "eat" else "Cafe & Refreshments",
                "famous_dishes": (content[:160] + "..." if len(content) > 160 else content) or UNAVAILABLE_TEXT,
                "price_range": wv.get("price") or CHECK_PRICE_TEXT,
                "rating": "Check reviews on Google Maps",
                "rating_num": 0.0,
                "vegetarian_options": veg_txt,
                "is_veg_friendly": is_veg,
                "venue_type": v_type,
                "google_maps_url": _build_gmaps_place_url(nm, city_name, wlat, wlon),
                "lat": wlat,
                "lon": wlon,
                "is_indoor": True,
                "source": "Wikivoyage Travel Guide",
                "_wiki_file_title": (wv.get("image") or "").strip(),
                "_wiki_page_title": (wv.get("wikipedia") or "").strip(),
                "_wikidata_qid": (wv.get("wikidata") or "").strip(),
            })

        # 4) OpenStreetMap Photon Restaurants / Cafes / Bakeries
        for ph in photon_buckets["food"]:
            if ph["osm_value"] not in ("restaurant", "cafe", "fast_food", "bakery", "food_court", "ice_cream", "pub", "bar"):
                continue
            inferred_spec = _infer_dish_speciality(ph["name"], ph["osm_value"], dish_specs_initial)
            v_type = (
                "Cafe"
                if ph["osm_value"] in ("cafe", "bakery", "ice_cream")
                else ("Street Food & Snacks" if ph["osm_value"] in ("fast_food", "food_court") else "Restaurant")
            )
            nm_low = ph["name"].lower()
            is_veg = any(w in nm_low for w in ("veg", "udupi", "tiffin", "bhavan", "sagar", "bhojanalaya", "sweets", "mithai", "farsan")) and not any(
                nv in nm_low for nv in ("chicken", "mutton", "seafood", "fish", "kebab", "bbq")
            )
            veg_txt = "Vegetarian-friendly / Pure Veg" if is_veg else "Check menu with venue"
            _add_food({
                "name": ph["name"],
                "image_url": _fallback_image_for("food"),
                "fallback_image": _fallback_image_for("food"),
                "has_verified_photo": False,
                "photo_credit": "Food Category Fallback",
                "is_curated_example": False,
                "location": f"{ph['location']} ({ph['distance_km']} km from center)",
                "area": ph["location"],
                "food_speciality": inferred_spec or ph["osm_value"].replace("_", " ").title(),
                "cuisine": ph["osm_value"].replace("_", " ").title(),
                "famous_dishes": f"Matches {inferred_spec}" if inferred_spec else UNAVAILABLE_TEXT,
                "price_range": CHECK_PRICE_TEXT,
                "rating": "Check reviews on Google Maps",
                "rating_num": 0.0,
                "vegetarian_options": veg_txt,
                "is_veg_friendly": is_veg,
                "venue_type": v_type,
                "google_maps_url": _build_gmaps_place_url(ph["name"], city_name, ph["lat"], ph["lon"]),
                "lat": ph["lat"],
                "lon": ph["lon"],
                "is_indoor": ph["osm_value"] != "fast_food",
                "source": "OpenStreetMap Photon",
            })

        # 5) Demo restaurants as regional traditional dishes fallback when matching demo city
        for dr in DEMO_RESTAURANTS:
            if dr["destination"].lower() != canonical_demo:
                continue
            inferred_spec = _infer_dish_speciality(dr["name"], f"{dr['cuisine']} {dr['description']}", dish_specs_initial)
            v_type = "Cafe" if "cafe" in dr["name"].lower() or "bakery" in dr["cuisine"].lower() else ("Street Food & Snacks" if "street" in dr["cuisine"].lower() or "market" in dr["location"].lower() else "Restaurant")
            is_veg = ("veg" in dr["cuisine"].lower() or "south indian" in dr["cuisine"].lower()) and "seafood" not in dr["cuisine"].lower()
            _add_food({
                "name": dr["name"],
                "image_url": _fallback_image_for("food"),
                "fallback_image": _fallback_image_for("food"),
                "has_verified_photo": False,
                "photo_credit": "Food Category Fallback",
                "is_curated_example": True,
                "location": f"{dr['location']}, {dr['destination']}",
                "area": dr["location"],
                "food_speciality": inferred_spec or dr["cuisine"],
                "cuisine": dr["cuisine"],
                "famous_dishes": dr["description"],
                "price_range": f"~₹{dr['approximate_cost']}/person (locally curated example)",
                "rating": "Check reviews on Google Maps",
                "rating_num": 0.0,
                "vegetarian_options": "Vegetarian options commonly available" if "seafood" not in dr["cuisine"].lower() else "Seafood & select veg dishes",
                "is_veg_friendly": is_veg,
                "venue_type": v_type,
                "google_maps_url": _build_gmaps_place_url(dr["name"], dr["destination"]),
                "lat": None,
                "lon": None,
                "is_indoor": dr.get("is_indoor", True),
                "source": "Locally Curated Example (Not live listing)",
            })

        _enrich_restaurants_with_verified_photos(raw_food, city_name, state_name)

        def _food_sort_key(item):
            src = item.get("source", "")
            tier = (
                3 if src == "Google Places API"
                else (2 if src == "OpenStreetMap Nominatim"
                else (1 if "Curated Example" not in src else 0))
            )
            return (
                tier,
                1 if item.get("has_verified_photo") else 0,
                item.get("rating_num", 0.0),
                1 if item.get("food_speciality") else 0,
            )

        raw_food.sort(key=_food_sort_key, reverse=True)

        # --- Build Things To Do (across all 8 required activity categories) ---
        raw_things = []
        seen_things = set()

        def _add_thing(th):
            k = re.sub(r"[^a-z0-9]", "", th["title"].lower())
            if not k or k in seen_things:
                return
            seen_things.add(k)
            raw_things.append(th)

        for gp in google_buckets["things"]:
            nm = (gp.get("displayName") or {}).get("text") or ""
            loc = gp.get("location") or {}
            glat, glon = loc.get("latitude"), loc.get("longitude")
            summary = ((gp.get("editorialSummary") or {}).get("text") or "").strip()
            ptype = ((gp.get("primaryTypeDisplayName") or {}).get("text") or "Activity").strip()
            _, norm_cat = _infer_famous_type(nm, summary, ptype)
            _add_thing({
                "title": nm,
                "category": norm_cat,
                "description": summary or f"{ptype} in {city_name}.",
                "location": gp.get("formattedAddress") or city_name,
                "approximate_cost": _format_google_price_level(gp.get("priceLevel")),
                "google_maps_url": gp.get("googleMapsUri") or _build_gmaps_place_url(nm, city_name, glat, glon),
                "lat": glat,
                "lon": glon,
            })

        for wv in wv_listings:
            if wv["_kind"] not in ("do", "buy"):
                continue
            nm = wv.get("name", "")
            content = wv.get("content") or f"Explore {nm} in {city_name}."
            try:
                wlat = float(wv["lat"]) if wv.get("lat") else None
                wlon = float(wv["long"]) if wv.get("long") else None
            except ValueError:
                wlat, wlon = None, None
            blob = f"{nm} {content}".lower()
            if wv["_kind"] == "buy" or "shop" in blob or "market" in blob or "mall" in blob or "bazaar" in blob:
                cat = "Shopping"
            elif any(w in blob for w in ("paragliding", "trek", "rafting", "ski", "water sport", "cycling", "adventure")):
                cat = "Adventure"
            elif any(w in blob for w in ("temple", "museum", "heritage", "dance", "music", "festival", "art")):
                cat = "Cultural Activities"
            elif any(w in blob for w in ("night", "club", "pub", "bar", "lounge")):
                cat = "Nightlife & Entertainment"
            elif any(w in blob for w in ("photo", "sunset", "sunrise", "viewpoint", "scenic")):
                cat = "Photography Spots"
            elif any(w in blob for w in ("garden", "zoo", "park", "family", "kids")):
                cat = "Family-Friendly"
            elif any(w in blob for w in ("spa", "yoga", "hot spring", "relax", "cafe")):
                cat = "Relaxation & Leisure"
            else:
                cat = "Nature & Sightseeing"
            _add_thing({
                "title": nm,
                "category": cat,
                "description": content[:220] + ("..." if len(content) > 220 else ""),
                "location": wv.get("address") or wv.get("directions") or city_name,
                "approximate_cost": wv.get("price") or UNAVAILABLE_TEXT,
                "google_maps_url": _build_gmaps_place_url(nm, city_name, wlat, wlon),
                "lat": wlat,
                "lon": wlon,
            })

        # Derive Things To Do cleanly from real discovered attractions if Do listings were sparse
        for attr in raw_attractions:
            cat_map = {
                "Adventure": "Adventure",
                "Nature": "Nature & Sightseeing",
                "Beaches": "Relaxation & Leisure",
                "Shopping": "Shopping",
                "Nightlife": "Nightlife & Entertainment",
                "History": "Photography Spots",
                "Culture": "Cultural Activities",
                "Food": "Cultural Activities",
            }
            act_cat = cat_map.get(attr["category"], "Nature & Sightseeing")
            if "garden" in attr["name"].lower() or "park" in attr["name"].lower() or "fantasy" in attr["name"].lower():
                act_cat = "Family-Friendly"
            _add_thing({
                "title": f"Explore {attr['name']}",
                "category": act_cat,
                "description": attr["short_description"],
                "location": attr["location"],
                "approximate_cost": attr["entry_fee"],
                "google_maps_url": attr["google_maps_url"],
                "lat": attr.get("lat"),
                "lon": attr.get("lon"),
            })

        # Derive Local Experiences (markets, hidden gems, heritage quarters, waterfalls, culinary lanes)
        local_experiences = []
        for attr in raw_attractions:
            if attr["is_hidden_gem"] or attr["famous_type"] in (
                "Shopping Street & Market",
                "Cultural Experience",
                "Culinary Hub",
                "Museum",
                "Lake & Waterfall",
            ) or attr["category"] in ("Culture", "Shopping", "Food", "Nature"):
                local_experiences.append({
                    "name": attr["name"],
                    "category": attr["famous_type"],
                    "location": attr["location"],
                    "why_worth_visiting": attr["why_famous"],
                    "best_time": attr["best_time_to_visit"],
                    "image_url": attr["image_url"],
                    "fallback_image": attr["fallback_image"],
                    "google_maps_url": attr["google_maps_url"],
                    "lat": attr.get("lat"),
                    "lon": attr.get("lon"),
                })

        famous_local_food = _resolve_famous_food_dishes(city_name, state_name, restaurants_list=raw_food)

        base_bundle = {
            "destination": city_name,
            "state": state_name,
            "center_coords": {"lat": clat, "lon": clon} if clat is not None else None,
            "attractions": raw_attractions[:18],
            "hotels": raw_hotels[:40],
            "famous_local_food": famous_local_food,
            "food_highlights": wv_eat_summary,
            "restaurants": raw_food[:30],
            "things_to_do": raw_things[:16],
            "local_experiences": local_experiences[:10],
            "api_sources": api_sources,
        }
        _DESTINATION_CACHE[cache_key] = (now, base_bundle)

    # Dynamically personalize booking dates, directions origin, and Open-Meteo weather notes (outside cache!)
    orig_str = " ".join(str(origin or "").split()).strip() or city_name
    attractions_out = []
    famous_places_out = []
    for idx, item in enumerate(base_bundle["attractions"]):
        copy_item = dict(item)
        w_badge, w_note = _weather_note_for_item(copy_item["category"], weather_result)
        copy_item["weather_suitability"] = w_badge
        copy_item["weather_note"] = w_note
        copy_item["directions_url"] = _build_gmaps_dir_url(
            orig_str,
            copy_item["name"],
            copy_item.get("lat"),
            copy_item.get("lon"),
        )
        attractions_out.append(copy_item)
        famous_places_out.append({
            "name": copy_item["name"],
            "type_badge": "Hidden Gem" if copy_item["is_hidden_gem"] and idx >= 6 else copy_item["famous_type"],
            "location": copy_item["location"],
            "worth_visiting": copy_item["why_famous"],
            "image_url": copy_item["image_url"],
            "fallback_image": copy_item["fallback_image"],
            "google_maps_url": copy_item["google_maps_url"],
            "directions_url": copy_item["directions_url"],
            "weather_suitability": w_badge,
            "lat": copy_item.get("lat"),
            "lon": copy_item.get("lon"),
        })

    # Weather-aware sorting tweak: surface indoor picks cleanly if raining/storming
    w_cat = ((weather_result or {}).get("suggestions") or {}).get("weather_category", "clear")
    if (weather_result or {}).get("available") and w_cat in ("rainy", "storm"):
        attractions_out.sort(key=lambda a: (0 if a["category"].lower() in INDOOR_CATEGORIES else 1))

    hotels_raw_copy = []
    for h in base_bundle["hotels"]:
        copy_h = dict(h)
        copy_h["book_hotel_url"] = build_hotel_booking_url(
            copy_h["name"],
            city_name,
            start_date=start_date,
            end_date=end_date,
            travellers=travellers,
            official_website=copy_h.get("official_website"),
        )
        copy_h["google_hotels_url"] = _google_hotels_search_url(copy_h["name"], city_name)
        hotels_raw_copy.append(copy_h)

    hotels_ranked, hotel_budget_tier = _rank_hotels_by_budget(
        hotels_raw_copy,
        budget=budget,
        accommodation=accommodation,
        start_date=start_date,
        end_date=end_date,
        travellers=travellers,
    )
    hotels_out = hotels_ranked[:18]

    # Initial anchor hotel for computing distance from stay area to food shops
    anchor_hotel = next(
        (h for h in hotels_out if h.get("lat") is not None and h.get("lon") is not None),
        None,
    )
    anchor_name = anchor_hotel["name"] if anchor_hotel else f"{city_name} City Center"
    anchor_lat = anchor_hotel.get("lat") if anchor_hotel else (base_bundle.get("center_coords") or {}).get("lat")
    anchor_lon = anchor_hotel.get("lon") if anchor_hotel else (base_bundle.get("center_coords") or {}).get("lon")

    restaurants_out = []
    for r in base_bundle["restaurants"][:20]:
        copy_r = dict(r)
        if (
            copy_r.get("lat") is not None
            and copy_r.get("lon") is not None
            and anchor_lat is not None
            and anchor_lon is not None
        ):
            dist_km = round(haversine_km(float(anchor_lat), float(anchor_lon), float(copy_r["lat"]), float(copy_r["lon"])), 1)
            copy_r["distance_from_hotel_km"] = dist_km
            copy_r["distance_from_hotel_label"] = f"{dist_km} km from {anchor_name}"
        else:
            copy_r["distance_from_hotel_km"] = None
            copy_r["distance_from_hotel_label"] = f"Near {copy_r.get('area') or city_name} (check map)"
        copy_r["directions_url"] = _build_gmaps_dir_url(
            anchor_name if anchor_hotel else orig_str,
            copy_r["name"],
            copy_r.get("lat"),
            copy_r.get("lon"),
            origin_lat=anchor_lat,
            origin_lon=anchor_lon,
        )
        copy_r["filter_category"] = (
            f"{copy_r.get('venue_type', 'Restaurant')} Vegetarian"
            if copy_r.get("is_veg_friendly")
            else copy_r.get("venue_type", "Restaurant")
        )
        restaurants_out.append(copy_r)

    things_out = []
    for th in base_bundle["things_to_do"]:
        copy_th = dict(th)
        w_badge, w_note = _weather_note_for_item(copy_th["category"], weather_result)
        copy_th["weather_suitability"] = w_badge
        copy_th["weather_note"] = w_note
        things_out.append(copy_th)

    weather_advice = ""
    if (weather_result or {}).get("available"):
        sugg = weather_result.get("suggestions") or {}
        if w_cat in ("rainy", "storm"):
            weather_advice = "Rain/Storm forecast: prioritizing indoor museums, temples, heritage interiors, and covered markets."
        elif w_cat == "very_hot":
            weather_advice = "Hot weather forecast: schedule outdoor gardens, beaches, and hills early morning or evening; enjoy indoor lunch/museums midday."
        else:
            weather_advice = sugg.get("suitability_message") or "Clear weather forecast: great conditions for outdoor landmarks, scenic viewpoints, and walking markets."

    return {
        "destination": city_name,
        "state": state_name,
        "is_state_input": is_state_input,
        "state_prompt": state_prompt,
        "state_city_choices": state_city_choices,
        "resolved_city_label": resolved_city_label,
        "center_coords": base_bundle.get("center_coords"),
        "tourist_attractions": attractions_out,
        "famous_places": famous_places_out,
        "local_experiences": [
            dict(e, directions_url=_build_gmaps_dir_url(orig_str, e["name"], e.get("lat"), e.get("lon")))
            for e in base_bundle["local_experiences"]
        ],
        "hotels": hotels_out,
        "hotel_budget_tier": hotel_budget_tier,
        "default_anchor_name": anchor_name,
        "famous_local_food": base_bundle.get("famous_local_food") or [],
        "food_highlights": base_bundle["food_highlights"] or f"Local specialties and popular dining spots around {resolved_city_label}.",
        "restaurants": restaurants_out,
        "things_to_do": things_out,
        "api_sources": base_bundle["api_sources"],
        "google_places_configured": bool(_get_places_api_key()),
        "weather_advice": weather_advice,
        "accommodation_categories": ["All", "Budget Hotels", "Mid-Range Hotels", "Luxury Hotels", "Resorts", "Homestays"],
        "food_categories": ["All", "Vegetarian", "Restaurant", "Cafe", "Street Food & Snacks"],
        "thing_categories": ["All", "Adventure", "Nature & Sightseeing", "Shopping", "Photography Spots", "Nightlife & Entertainment", "Cultural Activities", "Family-Friendly", "Relaxation & Leisure"],
    }
