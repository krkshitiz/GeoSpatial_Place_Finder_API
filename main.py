import requests
import time

from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import text

from database import SessionLocal, engine
from models import Base, Location

from geoalchemy2.shape import from_shape
from shapely.geometry import Point

# Create tables
Base.metadata.create_all(bind=engine)

app = FastAPI()

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Cache
CACHE = {}
CACHE_TTL = 300


# DB Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# 🔥 Fetch + Store Data
@app.get("/fetch-places")
def fetch_places(lat: float, lon: float, place_type: str, db: Session = Depends(get_db)):

    cache_key = f"{lat}_{lon}_{place_type}"

    if cache_key in CACHE:
        data, ts = CACHE[cache_key]
        if time.time() - ts < CACHE_TTL:
            return data

    # Overpass API mapping
    if place_type == "hospital":
        tag = '"amenity"="hospital"'
    elif place_type == "police":
        tag = '"amenity"="police"'
    elif place_type in ["metro", "railway"]:
        tag = '"railway"="station"'
    else:
        raise HTTPException(status_code=400, detail="Invalid type")

    url = "https://overpass-api.de/api/interpreter"

    query = f"""
    [out:json];
    node[{tag}](around:5000,{lat},{lon});
    out;
    """

    response = requests.get(url, params={"data": query}, timeout=10)

    if response.status_code != 200:
        return {"features": []}

    data = response.json()

    for el in data.get("elements", []):
        if "lat" not in el or "lon" not in el:
            continue

        name = el.get("tags", {}).get("name", "Unknown")

        exists = db.query(Location).filter(
            Location.name == name,
            Location.place_type == place_type
        ).first()

        if not exists:
            db.add(Location(
                name=name,
                place_type=place_type,
                geometry=from_shape(Point(el["lon"], el["lat"]), srid=4326)
            ))

    db.commit()

    CACHE[cache_key] = (data, time.time())

    return {"message": "Data fetched and stored"}


# 🔥 NEAREST API (IMPORTANT)
@app.get("/nearest")
def get_nearest(lat: float, lon: float, place_type: str, db: Session = Depends(get_db)):

    query = text("""
    SELECT name,
           ST_X(geometry) AS lon,
           ST_Y(geometry) AS lat,
           ST_Distance(
               geometry::geography,
               ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
           ) / 1000 AS distance
    FROM locations
    WHERE place_type = :type
    ORDER BY distance
    LIMIT 5;
    """)

    result = db.execute(query, {"lat": lat, "lon": lon, "type": place_type})

    features = []

    for row in result:
        features.append({
            "type": "Feature",
            "properties": {
                "name": row[0],
                "distance": round(row[3], 2)
            },
            "geometry": {
                "type": "Point",
                "coordinates": [row[1], row[2]]
            }
        })

    return {
        "type": "FeatureCollection",
        "features": features
    }