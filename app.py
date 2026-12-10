from datetime import date, datetime, timedelta
from functools import wraps
import math
import os
import re
import sqlite3
from dotenv import load_dotenv
from flask import Flask, Response, flash, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from database.db import (
    create_user,
    delete_trip,
    get_trip_by_id,
    get_user_by_email,
    get_user_trip_stats,
    get_user_trips,
    init_db,
    save_trip,
    update_trip,
)
from services.budget_calculator import (
    calculate_trip_budget,
    get_default_fuel_price,
    get_default_mileage,
    normalize_transport_mode,
)
from services.destination_service import (
    fetch_cached_external_image_bytes,
    fetch_google_place_photo_bytes,
    get_destination_guide,
)
from services.itinerary_generator import generate_itinerary
from services.maps_service import attach_attractions_to_route, build_travel_route
from services.recommendation import get_recommendations
from services.weather_service import (
    attach_selected_places_weather,
    find_indian_place,
    get_route_and_destination_weather,
    get_weather_for_place,
    get_weather_suggestions,
    load_india_places,
    search_india_places,
)

# Load environment variables from local .env file if present
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# Create the Flask application instance
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Secret key is required to sign Flask session cookies securely
app.secret_key = (
    os.environ.get("SECRET_KEY")
    or os.environ.get("FLASK_SECRET_KEY")
    or "trip-planner-dev-secret-key"
)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Basic email format check
EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")

# Allowed options for the Dashboard & Create/Edit Trip form
ALLOWED_INTERESTS = [
    "Adventure",
    "Nature",
    "Beaches",
    "Historical Places",
    "Shopping",
    "Food",
    "Culture",
]
LEGACY_INTERESTS = set(ALLOWED_INTERESTS) | {"History", "Nightlife"}
ALLOWED_ACCOMMODATIONS = ["Budget", "Moderate", "Premium"]
ALLOWED_TRANSPORTS = ["Car", "Bike", "Bus", "Train", "Flight", "Cab"]
ACCEPTED_TRANSPORTS = set(ALLOWED_TRANSPORTS) | {"Bike / Two Wheeler", "Two Wheeler", "Walking"}

# Ensure the SQLite database tables exist on startup
init_db()


def login_required(view_func):
    """Protect routes so only logged-in users can access them."""
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return view_func(*args, **kwargs)

    return wrapped_view


def _default_trip_form_values():
    """Return blank trip form values prefilled with configurable fuel price default."""
    return {
        "origin": "",
        "destination": "",
        "start_date": "",
        "end_date": "",
        "travellers": "",
        "budget": "",
        "interests": [],
        "accommodation": "",
        "transport": "",
        "vehicle_mileage": "",
        "fuel_price": str(get_default_fuel_price()),
    }


def validate_trip_form(form):
    """Validate and sanitize Dashboard & Create/Edit Trip form inputs. Returns (trip_data, form_values, error)."""
    origin = " ".join(form.get("origin", "").split())
    destination = " ".join(form.get("destination", "").split())
    start_date_str = form.get("start_date", "").strip()
    end_date_str = form.get("end_date", "").strip()
    travellers_str = form.get("travellers", "").strip()
    budget_str = form.get("budget", "").strip()
    interests = [item for item in form.getlist("interests") if item in LEGACY_INTERESTS]
    accommodation = form.get("accommodation", "").strip()
    raw_transport = form.get("transport", "").strip()
    transport = normalize_transport_mode(raw_transport) if raw_transport in ACCEPTED_TRANSPORTS else ""
    mileage_str = form.get("vehicle_mileage", "").strip()
    fuel_price_str = form.get("fuel_price", "").strip()

    form_values = {
        "origin": origin,
        "destination": destination,
        "start_date": start_date_str,
        "end_date": end_date_str,
        "travellers": travellers_str,
        "budget": budget_str,
        "interests": interests,
        "accommodation": accommodation,
        "transport": transport or raw_transport,
        "vehicle_mileage": mileage_str,
        "fuel_price": fuel_price_str or str(get_default_fuel_price()),
    }

    if not origin or not destination or not start_date_str or not end_date_str or not travellers_str or not budget_str:
        return None, form_values, "Please fill in all required trip fields including From and To locations."

    if len(origin) > 100 or len(destination) > 100:
        return None, form_values, "Origin and destination must each be 100 characters or fewer."

    if not re.search(r"[A-Za-z]{2,}", origin) or not re.search(r"[A-Za-z]{2,}", destination):
        return None, form_values, "Please enter valid place names for both Origin and Destination."

    orig_place = find_indian_place(origin)
    dest_place = find_indian_place(destination)
    orig_canonical = (orig_place["place_name"] if orig_place else origin.split(",")[0]).strip().lower()
    dest_canonical = (dest_place["place_name"] if dest_place else destination.split(",")[0]).strip().lower()
    if origin.lower() == destination.lower() or orig_canonical == dest_canonical:
        return None, form_values, "Origin and destination cannot be the same location."

    try:
        start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
        end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
    except ValueError:
        return None, form_values, "Please enter valid start and end dates."

    if start_date < date.today():
        return None, form_values, "Start date cannot be in the past."

    if end_date < start_date:
        return None, form_values, "End date cannot be before start date."

    try:
        travellers = int(travellers_str)
    except ValueError:
        return None, form_values, "Number of travellers must be a valid whole number."

    if travellers < 1 or travellers > 100:
        return None, form_values, "Number of travellers must be between 1 and 100."

    try:
        budget_value = float(budget_str)
    except ValueError:
        return None, form_values, "Total budget must be a valid number."

    if not math.isfinite(budget_value) or budget_value < 1:
        return None, form_values, "Total budget must be at least ₹1."

    if not interests:
        return None, form_values, "Please select at least one interest."

    if accommodation not in ALLOWED_ACCOMMODATIONS:
        return None, form_values, "Please select an accommodation preference."

    if not transport:
        return None, form_values, "Please select a transport preference."

    vehicle_mileage = None
    fuel_price = None
    if transport in ("Car", "Bike"):
        if mileage_str:
            try:
                parsed_mileage = float(mileage_str)
            except ValueError:
                return None, form_values, "Vehicle mileage must be a valid positive number (km per litre)."
            if not math.isfinite(parsed_mileage) or parsed_mileage <= 0 or parsed_mileage > 200:
                return None, form_values, "Vehicle mileage must be between 1 and 200 km/L."
            vehicle_mileage = round(parsed_mileage, 2)
        else:
            vehicle_mileage = get_default_mileage(transport)

        if fuel_price_str:
            try:
                parsed_fuel = float(fuel_price_str)
            except ValueError:
                return None, form_values, "Fuel price must be a valid positive number (₹/L)."
            if not math.isfinite(parsed_fuel) or parsed_fuel <= 0 or parsed_fuel > 500:
                return None, form_values, "Fuel price per litre must be between ₹1 and ₹500."
            fuel_price = round(parsed_fuel, 2)
        else:
            fuel_price = get_default_fuel_price()

    formatted_budget = int(budget_value) if budget_value.is_integer() else round(budget_value, 2)

    trip_data = {
        "origin": origin,
        "destination": destination,
        "start_date": start_date.strftime("%Y-%m-%d"),
        "end_date": end_date.strftime("%Y-%m-%d"),
        "travellers": travellers,
        "budget": formatted_budget,
        "interests": interests,
        "accommodation": accommodation,
        "transport": transport,
        "vehicle_mileage": vehicle_mileage,
        "fuel_price": fuel_price,
    }
    return trip_data, form_values, None


def _compute_trip_context(trip):
    """Compute route (FROM -> TO), route+day-wise weather, and destination recommendations."""
    origin = trip.get("origin")
    destination = trip.get("destination")
    start_date = trip.get("start_date")
    end_date = trip.get("end_date")
    transport = trip.get("transport", "Car")

    route_result = build_travel_route(
        destination=destination,
        recommendations=None,
        transport_preference=transport,
        origin=origin,
    )
    weather_result = get_route_and_destination_weather(
        origin_name=origin,
        destination_name=destination,
        start_date=start_date,
        end_date=end_date,
        route_result=route_result,
    )
    rec_result = get_recommendations(
        destination=destination,
        interests=trip.get("interests"),
        budget=trip.get("budget"),
        travellers=trip.get("travellers", 1),
        weather_result=weather_result,
    )
    route_result = attach_attractions_to_route(
        route_result,
        recommendations=rec_result["recommendations"],
        weather_result=weather_result,
    )
    if weather_result.get("available") and rec_result["recommendations"]:
        weather_result = dict(weather_result)
        weather_result["suggestions"] = get_weather_suggestions(
            weather_result["weather"],
            destination,
            recommendations=rec_result["recommendations"],
        )
    if rec_result["recommendations"] or trip.get("selected_places"):
        weather_result = attach_selected_places_weather(
            weather_result,
            rec_result["recommendations"],
            start_date,
            end_date,
            extra_places=trip.get("selected_places"),
        )
    return route_result, weather_result, rec_result


def _get_weather_and_recs(trip):
    """Fetch destination weather first and pass it into content-based recommendations."""
    _route_res, weather_result, rec_result = _compute_trip_context(trip)
    return weather_result, rec_result


def _build_trip_pipeline(trip, variant=0):
    """Run route, weather, recommendations, live destination guide, budget, and itinerary safely."""
    route_result, weather_result, rec_result = _compute_trip_context(trip)
    destination_guide = get_destination_guide(
        destination=trip.get("destination"),
        origin=trip.get("origin"),
        start_date=trip.get("start_date"),
        end_date=trip.get("end_date"),
        budget=trip.get("budget"),
        accommodation=trip.get("accommodation", "Moderate"),
        travellers=trip.get("travellers", 1),
        interests=trip.get("interests"),
        weather_result=weather_result,
        route_result=route_result,
    )
    if not rec_result["recommendations"] and destination_guide.get("tourist_attractions"):
        route_result = attach_attractions_to_route(
            route_result,
            recommendations=destination_guide["tourist_attractions"][:6],
            weather_result=weather_result,
        )
    budget_summary = calculate_trip_budget(
        trip,
        rec_result["recommendations"],
        route_distance_km=route_result.get("distance_km"),
    )
    plan = generate_itinerary(
        trip_details=trip,
        recommendations_result=rec_result,
        budget_summary=budget_summary,
        weather_result=weather_result,
        route_result=route_result,
        variant=variant,
        destination_guide=destination_guide,
    )
    return {
        "rec_result": rec_result,
        "destination_guide": destination_guide,
        "budget_summary": budget_summary,
        "weather_result": weather_result,
        "route_result": route_result,
        "plan": plan,
    }


def _summarize_route_for_storage(route_result):
    """Build a compact JSON-serializable route snapshot for saving in SQLite."""
    if not route_result:
        return None
    return {
        "origin": route_result.get("origin"),
        "destination": route_result.get("destination"),
        "route_available": bool(route_result.get("route_available")),
        "distance_km": route_result.get("distance_km"),
        "duration": route_result.get("duration"),
        "travel_mode": route_result.get("travel_mode"),
        "transport_label": route_result.get("transport_label"),
        "route_summary": route_result.get("route_summary"),
        "suggested_stops": [s.get("place_name") for s in (route_result.get("suggested_stops") or [])],
    }


def _summarize_itinerary_for_storage(plan):
    """Build a compact JSON-serializable itinerary snapshot for saving in SQLite."""
    return {
        "days": plan.get("days", 1),
        "primary_hotel": plan["primary_hotel"]["name"] if plan.get("primary_hotel") else None,
        "restaurants": [r["name"] for r in (plan.get("restaurants") or [])[:3]],
        "daily_titles": [
            {
                "day": d["day_number"],
                "slots": [s["title"] for s in d.get("slots", [])],
            }
            for d in (plan.get("daily_plan") or [])
        ],
    }


@app.route("/")
def home():
    """Render the home page."""
    return render_template("index.html")


@app.route("/healthz")
def healthz():
    """Lightweight health check endpoint for cloud hosting (Render)."""
    return jsonify({"status": "ok"}), 200


@app.route("/register", methods=["GET", "POST"])
def register():
    """Handle user registration with validation and password hashing."""
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    error = None
    name = ""
    email = ""

    if request.method == "POST":
        name = " ".join(request.form.get("name", "").split())
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not name or not email or not password or not confirm_password:
            error = "All fields are required."
        elif not EMAIL_REGEX.match(email):
            error = "Please enter a valid email address."
        elif password != confirm_password:
            error = "Password and confirm password do not match."
        else:
            try:
                if get_user_by_email(email) is not None:
                    error = "An account with this email already exists."
                else:
                    hashed_password = generate_password_hash(password)
                    created = create_user(name, email, hashed_password)
                    if created:
                        flash("Registration successful! Please log in.", "success")
                        return redirect(url_for("login"))
                    error = "An account with this email already exists."
            except sqlite3.Error:
                error = "Unable to complete registration right now. Please try again."

    return render_template("register.html", error=error, name=name, email=email)


@app.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate an existing user and start a Flask session."""
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    error = None
    email = ""

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            error = "Please enter both email and password."
        else:
            try:
                user = get_user_by_email(email)
            except sqlite3.Error:
                user = None
                error = "Unable to sign in right now. Please try again."

            if error is None:
                if user is not None and check_password_hash(user["password"], password):
                    session.clear()
                    session["user_id"] = user["id"]
                    session["user_name"] = user["name"]
                    session["user_email"] = user["email"]
                    return redirect(url_for("dashboard"))
                error = "Invalid email or password."

    return render_template("login.html", error=error, email=email)


@app.route("/logout")
def logout():
    """Clear the user session and redirect to the home page."""
    session.clear()
    flash("You have been logged out successfully.", "info")
    return redirect(url_for("home"))


@app.route("/dashboard", methods=["GET", "POST"])
@login_required
def dashboard():
    """Display the protected user dashboard with interactive FROM -> TO trip form and stats."""
    error = None
    form_values = _default_trip_form_values()

    if request.method == "POST":
        trip_data, form_values, error = validate_trip_form(request.form)
        if trip_data is not None:
            session["current_trip"] = trip_data
            session["itinerary_variant"] = 0
            session.pop("active_saved_trip_id", None)
            return redirect(url_for("itinerary"))
    else:
        if request.args.get("origin"):
            form_values["origin"] = " ".join(request.args.get("origin", "").split())
        if request.args.get("destination"):
            form_values["destination"] = " ".join(request.args.get("destination", "").split())

    try:
        stats = get_user_trip_stats(session["user_id"])
    except sqlite3.Error:
        stats = {"total_trips": 0, "recent_trip": None}

    return render_template(
        "dashboard.html",
        user_name=session.get("user_name", "Traveler"),
        stats=stats,
        has_active_trip=bool(session.get("current_trip")),
        error=error,
        form_values=form_values,
        interests_options=ALLOWED_INTERESTS,
        accommodation_options=ALLOWED_ACCOMMODATIONS,
        transport_options=ALLOWED_TRANSPORTS,
        india_places=load_india_places(),
        editing_trip=None,
        default_fuel_price=get_default_fuel_price(),
        default_car_mileage=get_default_mileage("Car"),
        default_bike_mileage=get_default_mileage("Bike"),
    )


@app.route("/explore")
def explore_places():
    """Browse India-wide destinations by search query or state for easy trip planning."""
    query = " ".join(request.args.get("q", "").split())
    selected_state = " ".join(request.args.get("state", "").split())
    all_places = load_india_places()
    states = sorted({p["state"] for p in all_places if p.get("state")})

    if query:
        places = search_india_places(query, limit=60)
    else:
        places = list(all_places)

    if selected_state:
        places = [p for p in places if p.get("state", "").lower() == selected_state.lower()]

    return render_template(
        "explore.html",
        places=places[:60],
        total_places=len(all_places),
        states=states,
        query=query,
        selected_state=selected_state,
    )


@app.route("/create-trip", methods=["GET", "POST"])
@login_required
def create_trip():
    """Display and validate the Create New Trip form for logged-in users."""
    error = None
    form_values = _default_trip_form_values()

    if request.method == "POST":
        trip_data, form_values, error = validate_trip_form(request.form)
        if trip_data is not None:
            session["current_trip"] = trip_data
            session["itinerary_variant"] = 0
            session.pop("active_saved_trip_id", None)
            return redirect(url_for("itinerary"))
    else:
        if request.args.get("origin"):
            form_values["origin"] = " ".join(request.args.get("origin", "").split())
        if request.args.get("destination"):
            form_values["destination"] = " ".join(request.args.get("destination", "").split())

    return render_template(
        "create_trip.html",
        error=error,
        form_values=form_values,
        interests_options=ALLOWED_INTERESTS,
        accommodation_options=ALLOWED_ACCOMMODATIONS,
        transport_options=ALLOWED_TRANSPORTS,
        editing_trip=None,
        india_places=load_india_places(),
        default_fuel_price=get_default_fuel_price(),
        default_car_mileage=get_default_mileage("Car"),
        default_bike_mileage=get_default_mileage("Bike"),
    )


@app.route("/api/places")
@login_required
def api_search_places():
    """Return matching destinations from the India-wide dataset as JSON."""
    query = request.args.get("q", "")
    matches = search_india_places(query, limit=12)
    return jsonify([
        {
            "place_id": p.get("place_id", ""),
            "place_name": p["place_name"],
            "district": p["district"],
            "state": p["state"],
            "display_name": p["display_name"],
            "place_type": p["place_type"],
            "tourism_category": p["tourism_category"],
        }
        for p in matches
    ])


def _safe_media_fallback_url(fallback_raw):
    """Ensure fallback redirect targets remain restricted to bundled local static image assets."""
    txt = str(fallback_raw or "").strip()
    if txt.startswith("/static/images/") and ".." not in txt and "//" not in txt and "\\" not in txt:
        return txt
    return url_for("static", filename="images/categories/food.svg")


@app.route("/api/place-photo")
@login_required
def api_place_photo():
    """Proxy Google Places media safely on the server without exposing the API key."""
    photo_name = request.args.get("name", "").strip()
    fallback_kind = request.args.get("fallback", "attraction").strip().lower()
    fallback_files = {
        "food": "images/fallbacks/dining/indian_thali.jpg",
        "hotel": "images/fallbacks/stays/midrange_1.jpg",
        "budget": "images/fallbacks/stays/budget_2.jpg",
        "midrange": "images/fallbacks/stays/midrange_1.jpg",
        "luxury": "images/fallbacks/stays/luxury_1.jpg",
        "resort": "images/fallbacks/stays/resort_1.jpg",
        "homestay": "images/fallbacks/stays/homestay_1.jpg",
        "attraction": "images/categories/attraction.svg",
    }
    fallback_file = fallback_files.get(fallback_kind, "images/categories/attraction.svg")
    img_bytes, content_type = fetch_google_place_photo_bytes(photo_name)
    if img_bytes:
        resp = Response(img_bytes, mimetype=content_type or "image/jpeg")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp
    return redirect(url_for("static", filename=fallback_file))


@app.route("/api/media-proxy")
def api_media_proxy():
    """Serve cached Wikimedia Commons / Wikipedia thumbnails via same-origin proxy to prevent browser 429/hotlink errors."""
    raw_url = request.args.get("url", "").strip()
    fallback_url = _safe_media_fallback_url(request.args.get("fallback"))
    img_bytes, content_type = fetch_cached_external_image_bytes(raw_url)
    if img_bytes:
        resp = Response(img_bytes, mimetype=content_type or "image/jpeg")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp
    return redirect(fallback_url)


@app.route("/recommendations")
@login_required
def recommendations():
    """Display weather-aware content-based attraction recommendations & live destination picks."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please enter your trip preferences first.", "info")
        return redirect(url_for("create_trip"))

    route_result, weather_result, rec_result = _compute_trip_context(trip)
    destination_guide = get_destination_guide(
        destination=trip.get("destination"),
        origin=trip.get("origin"),
        start_date=trip.get("start_date"),
        end_date=trip.get("end_date"),
        budget=trip.get("budget"),
        accommodation=trip.get("accommodation", "Moderate"),
        travellers=trip.get("travellers", 1),
        interests=trip.get("interests"),
        weather_result=weather_result,
        route_result=route_result,
    )

    return render_template(
        "recommendations.html",
        trip=trip,
        recommendations=rec_result["recommendations"],
        destination_guide=destination_guide,
        status_message=rec_result["status_message"],
        supported_destinations=rec_result["supported_destinations"],
        weather_result=weather_result,
        user_name=session.get("user_name", "Traveler"),
    )


@app.route("/budget")
@login_required
def budget():
    """Display the estimated trip budget summary for the current trip."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please enter your trip preferences first.", "info")
        return redirect(url_for("create_trip"))

    route_result, _weather_result, rec_result = _compute_trip_context(trip)
    budget_summary = calculate_trip_budget(
        trip,
        rec_result["recommendations"],
        route_distance_km=route_result.get("distance_km"),
    )

    return render_template(
        "budget.html",
        trip=trip,
        budget_summary=budget_summary,
        recommendations=rec_result["recommendations"],
        user_name=session.get("user_name", "Traveler"),
    )


@app.route("/weather", methods=["GET", "POST"])
@login_required
def weather():
    """Display Open-Meteo trip weather cards, route weather, and place-level forecasts."""
    active_trip = session.get("current_trip")
    weather_error = None

    if request.method == "POST":
        origin_in = " ".join(request.form.get("origin", "").split())
        dest_in = " ".join(request.form.get("destination", "").split())
        start_in = request.form.get("start_date", "").strip()
        end_in = request.form.get("end_date", "").strip()
        custom_raw = request.form.get("extra_places", "")
        extra_places = [
            " ".join(p.split()) for p in custom_raw.split(",") if " ".join(p.split())
        ]

        if not dest_in or not start_in or not end_in:
            weather_error = "Please enter a destination and both start and end travel dates."
        else:
            try:
                s_dt = datetime.strptime(start_in, "%Y-%m-%d").date()
                e_dt = datetime.strptime(end_in, "%Y-%m-%d").date()
                if e_dt < s_dt:
                    weather_error = "End date cannot be before start date."
            except ValueError:
                weather_error = "Please enter valid YYYY-MM-DD start and end dates."

        if not weather_error:
            base = dict(active_trip) if active_trip else {
                "origin": origin_in or "Bengaluru",
                "destination": dest_in,
                "start_date": start_in,
                "end_date": end_in,
                "travellers": 2,
                "budget": 15000,
                "interests": ["Nature", "Adventure", "History", "Culture", "Food"],
                "accommodation": "Moderate",
                "transport": "Car",
            }
            base["origin"] = origin_in
            base["destination"] = dest_in
            base["start_date"] = start_in
            base["end_date"] = end_in
            if extra_places:
                base["selected_places"] = extra_places
            else:
                base.pop("selected_places", None)
            session["current_trip"] = base
            active_trip = base

    if not active_trip:
        # Support direct URL query args or most recent saved trip or ready-to-use default lookup
        q_dest = " ".join(request.args.get("destination", "").split())
        q_orig = " ".join(request.args.get("origin", "").split())
        q_start = request.args.get("start_date", "").strip()
        q_end = request.args.get("end_date", "").strip()

        if q_dest and q_start and q_end:
            trip = {
                "origin": q_orig or "Bengaluru",
                "destination": q_dest,
                "start_date": q_start,
                "end_date": q_end,
                "travellers": 2,
                "budget": 15000,
                "interests": ["Nature", "Adventure", "History", "Culture", "Food"],
                "accommodation": "Moderate",
                "transport": "Car",
            }
        else:
            recent = None
            try:
                recent = get_user_trip_stats(session["user_id"]).get("recent_trip")
            except sqlite3.Error:
                recent = None

            if recent:
                trip = {
                    "origin": recent.get("origin") or "Bengaluru",
                    "destination": recent["destination"],
                    "start_date": recent["start_date"],
                    "end_date": recent["end_date"],
                    "travellers": recent["travellers"],
                    "budget": recent["budget"],
                    "interests": recent["interests"],
                    "accommodation": recent["accommodation"],
                    "transport": recent["transport"],
                }
            else:
                today_dt = date.today()
                trip = {
                    "origin": "Bengaluru",
                    "destination": "Manali",
                    "start_date": today_dt.strftime("%Y-%m-%d"),
                    "end_date": (today_dt + timedelta(days=3)).strftime("%Y-%m-%d"),
                    "travellers": 2,
                    "budget": 20000,
                    "interests": ["Adventure", "Nature", "Culture", "Food"],
                    "accommodation": "Moderate",
                    "transport": "Car",
                }
    else:
        trip = active_trip

    route_result, weather_result, rec_result = _compute_trip_context(trip)

    return render_template(
        "weather.html",
        trip=trip,
        route_result=route_result,
        weather_result=weather_result,
        recommendations=rec_result["recommendations"],
        india_places=load_india_places(),
        weather_error=weather_error,
        has_active_trip=bool(active_trip),
        extra_places_text=", ".join(trip.get("selected_places") or []),
        user_name=session.get("user_name", "Traveler"),
    )


@app.route("/map")
@login_required
def map_route():
    """Display FROM -> TO Compute Routes details, suggested stops, and route preview."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please enter your trip preferences first.", "info")
        return redirect(url_for("create_trip"))

    route_result, weather_result, _rec_result = _compute_trip_context(trip)

    return render_template(
        "map.html",
        trip=trip,
        route_result=route_result,
        weather_result=weather_result,
        user_name=session.get("user_name", "Traveler"),
    )


@app.route("/itinerary")
@login_required
def itinerary():
    """Generate and display the complete day-wise personalized trip itinerary."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please enter your trip preferences first.", "info")
        return redirect(url_for("create_trip"))

    variant = session.get("itinerary_variant", 0)
    try:
        pipeline = _build_trip_pipeline(trip, variant=variant)
    except Exception:
        return (
            render_template(
                "error.html",
                code=500,
                title="Itinerary Error",
                message="Sorry, we couldn't generate your itinerary right now. Please try again.",
            ),
            500,
        )

    return render_template(
        "itinerary.html",
        trip=trip,
        itinerary=pipeline["plan"],
        user_name=session.get("user_name", "Traveler"),
        active_saved_trip_id=session.get("active_saved_trip_id"),
    )


@app.route("/regenerate-itinerary", methods=["POST"])
@login_required
def regenerate_itinerary():
    """Generate an alternative valid day-wise arrangement using the same trip inputs."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please enter your trip preferences first.", "info")
        return redirect(url_for("create_trip"))

    session["itinerary_variant"] = int(session.get("itinerary_variant", 0)) + 1
    flash("Itinerary updated with an alternative arrangement.", "info")
    return redirect(url_for("itinerary"))


@app.route("/save-trip", methods=["POST"])
@login_required
def save_current_trip():
    """Save or update the active generated trip in SQLite for the logged-in user."""
    trip = session.get("current_trip")
    if not trip:
        flash("Please create a trip before saving.", "error")
        return redirect(url_for("create_trip"))

    variant = int(session.get("itinerary_variant", 0))
    try:
        pipeline = _build_trip_pipeline(trip, variant=variant)
        plan = pipeline["plan"]
        budget_summary = pipeline["budget_summary"]
        snapshot = _summarize_itinerary_for_storage(plan)
        route_snapshot = _summarize_route_for_storage(pipeline["route_result"])

        active_trip_id = session.get("active_saved_trip_id")
        user_id = session["user_id"]

        if active_trip_id and get_trip_by_id(active_trip_id, user_id) is not None:
            update_trip(
                active_trip_id,
                user_id,
                trip,
                itinerary_summary=snapshot,
                budget_status=budget_summary["budget_status"],
                estimated_total=budget_summary["total_estimated_cost"],
                variant=variant,
                route_summary=route_snapshot,
                route_distance_km=pipeline["route_result"].get("distance_km"),
                route_duration=pipeline["route_result"].get("duration"),
                estimated_travel_cost=budget_summary.get("transport_cost"),
            )
            flash("Saved trip updated with your latest itinerary!", "success")
        else:
            trip_id, created_new = save_trip(
                user_id,
                trip,
                itinerary_summary=snapshot,
                budget_status=budget_summary["budget_status"],
                estimated_total=budget_summary["total_estimated_cost"],
                variant=variant,
                route_summary=route_snapshot,
                route_distance_km=pipeline["route_result"].get("distance_km"),
                route_duration=pipeline["route_result"].get("duration"),
                estimated_travel_cost=budget_summary.get("transport_cost"),
            )
            session["active_saved_trip_id"] = trip_id
            if created_new:
                flash("Trip saved to My Trips successfully!", "success")
            else:
                flash("This trip is already saved in My Trips and has been refreshed.", "info")
    except sqlite3.Error:
        flash("Sorry, we couldn't save your trip due to a database error. Please try again.", "error")
        return redirect(url_for("itinerary"))
    except Exception:
        flash("Sorry, we couldn't save your trip right now. Please try again.", "error")
        return redirect(url_for("itinerary"))

    return redirect(url_for("my_trips"))


@app.route("/my-trips")
@login_required
def my_trips():
    """Display all trips saved by the currently logged-in user."""
    try:
        trips = get_user_trips(session["user_id"])
    except sqlite3.Error:
        trips = []
        flash("Unable to load saved trips right now. Please try again.", "error")

    return render_template(
        "my_trips.html",
        trips=trips,
        user_name=session.get("user_name", "Traveler"),
    )


@app.route("/my-trips/<int:trip_id>/view")
@login_required
def view_saved_trip(trip_id):
    """Load an owned saved trip into the session and display its full itinerary."""
    try:
        saved = get_trip_by_id(trip_id, session["user_id"])
    except sqlite3.Error:
        saved = None

    if saved is None:
        return (
            render_template(
                "error.html",
                code=404,
                title="Trip Not Found",
                message="The requested trip was not found or you do not have permission to view it.",
            ),
            404,
        )

    session["current_trip"] = {
        "origin": saved.get("origin", ""),
        "destination": saved["destination"],
        "start_date": saved["start_date"],
        "end_date": saved["end_date"],
        "travellers": saved["travellers"],
        "budget": saved["budget"],
        "interests": saved["interests"],
        "accommodation": saved["accommodation"],
        "transport": normalize_transport_mode(saved["transport"]),
        "vehicle_mileage": saved.get("vehicle_mileage"),
        "fuel_price": saved.get("fuel_price"),
    }
    session["active_saved_trip_id"] = saved["id"]
    session["itinerary_variant"] = int(saved.get("variant") or 0)
    return redirect(url_for("itinerary"))


@app.route("/my-trips/<int:trip_id>/edit", methods=["GET", "POST"])
@login_required
def edit_saved_trip(trip_id):
    """Edit an existing saved trip owned by the logged-in user."""
    try:
        saved = get_trip_by_id(trip_id, session["user_id"])
    except sqlite3.Error:
        saved = None

    if saved is None:
        return (
            render_template(
                "error.html",
                code=404,
                title="Trip Not Found",
                message="The requested trip was not found or you do not have permission to edit it.",
            ),
            404,
        )

    error = None
    norm_transport = normalize_transport_mode(saved["transport"])
    form_values = {
        "origin": saved.get("origin", ""),
        "destination": saved["destination"],
        "start_date": saved["start_date"],
        "end_date": saved["end_date"],
        "travellers": str(saved["travellers"]),
        "budget": str(saved["budget"]),
        "interests": saved["interests"],
        "accommodation": saved["accommodation"],
        "transport": norm_transport,
        "vehicle_mileage": str(saved["vehicle_mileage"]) if saved.get("vehicle_mileage") is not None else "",
        "fuel_price": str(saved["fuel_price"]) if saved.get("fuel_price") is not None else str(get_default_fuel_price()),
    }

    if request.method == "POST":
        trip_data, form_values, error = validate_trip_form(request.form)
        if trip_data is not None:
            try:
                pipeline = _build_trip_pipeline(trip_data, variant=0)
                plan = pipeline["plan"]
                budget_summary = pipeline["budget_summary"]
                snapshot = _summarize_itinerary_for_storage(plan)
                route_snapshot = _summarize_route_for_storage(pipeline["route_result"])

                updated = update_trip(
                    trip_id,
                    session["user_id"],
                    trip_data,
                    itinerary_summary=snapshot,
                    budget_status=budget_summary["budget_status"],
                    estimated_total=budget_summary["total_estimated_cost"],
                    variant=0,
                    route_summary=route_snapshot,
                    route_distance_km=pipeline["route_result"].get("distance_km"),
                    route_duration=pipeline["route_result"].get("duration"),
                    estimated_travel_cost=budget_summary.get("transport_cost"),
                )
                if not updated:
                    return (
                        render_template(
                            "error.html",
                            code=404,
                            title="Trip Not Found",
                            message="The requested trip could not be updated.",
                        ),
                        404,
                    )

                session["current_trip"] = trip_data
                session["active_saved_trip_id"] = trip_id
                session["itinerary_variant"] = 0
                flash("Trip updated! Here is your refreshed itinerary.", "success")
                return redirect(url_for("itinerary"))
            except sqlite3.Error:
                error = "Unable to save your changes right now. Please try again."

    return render_template(
        "create_trip.html",
        error=error,
        form_values=form_values,
        interests_options=ALLOWED_INTERESTS,
        accommodation_options=ALLOWED_ACCOMMODATIONS,
        transport_options=ALLOWED_TRANSPORTS,
        editing_trip=saved,
        india_places=load_india_places(),
        default_fuel_price=get_default_fuel_price(),
        default_car_mileage=get_default_mileage("Car"),
        default_bike_mileage=get_default_mileage("Bike"),
    )


@app.route("/my-trips/<int:trip_id>/regenerate", methods=["POST"])
@login_required
def regenerate_saved_trip(trip_id):
    """Regenerate itinerary for a specific owned saved trip."""
    try:
        saved = get_trip_by_id(trip_id, session["user_id"])
    except sqlite3.Error:
        saved = None

    if saved is None:
        return (
            render_template(
                "error.html",
                code=404,
                title="Trip Not Found",
                message="The requested trip was not found or you do not have permission to modify it.",
            ),
            404,
        )

    trip_data = {
        "origin": saved.get("origin", ""),
        "destination": saved["destination"],
        "start_date": saved["start_date"],
        "end_date": saved["end_date"],
        "travellers": saved["travellers"],
        "budget": saved["budget"],
        "interests": saved["interests"],
        "accommodation": saved["accommodation"],
        "transport": normalize_transport_mode(saved["transport"]),
        "vehicle_mileage": saved.get("vehicle_mileage"),
        "fuel_price": saved.get("fuel_price"),
    }
    new_variant = int(saved.get("variant") or 0) + 1

    try:
        pipeline = _build_trip_pipeline(trip_data, variant=new_variant)
        plan = pipeline["plan"]
        budget_summary = pipeline["budget_summary"]
        snapshot = _summarize_itinerary_for_storage(plan)
        route_snapshot = _summarize_route_for_storage(pipeline["route_result"])
        update_trip(
            trip_id,
            session["user_id"],
            trip_data,
            itinerary_summary=snapshot,
            budget_status=budget_summary["budget_status"],
            estimated_total=budget_summary["total_estimated_cost"],
            variant=new_variant,
            route_summary=route_snapshot,
            route_distance_km=pipeline["route_result"].get("distance_km"),
            route_duration=pipeline["route_result"].get("duration"),
            estimated_travel_cost=budget_summary.get("transport_cost"),
        )
    except Exception:
        flash("Sorry, we couldn't generate your updated itinerary right now. Please try again.", "error")
        return redirect(url_for("my_trips"))

    session["current_trip"] = trip_data
    session["active_saved_trip_id"] = trip_id
    session["itinerary_variant"] = new_variant
    flash("Itinerary regenerated for your saved trip.", "info")
    return redirect(url_for("itinerary"))


@app.route("/my-trips/<int:trip_id>/delete", methods=["POST"])
@login_required
def delete_saved_trip(trip_id):
    """Securely delete a saved trip only if it belongs to the logged-in user."""
    try:
        deleted = delete_trip(trip_id, session["user_id"])
    except sqlite3.Error:
        flash("Unable to delete the trip right now. Please try again.", "error")
        return redirect(url_for("my_trips"))

    if not deleted:
        return (
            render_template(
                "error.html",
                code=404,
                title="Trip Not Found",
                message="The requested trip was not found or you do not have permission to delete it.",
            ),
            404,
        )

    if session.get("active_saved_trip_id") == trip_id:
        session.pop("active_saved_trip_id", None)

    flash("Trip deleted successfully.", "success")
    return redirect(url_for("my_trips"))


@app.errorhandler(404)
def page_not_found(_error):
    """Render a friendly 404 page without technical details."""
    return (
        render_template(
            "error.html",
            code=404,
            title="Page Not Found",
            message="The page you are looking for could not be found.",
        ),
        404,
    )


@app.errorhandler(500)
def internal_server_error(_error):
    """Render a friendly 500 error page without exposing stack traces."""
    return (
        render_template(
            "error.html",
            code=500,
            title="Something Went Wrong",
            message="Sorry, we encountered an unexpected error. Please try again.",
        ),
        500,
    )


if __name__ == "__main__":
    # Enable debug mode only when FLASK_DEBUG=true is explicitly set
    debug_enabled = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    app.run(host=host, port=port, debug=debug_enabled)
