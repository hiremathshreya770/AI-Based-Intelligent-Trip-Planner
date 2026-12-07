# AI-Based Intelligent Trip Planner

## 1. Project Description
**AI-Based Intelligent Trip Planner** is a full-stack web application built with Python Flask, SQLite, HTML, CSS, and JavaScript. It lets travellers plan real **FROM → TO** trips across India in one unified workflow—combining dynamic corridor routing via **Google Maps Platform Routes API v2 (Compute Routes)**, route and day-wise weather forecasts via **Open-Meteo**, content-based tourist attraction recommendations, itemized budget estimation, demo hotel and local food suggestions, day-wise itinerary scheduling, and saved trip management.

## 2. Problem Statement
Planning a trip typically forces travellers to switch across multiple websites to look up routes and travel times between cities, check forecast weather along the route and across stay dates, shortlist attractions matching their interests, estimate expenses, and organize a practical day-by-day schedule.

## 3. Objectives
- Plan realistic **FROM → TO** trips with transport modes (`Car`, `Bike`, `Bus`, `Train`, `Flight`, `Cab`) and travel dates.
- Compute real route distance, estimated travel time, turn-by-turn road steps (for supported road modes), and consecutive sightseeing leg directions dynamically via Google Maps **Compute Routes v2** (with **OpenStreetMap OSRM** road routing when `GOOGLE_MAPS_API_KEY` is not set).
- Retrieve route checkpoint weather and destination **day-wise weather** forecasts from **Open-Meteo** (no API key required), without fabricating forecasts beyond the API horizon.
- Recommend relevant tourist attractions using an explainable **content-based filtering** engine factoring in interests, budget, destination, and weather suitability.
- Estimate trip expenses clearly in Indian Rupees (`₹`) and compare them against the user's budget.
- Generate a day-wise Morning/Afternoon/Evening itinerary that integrates travel route leg times, day-by-day weather checks, hotels, and local restaurants, with secure saved-trip persistence in SQLite.

## 4. Main Features

### Implemented Features
- **User Authentication & Authorization**: Registration, login, logout, Werkzeug password hashing, Flask session security, and protected routes.
- **FROM → TO Trip Preferences Form**: Validates Origin (`From`), Destination (`To`, cannot match Origin), Start/End dates (valid, no past/reversed dates), Travellers, Budget (`₹`), Interests, Accommodation tier, and Transport mode (`Car`, `Bike`, `Bus`, `Train`, `Flight`, `Cab`).
- **India-Wide Destination Dataset (`data/india_places.csv`) & Explore Page (`/explore`)**: Indexed by `place_id` (`IN-001`..`IN-148`) with 148 destinations across all 28 States and 8 Union Territories, browsable via `/explore` with search/state filters and autocomplete.
- **Dynamic Routes, Interactive Map & Sightseeing Legs (`services/maps_service.py`)**: Server-side routing via Google Maps **Routes API v2** (`GOOGLE_MAPS_API_KEY`) or external **OpenStreetMap OSRM** when no Google key is configured (Flight shows geodesic corridor without road steps; Train strictly uses transit or marks transit unavailable rather than showing car road directions). Renders an interactive **Leaflet.js** map (with offline SVG fallback), `"Suggested stop"` markers from `india_places.csv`, consecutive tourist attraction route legs (`Stop 1`, `Stop 2`, ...), step-by-step **Get Directions**, and **Open in Google Maps** links.
- **External Cab Booking Redirection (Uber & Ola)**: **Book a Cab** modal opens official **Uber Universal Deep Link** and **Ola Web Deep Link** URLs with pre-filled pickup and selectable destination/attraction coordinates (never simulates live cab prices or bookings).
- **Open-Meteo Route & Day-Wise Weather (`services/weather_service.py`)**: Fetches departure-day route checkpoint weather plus full day-wise destination weather (`date`, min/max temperature, precipitation probability, WMO condition, wind, sunrise/sunset). Dates outside Open-Meteo's forecast window (~16 days) are marked `"Forecast unavailable"` / `"Weather forecast is not available yet for this travel date."` without fabrication.
- **Content-Based Recommendation Engine**: Scores attractions (`0.60 × Interest Score + 0.25 × Budget Score + 0.15 × Destination Score` + weather suitability adjustment) using local demo attraction data for Goa, Mysuru, Manali, and Bengaluru.
- **Budget Estimation Module**: Calculates Accommodation, Food, Transport, Activities, and Other Expenses using clearly labelled demo rates and reports `Within Budget` or `Over Budget`.
- **Hotel & Food Recommendations**: Ranks clearly labelled demo stays and local restaurants by preference, budget, food interest, and weather.
- **Day-Wise Itinerary Generator & Saved Trips (`/my-trips`)**: Integrates FROM → TO route leg timing, day-specific weather substitutions, Morning/Afternoon/Evening slots, deterministic regeneration, and SQLite persistence (`origin`, `destination`, `route_json`, `itinerary_json`) with live route/weather reconstruction on view.

## 5. Technologies Used
- **Frontend**: HTML5, CSS3, Vanilla JavaScript (dual From/To autocomplete via `/api/places`)
- **Backend**: Python, Flask
- **Database & Place Dataset**: SQLite (`users` and `trips` tables with parameterized queries + automatic schema migration for `origin` and `route_json`) and `data/india_places.csv`
- **External APIs**:
  - **Open-Meteo Forecast API** (`https://api.open-meteo.com/v1/forecast`, no API key required)
  - **Google Maps Platform Routes API v2** (`https://routes.googleapis.com/directions/v2:computeRoutes`, server-side only via `GOOGLE_MAPS_API_KEY`; optional Geocoding fallback)
- **Testing & Security**: Python `unittest`, Werkzeug password hashing, `python-dotenv`

## 6. System Workflow

```text
Register / Login
      ↓
  Dashboard
      ↓
Create Trip (From, To, Dates, Travellers, Budget, Interests, Stay, Transport)
      ↓
Travel Route (/map — Compute Routes v2 Distance, Time, Polyline, Suggested Stops)
      ↓
Weather Information (/weather — Route Checkpoint + Destination Day-Wise Forecast)
      ↓
AI Recommendations (/recommendations — Weather-Aware Attraction Ranking)
      ↓
Budget Summary (/budget — Accommodation + Food + Transport + Activities + Other)
      ↓
Personalized Day-Wise Itinerary (/itinerary — Route + Day-Wise Weather + Hotels + Food)
      ↓
Save Trip → My Trips (View Live Route/Weather / Edit / Regenerate / Delete)
```

## 7. Project Structure

```text
AI_Trip_Planner/
├── app.py
├── requirements.txt
├── README.md
├── .env.example
├── .gitignore
├── data/
│   ├── india_places.csv
│   └── famous_local_food.json
├── database/
│   ├── __init__.py
│   ├── db.py
│   └── trip_planner.db
├── services/
│   ├── __init__.py
│   ├── recommendation.py
│   ├── budget_calculator.py
│   ├── weather_service.py
│   ├── maps_service.py
│   ├── hotel_service.py
│   ├── food_service.py
│   ├── destination_service.py
│   └── itinerary_generator.py
├── templates/
│   ├── _navbar.html
│   ├── _trip_form.html
│   ├── _cab_modal.html
│   ├── index.html
│   ├── register.html
│   ├── login.html
│   ├── dashboard.html
│   ├── explore.html
│   ├── create_trip.html
│   ├── recommendations.html
│   ├── budget.html
│   ├── weather.html
│   ├── map.html
│   ├── itinerary.html
│   ├── my_trips.html
│   └── error.html
├── static/
│   ├── css/
│   │   └── style.css
│   └── js/
│       └── script.js
└── tests/
    ├── __init__.py
    └── test_app.py
```

## 8. Installation & Environment Setup

1. Navigate to `AI_Trip_Planner` and install dependencies:
   ```bash
   cd AI_Trip_Planner
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env`:
   ```bash
   copy .env.example .env
   ```
3. Configure `.env` (never commit `.env` to Git):
   ```text
   GOOGLE_MAPS_API_KEY=your_google_maps_api_key
   GOOGLE_PLACES_API_KEY=optional_google_places_api_key
   OLA_XAPP_TOKEN=optional_ola_xapp_token
   SECRET_KEY=your_random_secret_key
   ```
   - **Routing setup (`GOOGLE_MAPS_API_KEY`)**: Optional for road routing — when `GOOGLE_MAPS_API_KEY` is omitted, road modes (`Car`, `Bike`, `Bus`, `Cab`) use the external OpenStreetMap **OSRM** Routing API (`https://router.project-osrm.org`). When configured, server-side requests use **Google Maps Routes API v2** (via `X-Goog-Api-Key`, never exposed to HTML/JS), including transit lookup for `Train`. If routing APIs fail or are unreachable, `/map` and Itinerary **Route & Directions** show `"Route information is currently unavailable."`.
   - **Destination Explorer (`GOOGLE_PLACES_API_KEY` optional)**: Free destination discovery works out-of-the-box via **Wikipedia API & Wikimedia Commons** (dish & venue photos, summaries), **Wikivoyage API** (`Eat`/`Drink`/`Sleep` guides & local cuisine notes), **OpenStreetMap Nominatim Food Search** (dish-specific food shops & eateries), and **OpenStreetMap Photon API** (hotels, resorts, homestays, hostels, cafes, restaurants). When a user selects a state (e.g., `Gujarat`), results are automatically labelled by city (e.g., `Ahmedabad, Gujarat`) with city-selection links. Adding `GOOGLE_PLACES_API_KEY` (or enabling Places API (New) on `GOOGLE_MAPS_API_KEY`) additionally retrieves live Google ratings, review counts, dish shop matches, and Place Photos via `/api/place-photo`. Missing fields display `"Check price and availability"` or `"Check customer reviews on Google Maps"` without fabrication.
   - **External Cab & Hotel Deep Links (`OLA_XAPP_TOKEN`)**: Uber (`https://m.uber.com/ul/`), Ola (`https://book.olacabs.com/`), and Booking.com / Google Hotels links redirect to official providers without simulating prices or live bookings.
   - **Open-Meteo weather setup**: No API key needed. If Open-Meteo is unreachable, the app shows `"Live weather information is currently unavailable."`. For dates beyond Open-Meteo's forecast range (~16 days), those dates clearly display `"Forecast unavailable"` rather than fabricated data.

## 9. How to Run the Application & Tests

Start the Flask server from inside `AI_Trip_Planner`:
```bash
python app.py
```
Then open `http://127.0.0.1:5000/`.

Run the automated `unittest` suite:
```bash
python -m unittest discover -s tests -v
```

## 10. Limitations
- Attraction entries (`DEMO_ATTRACTIONS`), demo hotels, demo restaurants, and itemized rupee cost rates (including distance-based cab estimates) are **local development estimates** for sample hubs (Goa, Mysuru, Manali, Bengaluru)—not live availability, live Uber/Ola prices, or live booking confirmations.
- `Train` requires live transit API coverage (e.g. Google Routes `TRANSIT`); road directions are intentionally omitted for `Flight` and `Train`. Public OSRM routing is subject to external network availability and third-party rate limits.
- Open-Meteo provides daily forecasts only within its operational ~16-day forecast horizon; trips planned farther in advance cannot display specific future forecasts until closer to departure.
