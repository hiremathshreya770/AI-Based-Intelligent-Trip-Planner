"""
Comprehensive Automated Test Suite for AI-Based Intelligent Trip Planner (Phase 10).

Uses an isolated temporary SQLite database and mocks external HTTP calls
(Open-Meteo and Google Maps) where API tests are simulated, while keeping
offline/dataset fallbacks and India-wide lookup unmocked.
"""

from datetime import date, timedelta
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import requests

# Ensure AI_Trip_Planner root is on sys.path when invoked directly
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import database.db as db
from app import app
from services.budget_calculator import calculate_trip_budget
from services.destination_service import (
    UNAVAILABLE_TEXT,
    clear_destination_caches,
    get_destination_guide,
)
from services.food_service import recommend_food
from services.hotel_service import recommend_hotels
from services.itinerary_generator import generate_itinerary
from services.maps_service import (
    GOOGLE_ROUTES_API_URL,
    OSRM_ROUTE_API_URL,
    _ROUTE_CACHE,
    build_cab_booking_links,
    build_travel_route,
    compute_consecutive_attraction_legs,
    decode_polyline,
    find_suggested_intermediate_stops,
    geocode_place,
    haversine_km,
)
from services.recommendation import get_recommendations
from services.weather_service import (
    UNAVAILABLE_DATE_MESSAGE,
    clear_weather_caches,
    find_indian_place,
    get_india_dataset_stats,
    get_places_weather_forecasts,
    get_route_and_destination_weather,
    get_weather_and_suggestions,
    get_weather_by_coordinates,
    get_weather_for_place,
    get_weather_for_trip,
    search_india_places,
)


def future_date_str(days_ahead):
    """Return a YYYY-MM-DD date string strictly in the future."""
    return (date.today() + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


class TripPlannerTestCase(unittest.TestCase):
    """Base test case using a clean temporary SQLite database per test."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self.temp_dir.name, "test_trip_planner.db")
        self.orig_db_path = db.DB_PATH
        db.DB_PATH = self.test_db_path
        db.init_db()

        app.config["TESTING"] = True
        self.client = app.test_client()
        clear_weather_caches()
        _ROUTE_CACHE.clear()
        clear_destination_caches()

        self.orig_maps_key = os.environ.pop("GOOGLE_MAPS_API_KEY", None)
        self.orig_places_key = os.environ.pop("GOOGLE_PLACES_API_KEY", None)

    def tearDown(self):
        clear_weather_caches()
        _ROUTE_CACHE.clear()
        clear_destination_caches()
        if self.orig_maps_key is not None:
            os.environ["GOOGLE_MAPS_API_KEY"] = self.orig_maps_key
        else:
            os.environ.pop("GOOGLE_MAPS_API_KEY", None)
        if self.orig_places_key is not None:
            os.environ["GOOGLE_PLACES_API_KEY"] = self.orig_places_key
        else:
            os.environ.pop("GOOGLE_PLACES_API_KEY", None)

        db.DB_PATH = self.orig_db_path
        self.temp_dir.cleanup()

    def register_and_login(self, name="Alice", email="alice@example.com", password="Password123"):
        self.client.post(
            "/register",
            data={
                "name": name,
                "email": email,
                "password": password,
                "confirm_password": password,
            },
        )
        return self.client.post(
            "/login",
            data={"email": email, "password": password},
            follow_redirects=False,
        )

    # --------------------------------------------------
    # 1. AUTHENTICATION & PROTECTED ROUTES
    # --------------------------------------------------
    def test_authentication_and_route_protection(self):
        # Home page & static assets
        self.assertEqual(self.client.get("/").status_code, 200)
        with self.client.get("/static/css/style.css") as css_resp:
            self.assertEqual(css_resp.status_code, 200)
        with self.client.get("/static/js/script.js") as js_resp:
            self.assertEqual(js_resp.status_code, 200)
        with self.client.get("/healthz") as health_resp:
            self.assertEqual(health_resp.status_code, 200)
            self.assertEqual((health_resp.get_json() or {}).get("status"), "ok")

        # Protected routes redirect to /login when logged out
        for path in [
            "/dashboard",
            "/create-trip",
            "/recommendations",
            "/budget",
            "/weather",
            "/map",
            "/itinerary",
            "/my-trips",
        ]:
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, f"{path} should redirect when unauthenticated")
            self.assertIn("/login", resp.headers.get("Location", ""))

        # Register new user
        reg = self.client.post(
            "/register",
            data={
                "name": "Test User",
                "email": "user1@example.com",
                "password": "StrongPass123",
                "confirm_password": "StrongPass123",
            },
            follow_redirects=False,
        )
        self.assertEqual(reg.status_code, 302)

        # Verify hashed password in SQLite
        conn = sqlite3.connect(self.test_db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM users WHERE email = ?", ("user1@example.com",)).fetchone()
        conn.close()
        self.assertIsNotNone(row)
        self.assertNotEqual(row["password"], "StrongPass123")

        # Duplicate registration rejected
        dup = self.client.post(
            "/register",
            data={
                "name": "Test User",
                "email": "user1@example.com",
                "password": "StrongPass123",
                "confirm_password": "StrongPass123",
            },
        )
        self.assertIn(b"already exists", dup.data)

        # Invalid login rejected
        bad_login = self.client.post(
            "/login",
            data={"email": "user1@example.com", "password": "WrongPassword"},
        )
        self.assertIn(b"Invalid email or password", bad_login.data)

        # Valid login -> dashboard
        good_login = self.client.post(
            "/login",
            data={"email": "user1@example.com", "password": "StrongPass123"},
            follow_redirects=False,
        )
        self.assertEqual(good_login.status_code, 302)
        self.assertIn("/dashboard", good_login.headers.get("Location", ""))
        self.assertEqual(self.client.get("/dashboard").status_code, 200)

        # Logout clears session
        out = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(out.status_code, 302)
        self.assertEqual(self.client.get("/dashboard", follow_redirects=False).status_code, 302)

    # --------------------------------------------------
    # 2. TRIP FORM VALIDATION
    # --------------------------------------------------
    def test_trip_form_validation(self):
        self.register_and_login()
        s_date = future_date_str(5)
        e_date = future_date_str(8)

        # Missing origin or destination
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"Please fill in all required trip fields including From and To locations.", r.data)

        # Same origin and destination (case-insensitive & alias-normalized)
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Bangalore",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Nature"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
        )
        self.assertIn(b"Origin and destination cannot be the same location.", r.data)

        # Past start date
        past = (date.today() - timedelta(days=3)).strftime("%Y-%m-%d")
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": past,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"Start date cannot be in the past.", r.data)

        # Invalid date string
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": "not-a-date",
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"Please enter valid start and end dates.", r.data)

        # End date before start date
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": e_date,
                "end_date": s_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"End date cannot be before start date.", r.data)

        # Invalid traveller count
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "0",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"Number of travellers must be between 1 and 100.", r.data)

        # Invalid budget
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "0",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Bus",
            },
        )
        self.assertIn(b"Total budget must be at least", r.data)

        # Invalid vehicle mileage
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches"],
                "accommodation": "Moderate",
                "transport": "Car",
                "vehicle_mileage": "0",
                "fuel_price": "102",
            },
        )
        self.assertIn(b"Vehicle mileage must be between 1 and 200", r.data)

        # Valid trip creation redirects to /itinerary (Complete Results Page)
        r = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["Beaches", "Food"],
                "accommodation": "Moderate",
                "transport": "Bike",
                "vehicle_mileage": "45",
                "fuel_price": "102",
            },
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("/itinerary", r.headers.get("Location", ""))

        # Cab transport mode is also accepted cleanly
        r_cab = self.client.post(
            "/create-trip",
            data={
                "origin": "Bengaluru",
                "destination": "Mysuru",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "15000",
                "interests": ["History"],
                "accommodation": "Moderate",
                "transport": "Cab",
            },
            follow_redirects=False,
        )
        self.assertEqual(r_cab.status_code, 302)
        self.assertIn("/itinerary", r_cab.headers.get("Location", ""))

    # --------------------------------------------------
    # 3. RECOMMENDATIONS ENGINE
    # --------------------------------------------------
    def test_recommendations_engine(self):
        goa = get_recommendations("Goa", ["Beaches", "Food", "Adventure"], 15000, 2)
        self.assertTrue(len(goa["recommendations"]) >= 3)

        mysuru = get_recommendations("Mysuru", ["History", "Culture"], 5000, 2)
        self.assertTrue(any(p["name"] == "Mysore Palace" for p in mysuru["recommendations"]))

        manali = get_recommendations("Manali", ["Adventure", "Nature"], 15000, 2)
        self.assertTrue(any(p["name"] == "Solang Valley" for p in manali["recommendations"]))

        unknown = get_recommendations("UnknownCity", ["Beaches"], 10000, 1)
        self.assertEqual(len(unknown["recommendations"]), 0)
        self.assertIsNotNone(unknown["status_message"])

        low_budget = get_recommendations("Goa", ["Beaches", "Food", "Adventure"], 100, 2)
        self.assertTrue(low_budget["recommendations"][0]["score"] < goa["recommendations"][0]["score"])

        no_match = get_recommendations("Mysuru", ["Beaches"], 5000, 1)
        self.assertEqual(len(no_match["recommendations"]), 0)
        self.assertIsNotNone(no_match["status_message"])

    # --------------------------------------------------
    # 4. BUDGET CALCULATOR
    # --------------------------------------------------
    def test_budget_calculator(self):
        s_date = future_date_str(2)
        e_date = future_date_str(5)  # 4 days, 3 nights
        recs = get_recommendations("Goa", ["Beaches", "Food", "Adventure"], 30000, 2)["recommendations"]

        normal = calculate_trip_budget(
            {
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 2,
                "budget": 30000,
                "accommodation": "Moderate",
                "transport": "Bus",
            },
            recs,
        )
        self.assertEqual(normal["budget_status"], "Within Budget")
        self.assertEqual(normal["total_estimated_cost"], 25600)

        low = calculate_trip_budget(
            {
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 2,
                "budget": 5000,
                "accommodation": "Moderate",
                "transport": "Bus",
            },
            recs,
        )
        self.assertEqual(low["budget_status"], "Over Budget")
        self.assertEqual(low["over_budget_by"], 20600)

        multi_trav = calculate_trip_budget(
            {
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 5,
                "budget": 30000,
                "accommodation": "Budget",
                "transport": "Train",
            },
            recs,
        )
        self.assertEqual(multi_trav["rooms"], 3)

        premium = calculate_trip_budget(
            {
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 2,
                "budget": 50000,
                "accommodation": "Premium",
                "transport": "Flight",
            },
            recs,
        )
        self.assertEqual(premium["accommodation_cost"], 12000)
        self.assertEqual(premium["transport_cost"], 10000)

        # Route-distance Car fuel calculation: (Distance / Mileage) * Fuel Price (NOT multiplied by travellers)
        car_route_budget = calculate_trip_budget(
            {
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 4,
                "budget": 40000,
                "accommodation": "Moderate",
                "transport": "Car",
                "vehicle_mileage": 14,
                "fuel_price": 105,
            },
            recs,
            route_distance_km=560,
        )
        self.assertTrue(car_route_budget["route_distance_used"])
        self.assertEqual(car_route_budget["transport_cost"], 4200)  # (560 / 14) * 105
        self.assertEqual(car_route_budget["transport_per_person"], 1050)
        self.assertTrue(car_route_budget["transport_is_group_total"])

        # Route-distance Bike (and legacy Bike / Two Wheeler) fuel calculation
        bike_route_budget = calculate_trip_budget(
            {
                "origin": "Bengaluru",
                "destination": "Mysuru",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 2,
                "budget": 15000,
                "accommodation": "Budget",
                "transport": "Bike",
                "vehicle_mileage": 45,
                "fuel_price": 102,
            },
            recs,
            route_distance_km=145,
        )
        self.assertEqual(bike_route_budget["transport_cost"], round((145.0 / 45.0) * 102.0, 2))
        legacy_bike = calculate_trip_budget(
            {
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 2,
                "budget": 15000,
                "accommodation": "Budget",
                "transport": "Bike / Two Wheeler",
                "vehicle_mileage": 45,
                "fuel_price": 102,
            },
            recs,
            route_distance_km=145,
        )
        self.assertEqual(legacy_bike["transport_type"], "Bike")
        self.assertEqual(legacy_bike["transport_cost"], bike_route_budget["transport_cost"])

        # Route-distance Cab estimate (distance * 14/km shared cab, min ₹300)
        cab_route_budget = calculate_trip_budget(
            {
                "origin": "Bengaluru",
                "destination": "Mysuru",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": 3,
                "budget": 20000,
                "accommodation": "Moderate",
                "transport": "Cab",
            },
            recs,
            route_distance_km=145,
        )
        self.assertEqual(cab_route_budget["transport_calc_method"], "route_cab_estimate")
        self.assertEqual(cab_route_budget["transport_cost"], 2030)  # 145 * 14 = 2030
        self.assertTrue(cab_route_budget["transport_is_group_total"])

        # Bus / Train / Flight use distance-scaled passenger fares (NEVER car fuel math)
        bus_route = calculate_trip_budget(
            {"start_date": s_date, "end_date": e_date, "travellers": 3, "budget": 30000, "accommodation": "Moderate", "transport": "Bus"},
            recs,
            route_distance_km=280,
        )
        train_route = calculate_trip_budget(
            {"start_date": s_date, "end_date": e_date, "travellers": 3, "budget": 30000, "accommodation": "Moderate", "transport": "Train"},
            recs,
            route_distance_km=280,
        )
        flight_route = calculate_trip_budget(
            {"start_date": s_date, "end_date": e_date, "travellers": 2, "budget": 50000, "accommodation": "Moderate", "transport": "Flight"},
            recs,
            route_distance_km=280,
        )
        self.assertNotEqual(bus_route["transport_calc_method"], "route_fuel")
        self.assertEqual(bus_route["transport_cost"], bus_route["transport_per_person"] * 3)
        self.assertEqual(train_route["transport_cost"], train_route["transport_per_person"] * 3)
        self.assertEqual(flight_route["transport_cost"], flight_route["transport_per_person"] * 2)

        # Verify no double-counting in total_estimated_cost
        expected_sum = (
            car_route_budget["accommodation_cost"]
            + car_route_budget["food_cost"]
            + car_route_budget["transport_cost"]
            + car_route_budget["activities_cost"]
            + car_route_budget["other_cost"]
        )
        self.assertEqual(car_route_budget["total_estimated_cost"], expected_sum)

    # --------------------------------------------------
    # 5. INDIA-WIDE DATASET & OPEN-METEO WEATHER SERVICE
    # --------------------------------------------------
    def test_india_places_dataset_and_search(self):
        stats = get_india_dataset_stats()
        self.assertGreaterEqual(stats["total_places"], 140)
        self.assertEqual(stats["states_count"], 36)  # 28 States + 8 UTs

        for city in [
            "Mysuru", "Munnar", "Manali", "Goa", "Jaipur",
            "Mumbai", "Delhi", "Ooty", "Darjeeling", "Rishikesh",
            "Bengaluru", "Kochi",
        ]:
            found = find_indian_place(city)
            self.assertIsNotNone(found, f"{city} should exist in india_places.csv")
            self.assertTrue(found["place_id"].startswith("IN-"))
            self.assertIsNotNone(found["latitude"])
            self.assertIsNotNone(found["longitude"])
            self.assertTrue(found["state"])

        # Search formatted string & /api/places endpoint
        self.assertEqual(find_indian_place("Munnar, Idukki, Kerala")["place_name"], "Munnar")
        self.register_and_login()
        api_resp = self.client.get("/api/places?q=Munnar")
        self.assertEqual(api_resp.status_code, 200)
        data = api_resp.get_json()
        self.assertTrue(
            any(item["place_name"] == "Munnar" and item["state"] == "Kerala" and item["place_id"] for item in data)
        )

    def test_weather_service_open_meteo(self):
        # Empty & unknown destinations
        empty_res = get_weather_for_place("")
        self.assertFalse(empty_res["available"])

        unknown_res = get_weather_for_place("AtlantisXYZ")
        self.assertFalse(unknown_res["available"])
        self.assertFalse(unknown_res["place_found"])

        # Missing coordinates
        missing_coords = get_weather_by_coordinates(None, None)
        self.assertFalse(missing_coords["available"])
        self.assertIn("coordinates are missing", missing_coords["error_message"])

        # Network / API unavailable
        with patch("services.weather_service.requests.get", side_effect=requests.Timeout("timeout")):
            offline_res = get_weather_for_place("Munnar")
            self.assertFalse(offline_res["available"])
            self.assertTrue(offline_res["place_found"])
            self.assertIn("Live weather information is currently unavailable", offline_res["error_message"])

        clear_weather_caches()

        # Valid Open-Meteo response (today + 16-day forecast dates + caching + date-range check)
        today_str = date.today().strftime("%Y-%m-%d")
        forecast_date = future_date_str(3)
        far_future_date = future_date_str(30)
        daily_dates = [(date.today() + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(16)]

        open_meteo_payload = {
            "current": {
                "time": f"{today_str}T14:00",
                "temperature_2m": 28.0,
                "relative_humidity_2m": 75,
                "apparent_temperature": 31.0,
                "precipitation": 0.0,
                "weather_code": 2,  # Partly Cloudy
                "wind_speed_10m": 12.0,
            },
            "daily": {
                "time": daily_dates,
                "weather_code": [2, 0, 1, 65] + [1] * 12,  # day 3 = Heavy Rain (65)
                "temperature_2m_max": [29.0, 30.0, 31.0, 25.0] + [28.0] * 12,
                "temperature_2m_min": [22.0, 22.0, 23.0, 21.0] + [21.0] * 12,
                "apparent_temperature_max": [31.0, 32.0, 33.0, 27.0] + [30.0] * 12,
                "precipitation_sum": [0.0, 0.0, 0.0, 18.4] + [0.0] * 12,
                "precipitation_probability_max": [15, 10, 10, 85] + [20] * 12,
                "wind_speed_10m_max": [12.0, 10.0, 11.0, 22.0] + [12.0] * 12,
            },
        }

        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = open_meteo_payload

        with patch("services.weather_service.requests.get", return_value=mock_resp) as mock_get:
            # 1) Valid forecast date (day 3 -> Heavy Rain)
            goa_rain = get_weather_for_place("Goa", target_date=forecast_date)
            self.assertTrue(goa_rain["available"])
            self.assertEqual(goa_rain["weather"]["state"], "Goa")
            self.assertEqual(goa_rain["weather"]["rain_probability"], 85)
            self.assertEqual(goa_rain["weather"]["precipitation"], 18.4)
            self.assertEqual(goa_rain["suggestions"]["weather_category"], "rainy")
            self.assertIn("Rain expected", goa_rain["suggestions"]["suitability_message"])

            # Verify weather acts as additional factor in Content-Based Recommendations
            recs_dry = get_recommendations("Goa", ["Beaches", "History"], 15000, 2)["recommendations"]
            recs_rain = get_recommendations("Goa", ["Beaches", "History"], 15000, 2, weather_result=goa_rain)["recommendations"]
            baga_dry = next(r for r in recs_dry if r["name"] == "Baga Beach")
            baga_rain = next(r for r in recs_rain if r["name"] == "Baga Beach")
            self.assertLess(baga_rain["score"], baga_dry["score"])

            # 2) Same coordinates again -> served from cache (call_count stays 1)
            far_res = get_weather_for_place("Goa", target_date=far_future_date)
            self.assertEqual(mock_get.call_count, 1)
            self.assertFalse(far_res["available"])
            self.assertFalse(far_res["forecast_available"])
            self.assertEqual(
                far_res["forecast_message"],
                "Weather forecast is not currently available for this date.",
            )
            self.assertEqual(
                far_res["guidance_message"],
                "General weather-based planning guidance is available.",
            )

        # Very hot weather suitability check
        clear_weather_caches()
        hot_payload = {
            "current": {
                "time": f"{today_str}T14:00",
                "temperature_2m": 39.0,
                "relative_humidity_2m": 30,
                "apparent_temperature": 42.0,
                "precipitation": 0.0,
                "weather_code": 0,
                "wind_speed_10m": 8.0,
            },
            "daily": {
                "time": [today_str],
                "weather_code": [0],
                "temperature_2m_max": [40.0],
                "temperature_2m_min": [28.0],
                "apparent_temperature_max": [42.0],
                "precipitation_sum": [0.0],
                "precipitation_probability_max": [5],
                "wind_speed_10m_max": [9.0],
            },
        }
        hot_resp = MagicMock(status_code=200)
        hot_resp.json.return_value = hot_payload
        with patch("services.weather_service.requests.get", return_value=hot_resp):
            jaipur_hot = get_weather_for_place("Jaipur")
            self.assertTrue(jaipur_hot["available"])
            self.assertEqual(jaipur_hot["suggestions"]["weather_category"], "very_hot")
            self.assertIn("Very hot", jaipur_hot["suggestions"]["suitability_message"])

        # Day-wise trip weather (in-range, partial-range, and out-of-range without fabrication)
        clear_weather_caches()
        multi_dates = [(date.today() + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(16)]
        trip_payload = {
            "current": {
                "time": f"{today_str}T09:00",
                "temperature_2m": 24.0,
                "relative_humidity_2m": 60,
                "apparent_temperature": 25.0,
                "precipitation": 0.0,
                "weather_code": 1,
                "wind_speed_10m": 8.0,
            },
            "daily": {
                "time": multi_dates,
                "weather_code": [0, 1, 65, 2] + [1] * 12,
                "temperature_2m_max": [28.0, 29.0, 24.0, 27.0] + [28.0] * 12,
                "temperature_2m_min": [18.0, 19.0, 17.0, 18.0] + [18.0] * 12,
                "apparent_temperature_max": [29.0, 30.0, 26.0, 28.0] + [29.0] * 12,
                "apparent_temperature_min": [19.0, 20.0, 17.0, 18.0] + [19.0] * 12,
                "precipitation_sum": [0.0, 0.0, 14.2, 0.2] + [0.0] * 12,
                "precipitation_probability_max": [5, 10, 85, 25] + [15] * 12,
                "wind_speed_10m_max": [10.0, 11.0, 20.0, 12.0] + [10.0] * 12,
                "sunrise": [f"{d}T06:15" for d in multi_dates],
                "sunset": [f"{d}T18:10" for d in multi_dates],
            },
        }
        trip_mock_resp = MagicMock(status_code=200)
        trip_mock_resp.json.return_value = trip_payload
        with patch("services.weather_service.requests.get", return_value=trip_mock_resp):
            in_range = get_weather_for_trip(15.2993, 74.124, future_date_str(1), future_date_str(3), "Goa")
            self.assertEqual(in_range["forecast_status"], "full")
            self.assertEqual(len(in_range["days"]), 3)
            self.assertTrue(all(d["available"] for d in in_range["days"]))
            self.assertEqual(in_range["days"][1]["weather_condition"], "Rain")
            self.assertEqual(in_range["days"][1]["sunrise"], "06:15")
            self.assertIn("°C", in_range["days"][1]["feels_like_display"])
            self.assertTrue(bool(in_range["days"][1]["weather_icon"]))

            partial_range = get_weather_for_trip(15.2993, 74.124, future_date_str(14), future_date_str(18), "Goa")
            self.assertEqual(partial_range["forecast_status"], "partial")
            self.assertTrue(partial_range["days"][0]["available"])
            self.assertFalse(partial_range["days"][-1]["available"])
            self.assertEqual(partial_range["days"][-1]["weather_condition"], "Forecast unavailable")
            self.assertEqual(partial_range["days"][-1]["status_message"], UNAVAILABLE_DATE_MESSAGE)

            far_range = get_weather_for_trip(15.2993, 74.124, future_date_str(30), future_date_str(32), "Goa")
            self.assertEqual(far_range["forecast_status"], "unavailable_range")
            self.assertFalse(far_range["available"])
            self.assertEqual(far_range["forecast_message"], UNAVAILABLE_DATE_MESSAGE)
            self.assertEqual(far_range["days"][0]["status_message"], UNAVAILABLE_DATE_MESSAGE)

            rw = get_route_and_destination_weather(
                "Bengaluru",
                "Manali",
                future_date_str(1),
                future_date_str(3),
                route_result={"suggested_stops": [{"place_name": "Hubballi", "display_name": "Hubballi, Karnataka", "latitude": 15.3647, "longitude": 75.124}]},
                recommendations=get_recommendations("Manali", ["Adventure", "Nature"], 20000, 2)["recommendations"],
            )
            self.assertEqual(len(rw["route_stops_weather"]), 3)
            self.assertEqual(len(rw["daily_weather"]), 3)
            self.assertTrue(any(p["place_name"] == "Solang Valley" for p in rw["selected_places_weather"]))

            # Verify Weather Forecast page displays actual daily cards & selected itinerary places HTML
            self.register_and_login("WxTester", "wx@example.com", "Password123")
            for dest_city in ("Manali", "Goa", "Mysuru"):
                self.client.post(
                    "/weather",
                    data={
                        "origin": "Bengaluru",
                        "destination": dest_city,
                        "start_date": future_date_str(1),
                        "end_date": future_date_str(3),
                    },
                )
                page = self.client.get("/weather")
                self.assertEqual(page.status_code, 200)
                self.assertIn(dest_city.upper().encode("utf-8"), page.data)
                self.assertIn(b"WEATHER FORECAST", page.data)
                self.assertIn(b"Maximum temperature", page.data)
                self.assertIn(b"Feels-like temperature", page.data)
                self.assertIn(b"Rainfall amount", page.data)
                self.assertIn(b"Sunrise / Sunset", page.data)
                if dest_city == "Manali":
                    self.assertIn(b"MANALI WEATHER FORECAST", page.data)
                    self.assertIn(b"SOLANG VALLEY WEATHER FORECAST", page.data)

    # --------------------------------------------------
    # 6. DYNAMIC ROUTING (GOOGLE ROUTES v2 + OSRM FALLBACK + CAB + LEGS)
    # --------------------------------------------------
    def test_maps_service(self):
        recs = get_recommendations("Goa", ["Beaches", "Food"], 15000, 2)["recommendations"]

        def encode_polyline(coords):
            out = []
            prev_lat = 0
            prev_lon = 0
            for lat, lon in coords:
                ilat = int(round(lat * 1e5))
                ilon = int(round(lon * 1e5))
                for val in (ilat - prev_lat, ilon - prev_lon):
                    s = ~(val << 1) if val < 0 else (val << 1)
                    while s >= 0x20:
                        out.append(chr((0x20 | (s & 0x1F)) + 63))
                        s >>= 5
                    out.append(chr(s + 63))
                prev_lat, prev_lon = ilat, ilon
            return "".join(out)

        sample_poly = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
        decoded = decode_polyline(sample_poly)
        self.assertEqual(len(decoded), 3)
        self.assertAlmostEqual(decoded[0][0], 38.5, places=1)

        # 1) Without GOOGLE_MAPS_API_KEY and offline OSRM -> safe unavailable message (zero fabricated routes)
        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.get", side_effect=requests.ConnectionError("offline")):
            no_key_offline = build_travel_route("Goa", recs, "Car", origin="Bengaluru")
        self.assertFalse(no_key_offline["route_available"])
        self.assertIsNone(no_key_offline["distance_km"])
        self.assertEqual(no_key_offline["error_message"], "Route information is currently unavailable.")

        # 2) Without GOOGLE_MAPS_API_KEY -> OSRM road routing + turn-by-turn steps + attraction legs
        b_geo = geocode_place("Bengaluru")
        m_geo = geocode_place("Mysuru")
        osrm_poly = encode_polyline([
            (b_geo["lat"], b_geo["lon"]),
            ((b_geo["lat"] + m_geo["lat"]) / 2.0, (b_geo["lon"] + m_geo["lon"]) / 2.0),
            (m_geo["lat"], m_geo["lon"]),
        ])
        mys_recs = get_recommendations("Mysuru", ["History", "Culture"], 15000, 2)["recommendations"]

        def fake_osrm_get(url, params=None, timeout=10):
            r = MagicMock(status_code=200)
            leg_count = max(1, url.count(";"))
            legs_payload = [
                {
                    "distance": 144200 if leg_count == 1 else 6800,
                    "duration": 9600 if leg_count == 1 else 1080,
                    "summary": "Mysuru Road NH-275",
                    "steps": [
                        {"maneuver": {"type": "depart", "modifier": "left"}, "name": "MG Road", "distance": 500, "duration": 60},
                        {"maneuver": {"type": "turn", "modifier": "right"}, "name": "NH 275", "distance": 12000, "duration": 900},
                    ],
                }
                for _ in range(leg_count)
            ]
            r.json.return_value = {
                "code": "Ok",
                "routes": [{
                    "distance": sum(l["distance"] for l in legs_payload),
                    "duration": sum(l["duration"] for l in legs_payload),
                    "geometry": osrm_poly,
                    "legs": legs_payload,
                }],
            }
            return r

        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.get", side_effect=fake_osrm_get):
            osrm_car = build_travel_route("Mysuru", mys_recs, "Car", origin="Bengaluru")
        self.assertTrue(osrm_car["route_available"])
        self.assertFalse(osrm_car["road_directions_omitted"])
        self.assertEqual(osrm_car["distance_km"], 144.2)
        self.assertTrue(len(osrm_car["steps"]) >= 2)
        self.assertTrue(len(osrm_car["route_coordinates"]) >= 2)
        self.assertTrue(len(osrm_car["attraction_legs"]) >= 1)
        first_leg = osrm_car["attraction_legs"][0]
        self.assertTrue(first_leg["available"])
        self.assertIn("m.uber.com/ul/", first_leg["cab_links"]["uber_url"])
        self.assertIn("book.olacabs.com/", first_leg["cab_links"]["ola_url"])
        self.assertIn("google.com/maps/dir/", first_leg["google_maps_url"])

        # 3) Flight & Train strict rules: NEVER show car road directions
        manali_recs = get_recommendations("Manali", ["Adventure", "Nature"], 25000, 2)["recommendations"]
        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.get", side_effect=fake_osrm_get):
            flight_res = build_travel_route("Manali", manali_recs, "Flight", origin="Bengaluru")
        self.assertTrue(flight_res["route_available"])
        self.assertEqual(flight_res["travel_mode"], "AIR")
        self.assertTrue(flight_res["road_directions_omitted"])
        self.assertEqual(flight_res["steps"], [])
        self.assertGreater(flight_res["distance_km"], 1800)
        self.assertEqual(flight_res["suggested_stops"], [])
        self.assertIn("Aerial flight corridor", flight_res["mode_note"])
        # Local sightseeing legs on arrival in Manali still work via OSRM
        self.assertTrue(any(leg["to_name"] == "Solang Valley" for leg in flight_res["attraction_legs"]))

        _ROUTE_CACHE.clear()
        train_no_key = build_travel_route("Goa", recs, "Train", origin="Mumbai")
        self.assertFalse(train_no_key["route_available"])
        self.assertTrue(train_no_key["road_directions_omitted"])
        self.assertEqual(train_no_key["steps"], [])

        # 4) Explicit Cab Booking Links & Consecutive Attraction Legs verification
        cab_links = build_cab_booking_links(
            "Manali",
            "Solang Valley",
            pickup_coords={"lat": 32.2396, "lon": 77.1887, "display_name": "Manali, Himachal Pradesh"},
            dropoff_coords={"lat": 32.3166, "lon": 77.1569, "display_name": "Solang Valley, Manali"},
        )
        self.assertTrue(cab_links["uber_url"].startswith("https://m.uber.com/ul/?action=setPickup"))
        self.assertIn("dropoff%5Bnickname%5D=Solang+Valley", cab_links["uber_url"])
        self.assertTrue(cab_links["ola_url"].startswith("https://book.olacabs.com/?dsw=yes"))
        self.assertIn("drop_lat=32.3166", cab_links["ola_url"])

        os.environ["OLA_XAPP_TOKEN"] = "test-ola-affiliate"
        try:
            ola_with_tok = build_cab_booking_links("Manali", "Solang Valley")
            self.assertIn("utm_source=test-ola-affiliate", ola_with_tok["ola_url"])
        finally:
            os.environ.pop("OLA_XAPP_TOKEN", None)

        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.get", side_effect=fake_osrm_get):
            manali_legs = compute_consecutive_attraction_legs(geocode_place("Manali"), manali_recs, "Car")
        self.assertTrue(len(manali_legs) >= 2)
        self.assertEqual(manali_legs[0]["from_name"], "Manali")

        # 5) With GOOGLE_MAPS_API_KEY configured
        os.environ["GOOGLE_MAPS_API_KEY"] = "test-maps-key"

        # 5a) Network failure on Compute Routes POST
        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.post", side_effect=requests.ConnectionError("offline")):
            offline = build_travel_route("Goa", recs, "Car", origin="Bengaluru")
        self.assertFalse(offline["route_available"])
        self.assertEqual(offline["error_message"], "Route information is currently unavailable.")

        # 5b) Train with Google TRANSIT empty result does NOT fall back to DRIVE car directions
        empty_transit = MagicMock(status_code=200)
        empty_transit.json.return_value = {"routes": []}
        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.post", return_value=empty_transit):
            tr_empty = build_travel_route("Goa", recs, "Train", origin="Mumbai")
        self.assertFalse(tr_empty["route_available"])
        self.assertTrue(tr_empty["road_directions_omitted"])

        # 5c) Unknown origin and unknown destination
        zero_geo = MagicMock(status_code=200)
        zero_geo.json.return_value = {"status": "ZERO_RESULTS", "results": []}
        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.get", return_value=zero_geo):
            unk = build_travel_route("UnknownDestXYZ", [], "Car", origin="UnknownOrigXYZ")
        self.assertFalse(unk["route_available"])
        self.assertEqual(unk["error_message"], "Route information is currently unavailable.")

        # 5d) Test corridors using mocked Compute Routes v2 POST
        sample_routes = [
            ("Bengaluru", "Mysuru", "Car", 145000, "10800s", False),
            ("Bengaluru", "Goa", "Bus", 560000, "34200s", True),
            ("Delhi", "Jaipur", "Cab", 281000, "18000s", False),
            ("Mumbai", "Goa", "Train", 590000, "39600s", True),
            ("Kochi", "Munnar", "Bike", 130000, "14400s", False),
        ]

        for orig_city, dest_city, t_mode, dist_m, dur_s, expect_long in sample_routes:
            o_geo = geocode_place(orig_city)
            d_geo = geocode_place(dest_city)
            mid_lat = (o_geo["lat"] + d_geo["lat"]) / 2.0
            mid_lon = (o_geo["lon"] + d_geo["lon"]) / 2.0
            corridor_poly = encode_polyline([
                (o_geo["lat"], o_geo["lon"]),
                (mid_lat, mid_lon),
                (d_geo["lat"], d_geo["lon"]),
            ])
            captured_calls = []

            def fake_compute_routes(url, json=None, headers=None, timeout=10, poly=corridor_poly, mode_name=t_mode, dm=dist_m, ds=dur_s):
                captured_calls.append((url, json, headers))
                r = MagicMock(status_code=200)
                if json["travelMode"] == "TRANSIT" and mode_name == "Bus":
                    r.json.return_value = {"routes": []}
                    return r
                r.json.return_value = {
                    "routes": [
                        {
                            "distanceMeters": dm,
                            "duration": ds,
                            "description": "NH Corridor",
                            "polyline": {"encodedPolyline": poly},
                            "legs": [{
                                "distanceMeters": dm,
                                "duration": ds,
                                "steps": [{
                                    "distanceMeters": dm,
                                    "staticDuration": ds,
                                    "navigationInstruction": {"instructions": "Follow corridor"},
                                }],
                            }],
                        }
                    ]
                }
                return r

            _ROUTE_CACHE.clear()
            with patch("services.maps_service.requests.post", side_effect=fake_compute_routes):
                res = build_travel_route(dest_city, recs if dest_city == "Goa" else [], t_mode, origin=orig_city)

            self.assertTrue(res["route_available"], f"Route should succeed for {orig_city} -> {dest_city} ({t_mode})")
            self.assertEqual(captured_calls[0][0], GOOGLE_ROUTES_API_URL)
            self.assertEqual(captured_calls[0][2]["X-Goog-Api-Key"], "test-maps-key")
            self.assertEqual(res["distance_km"], round(dist_m / 1000.0, 1))
            self.assertTrue(res["duration"])
            self.assertEqual(len(res["waypoints"]), 0)

            if expect_long:
                self.assertTrue(len(res["suggested_stops"]) >= 1, f"Expected suggested stops for {orig_city} -> {dest_city}")
                self.assertTrue(all(s["stop_type"] == "Suggested stop" for s in res["suggested_stops"]))
            else:
                self.assertEqual(res["suggested_stops"], [])

            if t_mode in ("Bus", "Train"):
                self.assertTrue(bool(res["mode_note"]), f"Expected transparent mode_note for {t_mode}")

        # Verify Walking request omits routingPreference cleanly
        walk_calls = []

        def fake_walk(url, json=None, headers=None, timeout=10):
            walk_calls.append(json)
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "routes": [{
                    "distanceMeters": 12000,
                    "duration": "9000s",
                    "description": "Local trail",
                    "polyline": {"encodedPolyline": sample_poly},
                    "legs": [{"distanceMeters": 12000, "duration": "9000s"}],
                }]
            }
            return r

        _ROUTE_CACHE.clear()
        with patch("services.maps_service.requests.post", side_effect=fake_walk):
            walk_res = build_travel_route("Mysuru", [], "Walking", origin="Bengaluru")
        self.assertTrue(walk_res["route_available"])
        self.assertNotIn("routingPreference", walk_calls[0])

    # --------------------------------------------------
    # 7. HOTELS & FOOD SERVICES
    # --------------------------------------------------
    def test_hotels_and_food_services(self):
        hotels_budget = recommend_hotels("Mysuru", 5000, "Budget", 2, 3)
        self.assertTrue(len(hotels_budget["hotels"]) > 0)
        self.assertEqual(hotels_budget["primary_hotel"]["category"], "Budget")

        hotels_premium = recommend_hotels("Goa", 50000, "Premium", 2, 3)
        self.assertEqual(hotels_premium["primary_hotel"]["category"], "Premium")

        hotels_unknown = recommend_hotels("Atlantis", 10000, "Moderate", 2, 3)
        self.assertEqual(len(hotels_unknown["hotels"]), 0)

        food_goa = recommend_food("Goa", ["Food"], 15000, 2, 3)
        self.assertTrue(len(food_goa["restaurants"]) > 0)
        food_unknown = recommend_food("Atlantis", ["Food"], 15000, 2, 3)
        self.assertEqual(len(food_unknown["restaurants"]), 0)

    # --------------------------------------------------
    # 8. ITINERARY GENERATOR
    # --------------------------------------------------
    def test_itinerary_generator_cases(self):
        s_date = future_date_str(3)
        # One-day trip
        one_day = generate_itinerary({
            "origin": "Mysuru",
            "destination": "Bengaluru",
            "start_date": s_date,
            "end_date": s_date,
            "travellers": 1,
            "budget": 5000,
            "interests": ["Nature", "Food"],
            "accommodation": "Budget",
            "transport": "Car",
        })
        self.assertEqual(one_day["days"], 1)
        self.assertEqual(one_day["origin"], "Mysuru")
        self.assertEqual(len(one_day["daily_plan"][0]["slots"]), 3)

        # Multi-day + day-wise rainy substitution vs clear day
        day1 = s_date
        day2 = future_date_str(4)
        goa_recs = get_recommendations("Goa", ["Beaches", "History", "Food"], 25000, 2)
        day_wise_weather = {
            "available": True,
            "weather": {
                "condition": "Clear",
                "description": "Clear Sky",
                "temperature": 29,
                "feels_like": 31,
                "weather_date": day1,
            },
            "suggestions": {"weather_category": "clear"},
            "daily_weather": [
                {
                    "day_number": 1,
                    "date": day1,
                    "temperature_min": 22,
                    "temperature_max": 29,
                    "apparent_temperature_max": 31,
                    "precipitation_probability": 5,
                    "weather_condition": "Clear",
                    "description": "Clear Sky",
                    "weather_category": "clear",
                    "available": True,
                },
                {
                    "day_number": 2,
                    "date": day2,
                    "temperature_min": 21,
                    "temperature_max": 25,
                    "apparent_temperature_max": 27,
                    "precipitation_probability": 90,
                    "weather_condition": "Rain",
                    "description": "Heavy Rain",
                    "weather_category": "rainy",
                    "available": True,
                },
            ],
        }
        weather_aware_plan = generate_itinerary(
            {
                "origin": "Mumbai",
                "destination": "Goa",
                "start_date": day1,
                "end_date": day2,
                "travellers": 2,
                "budget": 25000,
                "interests": ["Beaches", "History", "Food"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
            recommendations_result=goa_recs,
            weather_result=day_wise_weather,
        )
        self.assertEqual(weather_aware_plan["daily_plan"][1]["day_weather"]["weather_condition"], "Rain")
        self.assertTrue(
            any(slot["weather_adjusted"] for slot in weather_aware_plan["daily_plan"][1]["slots"]),
            "Rainy day 2 should trigger indoor weather-based adjustment",
        )

        # Hot weather should swap outdoor Afternoon slot to indoor option
        hot_day_weather = {
            "available": True,
            "weather": {
                "condition": "Clear",
                "description": "Very Hot Sun",
                "temperature": 41,
                "feels_like": 44,
                "weather_date": day1,
            },
            "suggestions": {"weather_category": "very_hot"},
            "daily_weather": [
                {
                    "day_number": 1,
                    "date": day1,
                    "temperature_min": 28,
                    "temperature_max": 41,
                    "apparent_temperature_max": 44,
                    "precipitation_probability": 0,
                    "weather_condition": "Clear",
                    "description": "Very Hot Sun",
                    "weather_category": "very_hot",
                    "available": True,
                }
            ],
        }
        hot_recs = get_recommendations("Goa", ["Beaches", "Nature"], 20000, 2)
        hot_plan = generate_itinerary(
            {
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": day1,
                "end_date": day1,
                "travellers": 2,
                "budget": 20000,
                "interests": ["Beaches", "Nature"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
            recommendations_result=hot_recs,
            weather_result=hot_day_weather,
        )
        afternoon_slot = next(s for s in hot_plan["daily_plan"][0]["slots"] if s["time_of_day"] == "Afternoon")
        self.assertTrue(afternoon_slot["weather_adjusted"])
        self.assertIn("peak afternoon", afternoon_slot["adjustment_note"].lower())

        # Multi-day + low budget + weather/maps unavailable
        with patch("services.weather_service.requests.get", side_effect=requests.Timeout("offline")):
            multi = generate_itinerary({
                "origin": "Bengaluru",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": future_date_str(6),
                "travellers": 2,
                "budget": 1000,
                "interests": ["Beaches", "Food"],
                "accommodation": "Moderate",
                "transport": "Bus",
            })
        self.assertEqual(multi["days"], 4)
        self.assertFalse(multi["weather_available"])
        self.assertFalse(multi["maps_available"])
        self.assertEqual(multi["budget_summary"]["budget_status"], "Over Budget")

        # Unknown destination / no recommendations
        no_recs = generate_itinerary({
            "origin": "Bengaluru",
            "destination": "UnknownCity",
            "start_date": s_date,
            "end_date": future_date_str(4),
            "travellers": 2,
            "budget": 10000,
            "interests": ["Beaches"],
            "accommodation": "Budget",
            "transport": "Bus",
        })
        self.assertEqual(len(no_recs["daily_plan"]), 2)
        self.assertTrue(len(no_recs["notices"]) > 0)

    # --------------------------------------------------
    # 9. SAVED TRIPS CRUD, SCHEMA MIGRATION, AUTHORIZATION & END-TO-END FLOW
    # --------------------------------------------------
    def test_full_end_to_end_flow_and_authorization(self):
        # Verify safe migration when opening a legacy DB missing origin and route_json
        legacy_dir = tempfile.TemporaryDirectory()
        legacy_db = os.path.join(legacy_dir.name, "legacy.db")
        conn_leg = sqlite3.connect(legacy_db)
        conn_leg.execute(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn_leg.execute(
            """
            CREATE TABLE trips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                destination TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                travellers INTEGER NOT NULL,
                budget REAL NOT NULL,
                interests TEXT NOT NULL,
                accommodation TEXT NOT NULL,
                transport TEXT NOT NULL,
                itinerary_json TEXT,
                budget_status TEXT,
                estimated_total REAL,
                variant INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn_leg.commit()
        conn_leg.close()
        saved_db_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_db
            db.init_db()
            c_chk = sqlite3.connect(legacy_db)
            cols = {r[1] for r in c_chk.execute("PRAGMA table_info(trips)").fetchall()}
            c_chk.close()
            self.assertIn("origin", cols)
            self.assertIn("route_json", cols)
        finally:
            db.DB_PATH = saved_db_path
            legacy_dir.cleanup()

        s_date = future_date_str(10)
        e_date = future_date_str(13)

        # User A registers, logs in, browses /explore, creates a FROM -> TO trip through all stages
        self.register_and_login("User A", "usera@example.com", "Password123")
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        explore_resp = self.client.get("/explore?q=Manali&state=Himachal+Pradesh")
        self.assertEqual(explore_resp.status_code, 200)
        self.assertIn(b"Manali", explore_resp.data)

        create_resp = self.client.post(
            "/create-trip",
            data={
                "origin": "Mumbai",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "25000",
                "interests": ["Beaches", "Food", "Adventure"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
            follow_redirects=False,
        )
        self.assertEqual(create_resp.status_code, 302)
        self.assertIn("/itinerary", create_resp.headers.get("Location", ""))

        map_resp = self.client.get("/map")
        self.assertEqual(map_resp.status_code, 200)
        self.assertIn(b"Powered by Google Maps", map_resp.data)
        self.assertEqual(self.client.get("/weather").status_code, 200)
        self.assertEqual(self.client.get("/recommendations").status_code, 200)
        self.assertEqual(self.client.get("/budget").status_code, 200)
        itinerary_resp = self.client.get("/itinerary")
        self.assertEqual(itinerary_resp.status_code, 200)
        self.assertIn(b"TRANSPORTATION COST", itinerary_resp.data)
        self.assertIn(b"REMAINING BUDGET", itinerary_resp.data)
        self.assertIn(b'id="results-tabs"', itinerary_resp.data)
        self.assertIn(b'id="route-map-data"', itinerary_resp.data)
        self.assertIn(b"Book a Cab", itinerary_resp.data)
        self.assertIn(b"1. Trip Overview", itinerary_resp.data)
        self.assertIn(b"2. Route &amp; Directions", itinerary_resp.data)
        self.assertIn(b"8. Budget Breakdown", itinerary_resp.data)

        # Save trip
        save_resp = self.client.post("/save-trip", follow_redirects=True)
        self.assertEqual(save_resp.status_code, 200)
        self.assertIn(b"Trip saved to My Trips successfully!", save_resp.data)
        self.assertIn(b"Mumbai", save_resp.data)
        self.assertIn(b"Goa", save_resp.data)

        # Verify duplicate save does NOT create a second identical trip
        self.client.get("/itinerary")
        self.client.post(
            "/create-trip",
            data={
                "origin": "Mumbai",
                "destination": "Goa",
                "start_date": s_date,
                "end_date": e_date,
                "travellers": "2",
                "budget": "25000",
                "interests": ["Beaches", "Food", "Adventure"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
        )
        dup_save = self.client.post("/save-trip", follow_redirects=True)
        self.assertIn(b"already saved", dup_save.data)

        user_a = db.get_user_by_email("usera@example.com")
        trips_a = db.get_user_trips(user_a["id"])
        self.assertEqual(len(trips_a), 1)
        self.assertEqual(trips_a[0]["origin"], "Mumbai")
        trip_id = trips_a[0]["id"]

        # View own saved trip
        view_resp = self.client.get(f"/my-trips/{trip_id}/view", follow_redirects=True)
        self.assertEqual(view_resp.status_code, 200)
        self.assertIn(b"Personalized Travel Plan", view_resp.data)
        self.assertIn(b"Mumbai", view_resp.data)

        # Edit own saved trip
        edit_page = self.client.get(f"/my-trips/{trip_id}/edit")
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn(b"Edit Saved Trip", edit_page.data)

        new_e_date = future_date_str(12)  # Bengaluru -> Mysuru 3 days
        edit_submit = self.client.post(
            f"/my-trips/{trip_id}/edit",
            data={
                "origin": "Bengaluru",
                "destination": "Mysuru",
                "start_date": s_date,
                "end_date": new_e_date,
                "travellers": "2",
                "budget": "12000",
                "interests": ["History", "Culture"],
                "accommodation": "Budget",
                "transport": "Train",
            },
            follow_redirects=True,
        )
        self.assertEqual(edit_submit.status_code, 200)
        self.assertIn(b"Bengaluru", edit_submit.data)
        self.assertIn(b"Mysuru", edit_submit.data)
        self.assertEqual(len(db.get_user_trips(user_a["id"])), 1)

        # Regenerate own saved trip
        regen_resp = self.client.post(f"/my-trips/{trip_id}/regenerate", follow_redirects=True)
        self.assertEqual(regen_resp.status_code, 200)
        self.assertIn(b"Option 2", regen_resp.data)

        # Save updated trip
        save_upd = self.client.post("/save-trip", follow_redirects=True)
        self.assertIn(b"Saved trip updated", save_upd.data)

        # Log out User A and log in User B -> authorization isolation test!
        self.client.get("/logout")
        self.register_and_login("User B", "userb@example.com", "Password123")

        # User B must NOT see User A's trip or access view/edit/regenerate/delete
        my_trips_b = self.client.get("/my-trips")
        self.assertNotIn(b"Mysuru", my_trips_b.data)
        self.assertEqual(self.client.get(f"/my-trips/{trip_id}/view").status_code, 404)
        self.assertEqual(self.client.get(f"/my-trips/{trip_id}/edit").status_code, 404)
        self.assertEqual(self.client.post(f"/my-trips/{trip_id}/regenerate").status_code, 404)
        self.assertEqual(self.client.post(f"/my-trips/{trip_id}/delete").status_code, 404)

        # Verify User A's trip was NOT deleted by User B
        self.assertIsNotNone(db.get_trip_by_id(trip_id, user_a["id"]))

        # Log back in as User A and delete trip
        self.client.get("/logout")
        self.client.post("/login", data={"email": "usera@example.com", "password": "Password123"})
        del_resp = self.client.post(f"/my-trips/{trip_id}/delete", follow_redirects=True)
        self.assertEqual(del_resp.status_code, 200)
        self.assertIn(b"Trip deleted successfully.", del_resp.data)
        self.assertEqual(len(db.get_user_trips(user_a["id"])), 0)

        # 404 error page check
        r_404 = self.client.get("/nonexistent-route-xyz")
        self.assertEqual(r_404.status_code, 404)
        self.assertIn(b"Page Not Found", r_404.data)

        # Final logout
        self.assertEqual(self.client.get("/logout", follow_redirects=False).status_code, 302)

    # --------------------------------------------------
    # 10. FEATURE 9: FIVE-JOURNEY DASHBOARD -> ROUTE -> FUEL COST -> SQLITE CHECK
    # --------------------------------------------------
    def test_dashboard_five_journeys_and_route_costs(self):
        self.register_and_login("JourneyTester", "journey@example.com", "Password123")

        # Verify FROM PLACE and TO DESTINATION inputs are visibly rendered on Dashboard
        dash_html = self.client.get("/dashboard")
        self.assertEqual(dash_html.status_code, 200)
        self.assertIn(b"FROM PLACE / STARTING LOCATION", dash_html.data)
        self.assertIn(b"TO DESTINATION", dash_html.data)
        self.assertIn(b'id="origin"', dash_html.data)
        self.assertIn(b'id="destination"', dash_html.data)

        os.environ["GOOGLE_MAPS_API_KEY"] = "test-key-feature-9"
        s_date = future_date_str(2)
        e_date = future_date_str(4)

        b_geo = geocode_place("Bengaluru")
        m_geo = geocode_place("Manali")
        flight_geo_km = round(haversine_km(b_geo["lat"], b_geo["lon"], m_geo["lat"], m_geo["lon"]), 1)

        journeys = [
            ("Bengaluru", "Mysuru", "Car", "15", "102", 145000, "10800s", ["Historical Places", "Culture"], round((145.0 / 15.0) * 102.0, 2)),
            ("Bengaluru", "Goa", "Bus", "", "", 560000, "34200s", ["Beaches", "Adventure"], max(250, round(560 * 1.8)) * 2),
            ("Bengaluru", "Manali", "Flight", "", "", int(round(flight_geo_km * 1000)), "10800s", ["Adventure", "Nature"], round(2200 + flight_geo_km * 3.5) * 2),
            ("Delhi", "Jaipur", "Bike", "45", "102", 280000, "18000s", ["Historical Places", "Shopping"], round((280.0 / 45.0) * 102.0, 2)),
            ("Mumbai", "Pune", "Cab", "", "", 150000, "10800s", ["Food", "Culture"], round(max(300.0, 150.0 * 14.0), 2)),
        ]

        user_row = db.get_user_by_email("journey@example.com")

        for idx, (orig, dest, t_mode, mileage, fuel, dist_m, dur_s, ints, expected_tc) in enumerate(journeys, 1):
            _ROUTE_CACHE.clear()

            def fake_routes_post(url, json=None, headers=None, timeout=10, dm=dist_m, ds=dur_s, o_city=orig, d_city=dest):
                r = MagicMock(status_code=200)
                if json["travelMode"] == "TRANSIT":
                    r.json.return_value = {"routes": []}
                    return r
                r.json.return_value = {
                    "routes": [{
                        "distanceMeters": dm,
                        "duration": ds,
                        "description": f"{o_city} to {d_city} Highway",
                        "polyline": {"encodedPolyline": ""},
                        "legs": [{
                            "distanceMeters": dm,
                            "duration": ds,
                            "steps": [{"distanceMeters": dm, "staticDuration": ds, "navigationInstruction": {"instructions": "Drive straight"}}],
                        }],
                    }]
                }
                return r

            with patch("services.maps_service.requests.post", side_effect=fake_routes_post):
                submit = self.client.post(
                    "/dashboard",
                    data={
                        "origin": orig,
                        "destination": dest,
                        "start_date": s_date,
                        "end_date": e_date,
                        "travellers": "2",
                        "budget": "35000",
                        "interests": ints,
                        "accommodation": "Moderate",
                        "transport": t_mode,
                        "vehicle_mileage": mileage,
                        "fuel_price": fuel,
                    },
                    follow_redirects=False,
                )
                self.assertEqual(submit.status_code, 302)
                self.assertIn("/itinerary", submit.headers.get("Location", ""))

                results = self.client.get("/itinerary")
                self.assertEqual(results.status_code, 200)
                self.assertIn(orig.encode("utf-8"), results.data)
                self.assertIn(dest.encode("utf-8"), results.data)
                self.assertIn(f"{round(dist_m / 1000.0, 1)} km".encode("utf-8"), results.data)
                self.assertIn(b"TRANSPORTATION COST", results.data)
                self.assertIn(b"REMAINING BUDGET", results.data)
                self.assertIn(b"Book a Cab", results.data)
                if t_mode == "Flight":
                    self.assertIn(b"intentionally hidden for Flight mode", results.data)
                    self.assertNotIn(b'id="toggle-corridor-steps-btn"', results.data)

                # Save trip to SQLite and verify origin, destination, distance, and travel cost saved
                save_res = self.client.post("/save-trip", follow_redirects=True)
                self.assertEqual(save_res.status_code, 200)

        saved_trips = db.get_user_trips(user_row["id"])
        self.assertEqual(len(saved_trips), 5)
        saved_by_dest = {(t["origin"], t["destination"]): t for t in saved_trips}
        for orig, dest, t_mode, _m, _f, dist_m, _ds, _i, expected_tc in journeys:
            row = saved_by_dest[(orig, dest)]
            self.assertEqual(row["transport"], t_mode)
            self.assertEqual(row["route_distance_km"], round(dist_m / 1000.0, 1))
            self.assertAlmostEqual(float(row["estimated_travel_cost"]), float(expected_tc), places=2)

    # --------------------------------------------------
    # 11. DYNAMIC DESTINATION GUIDE (WIKIPEDIA, WIKIVOYAGE, PHOTON, GOOGLE PLACES)
    # --------------------------------------------------
    def test_destination_discovery_and_itinerary_sections(self):
        # 1) Offline fallback preserves honest 'Information currently unavailable' / demo labels
        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=requests.ConnectionError("offline")):
            offline_manali = get_destination_guide("Manali", origin="Bengaluru")
        self.assertTrue(len(offline_manali["tourist_attractions"]) >= 4)
        self.assertEqual(offline_manali["tourist_attractions"][0]["opening_hours"], UNAVAILABLE_TEXT)
        self.assertIn("google.com/maps", offline_manali["tourist_attractions"][0]["google_maps_url"])

        # 2) Mocked open APIs (Wikipedia + Wikivoyage + Photon) for non-demo city Jaipur
        def fake_dest_get(url, params=None, headers=None, timeout=10):
            r = MagicMock(status_code=200)
            if "wikivoyage.org" in url:
                wt = (
                    "==See==\n"
                    "* {{see | name=Hawa Mahal | lat=26.9239 | long=75.8267 | hours=9AM-4:30PM | price=₹50 | content=Iconic five-storey pink sandstone facade.}}\n"
                    "==Do==\n"
                    "* {{do | name=Johari Bazaar Walk | address=Old City | content=Gemstone and bangle shopping street.}}\n"
                    "==Eat==\n"
                    "Jaipur is famous for Dal Baati Churma, Pyaaz Kachori, and Ghevar.\n"
                    "* {{eat | name=LMB Johari Bazaar | address=Johari Bazaar | price=₹400 | content=Classic Rajasthani thali and sweets.}}\n"
                    "==Sleep==\n"
                    "* {{sleep | name=Pearl Palace Heritage | address=Hari Kishan Marg | content=Boutique heritage hotel in central Jaipur.}}\n"
                )
                r.json.return_value = {"parse": {"wikitext": {"*": wt}}}
                return r
            if "wikipedia.org" in url:
                r.json.return_value = {
                    "query": {
                        "pages": {
                            "1": {
                                "title": "Amber Fort",
                                "coordinates": [{"lat": 26.9855, "lon": 75.8513}],
                                "thumbnail": {"source": "https://upload.wikimedia.org/amber.jpg"},
                                "extract": "Historic Rajput hill fort overlooking Maota Lake in Jaipur.",
                            }
                        }
                    }
                }
                return r
            if "photon.komoot.io" in url:
                q_word = (params or {}).get("q", "")
                if q_word == "resort":
                    feats = [{"properties": {"countrycode": "IN", "name": "Rambagh Heritage Resort", "osm_key": "tourism", "osm_value": "resort", "city": "Jaipur"}, "geometry": {"coordinates": [75.808, 26.898]}}]
                elif q_word == "cafe":
                    feats = [{"properties": {"countrycode": "IN", "name": "Tapri Central Cafe", "osm_key": "amenity", "osm_value": "cafe", "city": "Jaipur"}, "geometry": {"coordinates": [75.805, 26.902]}}]
                else:
                    feats = []
                r.json.return_value = {"features": feats}
                return r
            r.json.return_value = {}
            return r

        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=fake_dest_get):
            jaipur = get_destination_guide(
                "Jaipur",
                origin="Delhi",
                start_date=future_date_str(2),
                end_date=future_date_str(4),
                travellers=2,
            )

        self.assertTrue(len(jaipur["api_sources"]) >= 2)
        names_attr = {a["name"] for a in jaipur["tourist_attractions"]}
        self.assertIn("Hawa Mahal", names_attr)
        self.assertIn("Amber Fort", names_attr)
        self.assertIn("Dal Baati Churma", jaipur["food_highlights"])
        self.assertTrue(any(h["accommodation_type"] == "Resorts" and "booking.com" in h["book_hotel_url"] for h in jaipur["hotels"]))
        # Verify unverified Photon resort does NOT invent a fake rupee price or star rating
        rambagh = next(h for h in jaipur["hotels"] if h["name"] == "Rambagh Heritage Resort")
        self.assertEqual(rambagh["price_per_night"], "Check price and availability")
        self.assertIn("check reviews", rambagh["rating_display"].lower())
        self.assertTrue(any(d["name"] == "Dal Baati Churma" for d in jaipur["famous_local_food"]))

        # Verify itinerary integrates live attractions and nearby dining for Jaipur (non-demo city!)
        plan = generate_itinerary(
            {
                "origin": "Delhi",
                "destination": "Jaipur",
                "start_date": future_date_str(2),
                "end_date": future_date_str(4),
                "travellers": 2,
                "budget": 25000,
                "interests": ["History", "Shopping", "Food"],
                "accommodation": "Moderate",
                "transport": "Car",
            },
            destination_guide=jaipur,
        )
        self.assertEqual(len(plan["daily_plan"]), 3)
        self.assertTrue(any(d.get("nearby_dining") for d in plan["daily_plan"]))
        self.assertTrue(any(d.get("meal_recommendations", {}).get("breakfast") for d in plan["daily_plan"]))
        self.assertTrue(any(d.get("meal_recommendations", {}).get("lunch") for d in plan["daily_plan"]))
        self.assertTrue(any(d.get("meal_recommendations", {}).get("dinner") for d in plan["daily_plan"]))
        self.assertTrue(any(d.get("local_dish_tip") for d in plan["daily_plan"]))

        # Verify distinct destination-specific Famous Local Food & Must-Visit Landmarks across Manali, Goa, Bengaluru, Mysuru
        expected_city_sigs = [
            ("Manali", "Atal Tunnel", "Siddu"),
            ("Goa", "Fort Aguada", "Bebinca"),
            ("Bengaluru", "Cubbon Park", "Bisi Bele Bath"),
            ("Mysuru", "Mysore Palace", "Mysore Pak"),
        ]
        for city_nm, iconic_sight, iconic_dish in expected_city_sigs:
            clear_destination_caches()
            with patch("services.destination_service.requests.get", side_effect=fake_dest_get):
                guide = get_destination_guide(city_nm)
            self.assertIn(iconic_sight, [a["name"] for a in guide["tourist_attractions"][:6]])
            self.assertTrue(any(iconic_dish.lower() in d["name"].lower() for d in guide["famous_local_food"]))

        # 3) Verify Google Places API (New v1) connector & photo proxy route when key configured
        os.environ["GOOGLE_PLACES_API_KEY"] = "test-places-key"
        gp_mock = MagicMock(status_code=200)
        gp_mock.json.return_value = {
            "places": [{
                "displayName": {"text": "Royal Google Plaza"},
                "formattedAddress": "MG Road, Bengaluru",
                "location": {"latitude": 12.975, "longitude": 77.605},
                "rating": 4.6,
                "userRatingCount": 1420,
                "priceLevel": "PRICE_LEVEL_MODERATE",
                "regularOpeningHours": {"weekdayDescriptions": ["Monday: 9:00 AM - 6:00 PM"]},
                "editorialSummary": {"text": "Verified landmark from Places API."},
                "primaryTypeDisplayName": {"text": "Landmark"},
                "googleMapsUri": "https://maps.google.com/?cid=123",
                "websiteUri": "https://example.org/hotel",
                "photos": [{"name": "places/abc/photos/xyz"}],
            }]
        }
        clear_destination_caches()
        with patch("services.destination_service.requests.post", return_value=gp_mock), \
             patch("services.destination_service.requests.get", side_effect=fake_dest_get):
            blr = get_destination_guide("Bengaluru", origin="Mysuru")
        self.assertTrue(any("Google Places" in s for s in blr["api_sources"]))
        royal = next(a for a in blr["tourist_attractions"] if a["name"] == "Royal Google Plaza")
        self.assertIn("/api/place-photo?name=", royal["image_url"])
        self.assertIn("9:00 AM", royal["opening_hours"])

        # 4) Verify destination changes results & /itinerary displays new organized tabs
        self.register_and_login("Explorer", "explorer@example.com", "Password123")
        with patch("services.destination_service.requests.get", side_effect=fake_dest_get):
            self.client.post(
                "/create-trip",
                data={
                    "origin": "Bengaluru",
                    "destination": "Manali",
                    "start_date": future_date_str(2),
                    "end_date": future_date_str(4),
                    "travellers": "2",
                    "budget": "25000",
                    "interests": ["Adventure", "Nature"],
                    "accommodation": "Moderate",
                    "transport": "Flight",
                },
            )
            it_res = self.client.get("/itinerary")
            self.assertEqual(it_res.status_code, 200)
            # Tourist Attractions tabs/sections must be removed; Food, Food Shops, Hotels & Route remain
            self.assertNotIn(b'id="tab-attractions"', it_res.data)
            self.assertNotIn(b'id="tab-famous"', it_res.data)
            self.assertNotIn(b'id="tab-things"', it_res.data)
            self.assertNotIn(b"Famous Tourist Attractions", it_res.data)
            self.assertIn(b"Route &amp; Directions", it_res.data)
            self.assertIn(b"Famous Local Food", it_res.data)
            self.assertIn(b"Famous Food Shops &amp; Restaurants", it_res.data)
            self.assertIn(b"Recommended Hotels", it_res.data)
            self.assertIn(b"Book Hotel", it_res.data)
            self.assertIn(b"View on Google Maps", it_res.data)
            self.assertIn(b"Siddu", it_res.data)
            rec_res = self.client.get("/recommendations")
            self.assertEqual(rec_res.status_code, 200)
            self.assertIn(b"Famous Local Food", rec_res.data)
            self.assertIn(b"Famous Food Shops &amp; Restaurants", rec_res.data)
            self.assertIn(b"Recommended Hotels", rec_res.data)
            self.assertNotIn(b"Explore More in Manali", rec_res.data)

    def test_regional_famous_food_shops_state_prompt_and_hotel_budget_ranking(self):
        # Mock OpenStreetMap Nominatim + Photon + Wikivoyage + Wikipedia cleanly offline
        def fake_multi_get(url, params=None, headers=None, timeout=10):
            r = MagicMock(status_code=200)
            if "nominatim.openstreetmap.org" in url:
                q_txt = ((params or {}).get("q") or "").lower()
                if "mumbai" in q_txt:
                    r.json.return_value = [{
                        "name": "Ashok Vada Pav",
                        "display_name": "Ashok Vada Pav, Kirti College Lane, Dadar West, Mumbai, Maharashtra",
                        "lat": "19.0195",
                        "lon": "72.8335",
                        "class": "amenity",
                        "type": "fast_food",
                        "address": {"road": "Kirti College Lane", "suburb": "Dadar West", "city": "Mumbai", "state": "Maharashtra"},
                        "extratags": {"diet:vegetarian": "only"},
                    }]
                    return r
                if "ahmedabad" in q_txt:
                    r.json.return_value = [{
                        "name": "Das Khaman House",
                        "display_name": "Das Khaman House, Ashram Road, Navrangpura, Ahmedabad, Gujarat",
                        "lat": "23.0385",
                        "lon": "72.5675",
                        "class": "shop",
                        "type": "sweets",
                        "address": {"road": "Ashram Road", "suburb": "Navrangpura", "city": "Ahmedabad", "state": "Gujarat"},
                        "extratags": {"diet:vegetarian": "only"},
                    }]
                    return r
                if "hyderabad" in q_txt:
                    r.json.return_value = [{
                        "name": "Paradise Biryani",
                        "display_name": "Paradise Biryani, SD Road, Secunderabad, Hyderabad, Telangana",
                        "lat": "17.4412",
                        "lon": "78.4876",
                        "class": "amenity",
                        "type": "restaurant",
                        "address": {"road": "SD Road", "suburb": "Secunderabad", "city": "Hyderabad", "state": "Telangana"},
                        "extratags": {"cuisine": "biryani;hyderabadi"},
                    }]
                    return r
                if "bengaluru" in q_txt:
                    r.json.return_value = [{
                        "name": "Vidyarthi Bhavan",
                        "display_name": "Vidyarthi Bhavan, Gandhi Bazaar, Basavanagudi, Bengaluru, Karnataka",
                        "lat": "12.9450",
                        "lon": "77.5713",
                        "class": "amenity",
                        "type": "restaurant",
                        "address": {"road": "Gandhi Bazaar", "suburb": "Basavanagudi", "city": "Bengaluru", "state": "Karnataka"},
                        "extratags": {"diet:vegetarian": "only"},
                    }]
                    return r
                if "kolkata" in q_txt:
                    r.json.return_value = [{
                        "name": "Nizam's Kathi Roll",
                        "display_name": "Nizam's, Hogg Street, New Market, Kolkata, West Bengal",
                        "lat": "22.5612",
                        "lon": "88.3522",
                        "class": "amenity",
                        "type": "fast_food",
                        "address": {"road": "Hogg Street", "suburb": "New Market", "city": "Kolkata", "state": "West Bengal"},
                        "extratags": {},
                    }]
                    return r
                r.json.return_value = []
                return r
            if "photon.komoot.io" in url:
                q_word = (params or {}).get("q", "")
                if q_word == "hotel":
                    feats = [
                        {"properties": {"countrycode": "IN", "name": "Grand Palace Luxury Hotel", "osm_key": "tourism", "osm_value": "hotel", "city": "Mumbai"}, "geometry": {"coordinates": [72.833, 19.015]}},
                        {"properties": {"countrycode": "IN", "name": "Seaside Budget Inn", "osm_key": "tourism", "osm_value": "hotel", "city": "Mumbai"}, "geometry": {"coordinates": [72.831, 19.012]}},
                    ]
                elif q_word == "resort":
                    feats = [
                        {"properties": {"countrycode": "IN", "name": "Arabian Beach Resort", "osm_key": "tourism", "osm_value": "resort", "city": "Mumbai"}, "geometry": {"coordinates": [72.825, 19.010]}},
                    ]
                elif q_word == "guest house":
                    feats = [
                        {"properties": {"countrycode": "IN", "name": "Dadar Cozy Homestay", "osm_key": "tourism", "osm_value": "guest_house", "city": "Mumbai"}, "geometry": {"coordinates": [72.840, 19.020]}},
                    ]
                else:
                    feats = []
                r.json.return_value = {"features": feats}
                return r
            if "wikivoyage.org" in url:
                r.json.return_value = {"parse": {"wikitext": {"*": "==Sleep==\n* {{sleep | name=Midtown Heritage Hotel | lat=19.017 | long=72.835 | content=Central stay.}}"}}}
                return r
            if "wikipedia.org" in url:
                r.json.return_value = {"query": {"pages": {}}}
                return r
            r.json.return_value = {}
            return r

        # 1) Five major culinary cities produce authentic signature dishes & real shops
        expected_targets = [
            ("Mumbai", "Vada Pav", "Ashok Vada Pav"),
            ("Ahmedabad, Gujarat", "Dhokla", "Das Khaman House"),
            ("Hyderabad", "Hyderabadi Biryani", "Paradise Biryani"),
            ("Bengaluru", "Masala Dosa", "Vidyarthi Bhavan"),
            ("Kolkata", "Kathi Roll", "Nizam's Kathi Roll"),
        ]
        for city_query, sig_dish, sig_shop in expected_targets:
            clear_destination_caches()
            with patch("services.destination_service.requests.get", side_effect=fake_multi_get):
                guide = get_destination_guide(city_query, budget=18000, start_date=future_date_str(2), end_date=future_date_str(4), travellers=2)
            dish_names = [d["name"] for d in guide["famous_local_food"]]
            self.assertTrue(any(sig_dish.lower() in dn.lower() for dn in dish_names), f"Expected {sig_dish} in {city_query}: {dish_names}")
            shop_names = [s["name"] for s in guide["restaurants"]]
            self.assertIn(sig_shop, shop_names, f"Expected real food shop {sig_shop} in {city_query}")
            matched_shop = next(s for s in guide["restaurants"] if s["name"] == sig_shop)
            self.assertIn("google.com/maps", matched_shop["google_maps_url"])
            self.assertIn("google.com/maps/dir", matched_shop["directions_url"])

        # 2) Selecting a state ('Gujarat') resolves to Ahmedabad, Gujarat and prompts specific city choice
        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=fake_multi_get):
            guj = get_destination_guide("Gujarat", budget=20000)
        self.assertTrue(guj["is_state_input"])
        self.assertEqual(guj["destination"], "Ahmedabad")
        self.assertIn("Gujarat", guj["resolved_city_label"])
        self.assertIn("Surat", guj["state_city_choices"])
        self.assertTrue(any("Dhokla" in d["name"] for d in guj["famous_local_food"]))

        # 3) Budget-based hotel ranking: Low budget prioritizes Budget/Homestays; High budget prioritizes Luxury/Resorts
        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=fake_multi_get):
            low_mumbai = get_destination_guide(
                "Mumbai",
                budget=5000,
                accommodation="Budget",
                start_date=future_date_str(2),
                end_date=future_date_str(5),
                travellers=2,
            )
            high_mumbai = get_destination_guide(
                "Mumbai",
                budget=120000,
                accommodation="Premium",
                start_date=future_date_str(2),
                end_date=future_date_str(5),
                travellers=2,
            )
        self.assertEqual(low_mumbai["hotel_budget_tier"], "low")
        self.assertIn(low_mumbai["hotels"][0]["accommodation_type"], ("Budget Hotels", "Homestays"))
        self.assertEqual(low_mumbai["hotels"][0]["budget_fit_badge"], "Budget-Friendly Match")
        self.assertEqual(high_mumbai["hotel_budget_tier"], "high")
        self.assertIn(high_mumbai["hotels"][0]["accommodation_type"], ("Luxury Hotels", "Resorts"))
        self.assertEqual(high_mumbai["hotels"][0]["budget_fit_badge"], "Premium & Luxury Pick")

    def test_food_images_delhi_vegetarian_filter_and_place_photo_fallback(self):
        """Verify Wikimedia Commons + Wikipedia venue image enrichment, Delhi dishes, veg filters, and /api/place-photo food fallback."""
        def fake_image_pipeline(url, params=None, headers=None, timeout=10):
            r = MagicMock(status_code=200)
            if "commons.wikimedia.org" in url:
                titles_param = (params or {}).get("titles", "")
                pages = {}
                for idx, raw_t in enumerate(titles_param.split("|"), start=1):
                    t_clean = raw_t.strip()
                    pages[str(idx)] = {
                        "title": t_clean,
                        "imageinfo": [{"mime": "image/jpeg", "thumburl": f"https://thumb.wikimedia.org/mock/{idx}.jpg"}],
                    }
                r.json.return_value = {"query": {"pages": pages}}
                return r
            if "wikipedia.org" in url:
                titles_param = (params or {}).get("titles", "")
                pages = {}
                for idx, raw_t in enumerate(titles_param.split("|"), start=1):
                    t_clean = raw_t.strip()
                    if "Chole" in t_clean or "Paratha" in t_clean or "Karim" in t_clean or "Vidyarthi" in t_clean:
                        pages[str(idx)] = {
                            "title": t_clean,
                            "thumbnail": {"source": f"https://thumb.wikimedia.org/wiki/{idx}.jpg"},
                            "extract": f"{t_clean} is a historic restaurant and food landmark in India.",
                        }
                    elif "Imperial" in t_clean:
                        pages[str(idx)] = {
                            "title": t_clean,
                            "thumbnail": {"source": "https://thumb.wikimedia.org/wiki/imperial_delhi.jpg"},
                            "extract": "The Imperial is a historic luxury hotel in New Delhi, India.",
                        }
                    elif "Konkan" in t_clean:
                        pages[str(idx)] = {
                            "title": "Konkan",
                            "thumbnail": {"source": "https://thumb.wikimedia.org/wiki/Dabhol_Beach.jpg"},
                            "extract": "Konkan is a coastal division of western Maharashtra.",
                        }
                r.json.return_value = {"query": {"pages": pages}}
                return r
            if "nominatim.openstreetmap.org" in url:
                q_txt = ((params or {}).get("q") or "").lower()
                if "delhi" in q_txt:
                    r.json.return_value = [
                        {
                            "name": "Karim's",
                            "display_name": "Karim's, Jama Masjid, Old Delhi, Delhi",
                            "lat": "28.6492",
                            "lon": "77.2337",
                            "class": "amenity",
                            "type": "restaurant",
                            "address": {"road": "Gali Kababian", "suburb": "Old Delhi", "city": "Delhi", "state": "Delhi"},
                            "extratags": {"cuisine": "mughlai;kebab", "wikipedia": "en:Karim's"},
                        },
                        {
                            "name": "Local Unphotographed Chaat Corner",
                            "display_name": "Local Unphotographed Chaat Corner, Paharganj, New Delhi, Delhi",
                            "lat": "28.6440",
                            "lon": "77.2130",
                            "class": "amenity",
                            "type": "fast_food",
                            "address": {"road": "Main Bazaar", "suburb": "Paharganj", "city": "Delhi", "state": "Delhi"},
                            "extratags": {"diet:vegetarian": "only"},
                        },
                        {
                            "name": "Konkan",
                            "display_name": "Konkan, Connaught Place, New Delhi, Delhi",
                            "lat": "28.6315",
                            "lon": "77.2167",
                            "class": "amenity",
                            "type": "restaurant",
                            "address": {"road": "Outer Circle", "suburb": "Connaught Place", "city": "Delhi", "state": "Delhi"},
                            "extratags": {"cuisine": "seafood"},
                        },
                    ]
                    return r
                r.json.return_value = []
                return r
            if "wikivoyage.org" in url:
                r.json.return_value = {"parse": {"wikitext": {"*": (
                    "==Eat==\n* {{eat | name=Haldiram's | address=Chandni Chowk, Delhi | price=₹90 thali | content=Famous vegetarian chaat, chole bhature and sweets.}}\n"
                    "==Sleep==\n===Luxury===\n* {{sleep | name=The Imperial | address=Janpath, New Delhi | content=Historic luxury heritage hotel.}}\n"
                    "===Budget===\n* {{sleep | name=Paharganj Backpacker Stay | address=Paharganj, Delhi | content=Clean budget lodging near New Delhi station.}}\n"
                )}}}
                return r
            if "photon.komoot.io" in url:
                r.json.return_value = {"features": []}
                return r
            r.json.return_value = {}
            return r

        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=fake_image_pipeline):
            delhi = get_destination_guide("Delhi", budget=15000, start_date=future_date_str(2), end_date=future_date_str(4), travellers=2)

        delhi_dishes = [d["name"] for d in delhi["famous_local_food"]]
        self.assertTrue(any("Chole Bhature" in dn for dn in delhi_dishes))
        self.assertTrue(any("Paratha" in dn for dn in delhi_dishes))
        self.assertIn("Vegetarian", delhi["food_categories"])

        karims = next(r for r in delhi["restaurants"] if r["name"] == "Karim's")
        self.assertTrue(karims["has_verified_photo"])
        self.assertIn("/api/media-proxy", karims["image_url"])
        self.assertIn("thumb.wikimedia.org", karims["image_url"])
        self.assertFalse(karims["is_veg_friendly"])

        local_veg = next(r for r in delhi["restaurants"] if r["name"] == "Local Unphotographed Chaat Corner")
        # Unphotographed local shop gets a dish-matched 16:9 preview while clearly marked as illustrative fallback
        self.assertFalse(local_veg["has_verified_photo"])
        self.assertIn("/static/images/fallbacks/dining/aloo_chaat.jpg", local_veg["image_url"])
        self.assertTrue(local_veg["is_veg_friendly"])
        self.assertIn("vegetarian", local_veg["filter_category"].lower())

        konkan_spot = next(r for r in delhi["restaurants"] if r["name"] == "Konkan")
        self.assertFalse(konkan_spot["has_verified_photo"])
        self.assertNotIn("Dabhol_Beach", konkan_spot["image_url"])

        imperial_hotel = next(h for h in delhi["hotels"] if h["name"] == "The Imperial")
        self.assertTrue(imperial_hotel["has_verified_photo"])
        self.assertIn("imperial_delhi.jpg", imperial_hotel["image_url"])

        budget_hotel = next(h for h in delhi["hotels"] if h["name"] == "Paharganj Backpacker Stay")
        self.assertFalse(budget_hotel["has_verified_photo"])
        self.assertTrue(budget_hotel["image_url"].startswith("/static/images/fallbacks/stays/budget_"))

        # Verify Bengaluru & Mysuru updated famous dish lists + varied stay category images
        clear_destination_caches()
        with patch("services.destination_service.requests.get", side_effect=fake_image_pipeline):
            blr = get_destination_guide("Bengaluru", budget=15000)
            mys = get_destination_guide("Mysuru", budget=15000)
        self.assertTrue(any("Medu Vada" in d["name"] for d in blr["famous_local_food"]))
        self.assertTrue(any("Bisi Bele Bath" in d["name"] for d in mys["famous_local_food"]))
        hotel_imgs = [h["image_url"] for h in blr["hotels"]]
        self.assertTrue(len(set(hotel_imgs)) >= 2, f"Expected varied stay images across hotel cards: {hotel_imgs}")
        self.assertTrue(all(u.startswith("/static/images/fallbacks/stays/") or u.startswith("/api/media-proxy") for u in hotel_imgs))

        # Verify /api/place-photo and /api/media-proxy fallbacks + allowlist security
        self.register_and_login("Foodie", "foodie@example.com", "Password123")
        with patch("app.fetch_google_place_photo_bytes", return_value=(None, None)):
            photo_fallback_res = self.client.get("/api/place-photo?name=places/fake/photos/1&fallback=food")
        self.assertEqual(photo_fallback_res.status_code, 302)
        self.assertIn("/static/images/fallbacks/dining/indian_thali.jpg", photo_fallback_res.location)

        proxy_blocked = self.client.get("/api/media-proxy?url=https://evil.example.com/a.jpg&fallback=/static/images/fallbacks/stays/resort_1.jpg")
        self.assertEqual(proxy_blocked.status_code, 302)
        self.assertIn("/static/images/fallbacks/stays/resort_1.jpg", proxy_blocked.location)

        # Verify itinerary & recommendations templates display "Famous Food You Must Try", 3-col food & hotel grids, and 16:9 wrappers
        with patch("services.destination_service.requests.get", side_effect=fake_image_pipeline):
            self.client.post(
                "/create-trip",
                data={
                    "origin": "Mumbai",
                    "destination": "Delhi",
                    "start_date": future_date_str(2),
                    "end_date": future_date_str(4),
                    "travellers": "2",
                    "budget": "20000",
                    "interests": ["Food", "Culture"],
                    "accommodation": "Moderate",
                    "transport": "Train",
                },
            )
            it_res = self.client.get("/itinerary")
            rec_res = self.client.get("/recommendations")
        self.assertIn(b"Famous Food You Must Try", it_res.data)
        self.assertIn(b"food-recommendations-grid", it_res.data)
        self.assertIn(b"stays-recommendations-grid", it_res.data)
        self.assertIn(b"poi-img-wrap", it_res.data)
        self.assertIn(b'loading="lazy"', it_res.data)
        self.assertIn(b"Famous Food You Must Try", rec_res.data)
        self.assertIn(b'data-filter-value="vegetarian"', rec_res.data)


if __name__ == "__main__":
    unittest.main()
