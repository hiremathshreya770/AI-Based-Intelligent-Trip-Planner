import json
import os
import sqlite3

# Store the SQLite database file inside the database/ folder unless DATABASE_PATH is configured
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH") or os.path.join(BASE_DIR, "trip_planner.db")


def get_db_connection():
    """Open and return a SQLite connection with dictionary-like row access."""
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Create the users and trips tables if they do not already exist."""
    conn = get_db_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                origin TEXT NOT NULL DEFAULT '',
                destination TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                travellers INTEGER NOT NULL,
                budget REAL NOT NULL,
                interests TEXT NOT NULL,
                accommodation TEXT NOT NULL,
                transport TEXT NOT NULL,
                route_distance_km REAL,
                route_duration TEXT,
                estimated_travel_cost REAL,
                vehicle_mileage REAL,
                fuel_price REAL,
                route_json TEXT,
                itinerary_json TEXT,
                budget_status TEXT,
                estimated_total REAL,
                variant INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )
        # Safe in-place migration preserving all existing records
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(trips)").fetchall()
        }
        migrations = [
            ("origin", "TEXT NOT NULL DEFAULT ''"),
            ("route_distance_km", "REAL"),
            ("route_duration", "TEXT"),
            ("estimated_travel_cost", "REAL"),
            ("vehicle_mileage", "REAL"),
            ("fuel_price", "REAL"),
            ("route_json", "TEXT"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE trips ADD COLUMN {col_name} {col_def}")
        conn.commit()
    finally:
        conn.close()


def create_user(name, email, hashed_password):
    """Insert a new user with a hashed password. Returns True if created, False if email exists."""
    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO users (name, email, password) VALUES (?, ?, ?)",
            (name, email, hashed_password),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_user_by_email(email):
    """Fetch a single user record by email using a parameterized query."""
    conn = get_db_connection()
    try:
        user = conn.execute(
            "SELECT id, name, email, password, created_at FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        return user
    finally:
        conn.close()


def _serialize_interests(interests):
    """Store interests list as canonical JSON for clean persistence and duplicate checks."""
    return json.dumps(list(interests or []))


def _row_to_trip_dict(row):
    """Convert a SQLite trip row into a safe Python dictionary."""
    if row is None:
        return None
    try:
        interests = json.loads(row["interests"]) if row["interests"] else []
    except (ValueError, TypeError):
        interests = []

    itinerary_snapshot = None
    if row["itinerary_json"]:
        try:
            itinerary_snapshot = json.loads(row["itinerary_json"])
        except (ValueError, TypeError):
            itinerary_snapshot = None

    route_snapshot = None
    if row["route_json"]:
        try:
            route_snapshot = json.loads(row["route_json"])
        except (ValueError, TypeError):
            route_snapshot = None

    keys = set(row.keys())
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "origin": row["origin"] if "origin" in keys else "",
        "destination": row["destination"],
        "start_date": row["start_date"],
        "end_date": row["end_date"],
        "travellers": row["travellers"],
        "budget": int(row["budget"]) if float(row["budget"]).is_integer() else row["budget"],
        "interests": interests,
        "accommodation": row["accommodation"],
        "transport": row["transport"],
        "route_distance_km": row["route_distance_km"] if "route_distance_km" in keys else None,
        "route_duration": row["route_duration"] if "route_duration" in keys else None,
        "estimated_travel_cost": row["estimated_travel_cost"] if "estimated_travel_cost" in keys else None,
        "vehicle_mileage": row["vehicle_mileage"] if "vehicle_mileage" in keys else None,
        "fuel_price": row["fuel_price"] if "fuel_price" in keys else None,
        "route_snapshot": route_snapshot,
        "itinerary_snapshot": itinerary_snapshot,
        "budget_status": row["budget_status"],
        "estimated_total": row["estimated_total"],
        "variant": row["variant"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def save_trip(
    user_id,
    trip_data,
    itinerary_summary=None,
    budget_status=None,
    estimated_total=None,
    variant=0,
    route_summary=None,
    route_distance_km=None,
    route_duration=None,
    estimated_travel_cost=None,
):
    """
    Save a trip for a logged-in user.

    Prevents accidental duplicate saving of an identical trip by updating the
    existing row if origin, destination, dates, travellers, budget, interests,
    accommodation, and transport all match. Returns (trip_id, created_new).
    """
    origin_val = trip_data.get("origin", "")
    mileage_val = trip_data.get("vehicle_mileage")
    fuel_val = trip_data.get("fuel_price")
    eff_dist = route_distance_km if route_distance_km is not None else trip_data.get("route_distance_km")
    interests_json = _serialize_interests(trip_data.get("interests"))
    route_json = json.dumps(route_summary) if route_summary is not None else None
    itinerary_json = json.dumps(itinerary_summary) if itinerary_summary is not None else None

    conn = get_db_connection()
    try:
        existing = conn.execute(
            """
            SELECT id FROM trips
            WHERE user_id = ?
              AND LOWER(origin) = LOWER(?)
              AND LOWER(destination) = LOWER(?)
              AND start_date = ?
              AND end_date = ?
              AND travellers = ?
              AND budget = ?
              AND interests = ?
              AND accommodation = ?
              AND transport = ?
            """,
            (
                user_id,
                origin_val,
                trip_data["destination"],
                trip_data["start_date"],
                trip_data["end_date"],
                int(trip_data["travellers"]),
                float(trip_data["budget"]),
                interests_json,
                trip_data["accommodation"],
                trip_data["transport"],
            ),
        ).fetchone()

        if existing is not None:
            conn.execute(
                """
                UPDATE trips
                SET route_distance_km = ?,
                    route_duration = ?,
                    estimated_travel_cost = ?,
                    vehicle_mileage = ?,
                    fuel_price = ?,
                    route_json = ?,
                    itinerary_json = ?,
                    budget_status = ?,
                    estimated_total = ?,
                    variant = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (
                    eff_dist,
                    route_duration,
                    estimated_travel_cost,
                    mileage_val,
                    fuel_val,
                    route_json,
                    itinerary_json,
                    budget_status,
                    estimated_total,
                    int(variant),
                    existing["id"],
                    user_id,
                ),
            )
            conn.commit()
            return existing["id"], False

        cursor = conn.execute(
            """
            INSERT INTO trips (
                user_id, origin, destination, start_date, end_date, travellers,
                budget, interests, accommodation, transport,
                route_distance_km, route_duration, estimated_travel_cost, vehicle_mileage, fuel_price,
                route_json, itinerary_json, budget_status, estimated_total, variant
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                origin_val,
                trip_data["destination"],
                trip_data["start_date"],
                trip_data["end_date"],
                int(trip_data["travellers"]),
                float(trip_data["budget"]),
                interests_json,
                trip_data["accommodation"],
                trip_data["transport"],
                eff_dist,
                route_duration,
                estimated_travel_cost,
                mileage_val,
                fuel_val,
                route_json,
                itinerary_json,
                budget_status,
                estimated_total,
                int(variant),
            ),
        )
        conn.commit()
        return cursor.lastrowid, True
    finally:
        conn.close()


def get_user_trips(user_id):
    """Return all saved trips belonging strictly to the given user_id."""
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, user_id, origin, destination, start_date, end_date, travellers,
                   budget, interests, accommodation, transport,
                   route_distance_km, route_duration, estimated_travel_cost, vehicle_mileage, fuel_price,
                   route_json, itinerary_json, budget_status, estimated_total, variant,
                   created_at, updated_at
            FROM trips
            WHERE user_id = ?
            ORDER BY updated_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
        return [_row_to_trip_dict(row) for row in rows]
    finally:
        conn.close()


def get_trip_by_id(trip_id, user_id):
    """Return a single saved trip only if it belongs to user_id."""
    conn = get_db_connection()
    try:
        row = conn.execute(
            """
            SELECT id, user_id, origin, destination, start_date, end_date, travellers,
                   budget, interests, accommodation, transport,
                   route_distance_km, route_duration, estimated_travel_cost, vehicle_mileage, fuel_price,
                   route_json, itinerary_json, budget_status, estimated_total, variant,
                   created_at, updated_at
            FROM trips
            WHERE id = ? AND user_id = ?
            """,
            (trip_id, user_id),
        ).fetchone()
        return _row_to_trip_dict(row)
    finally:
        conn.close()


def update_trip(
    trip_id,
    user_id,
    trip_data,
    itinerary_summary=None,
    budget_status=None,
    estimated_total=None,
    variant=0,
    route_summary=None,
    route_distance_km=None,
    route_duration=None,
    estimated_travel_cost=None,
):
    """Update an existing trip owned by user_id. Returns True if updated."""
    origin_val = trip_data.get("origin", "")
    mileage_val = trip_data.get("vehicle_mileage")
    fuel_val = trip_data.get("fuel_price")
    eff_dist = route_distance_km if route_distance_km is not None else trip_data.get("route_distance_km")
    interests_json = _serialize_interests(trip_data.get("interests"))
    route_json = json.dumps(route_summary) if route_summary is not None else None
    itinerary_json = json.dumps(itinerary_summary) if itinerary_summary is not None else None

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE trips
            SET origin = ?,
                destination = ?,
                start_date = ?,
                end_date = ?,
                travellers = ?,
                budget = ?,
                interests = ?,
                accommodation = ?,
                transport = ?,
                route_distance_km = ?,
                route_duration = ?,
                estimated_travel_cost = ?,
                vehicle_mileage = ?,
                fuel_price = ?,
                route_json = ?,
                itinerary_json = ?,
                budget_status = ?,
                estimated_total = ?,
                variant = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (
                origin_val,
                trip_data["destination"],
                trip_data["start_date"],
                trip_data["end_date"],
                int(trip_data["travellers"]),
                float(trip_data["budget"]),
                interests_json,
                trip_data["accommodation"],
                trip_data["transport"],
                eff_dist,
                route_duration,
                estimated_travel_cost,
                mileage_val,
                fuel_val,
                route_json,
                itinerary_json,
                budget_status,
                estimated_total,
                int(variant),
                trip_id,
                user_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def delete_trip(trip_id, user_id):
    """Delete a saved trip only if it belongs to user_id. Returns True if deleted."""
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM trips WHERE id = ? AND user_id = ?",
            (trip_id, user_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def get_user_trip_stats(user_id):
    """Return saved trip count and the most recent saved trip for the dashboard."""
    trips = get_user_trips(user_id)
    return {
        "total_trips": len(trips),
        "recent_trip": trips[0] if trips else None,
    }
