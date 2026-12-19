# Fuel Route Optimizer API

A Django REST API that takes a start and a finish location in the USA and returns:

- the driving route, as GeoJSON plus an interactive HTML map;
- the **cheapest fuel stops** along the route, for a vehicle with a **500-mile range**;
- the **total fuel cost** at **10 miles per gallon**, using prices from the provided OPIS CSV.

Each request makes **at most one** call to the routing API ([OpenRouteService](https://openrouteservice.org)), and repeated routes make **zero**. Apart from the network call, planning takes about 100 ms.

Stack: Python 3.12+ (tested on 3.14) · Django 6.1 · Django REST framework 3.18 · numpy · drf-spectacular.

---

## Quick start

```bash
# 1. Create a virtualenv and install
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt

# 2. Configure
cp .env.example .env
#   - set DJANGO_SECRET_KEY to a long random string:
#       python -c "import secrets; print(secrets.token_urlsafe(50))"
#   - set ORS_API_KEY (free: https://openrouteservice.org/dev/#/signup)

# 3. Database + data (runs offline, takes about 3 s)
python manage.py migrate
python manage.py import_fuel_stations

# 4. Run
python manage.py runserver
```

| URL | What |
| --- | --- |
| `GET /api/v1/route-plan/?start=Chicago, IL&finish=Los Angeles, CA` | Route plan (JSON) |
| `GET /api/v1/route-plan/map/?start=Chicago, IL&finish=Los Angeles, CA` | Interactive map (HTML) |
| `GET /api/docs/` | Swagger UI / OpenAPI |
| `GET /healthz/` | Health check |

Postman: import `docs/postman_collection.json`.

### Request parameters

| Param | Required | Example | Notes |
| --- | --- | --- | --- |
| `start` | yes | `Chicago, IL` or `41.8781,-87.6298` | `City, ST` or `lat,lng`, inside the US |
| `finish` | yes | `Los Angeles, CA` | same formats |
| `start_tank` | no | `empty` (default) / `full` | see [Assumptions](#assumptions) |

### Response (abridged)

```json
{
  "start":  {"query": "Chicago, IL", "label": "Chicago, IL", "lat": 41.837, "lng": -87.685},
  "finish": {"query": "Los Angeles, CA", "label": "Los Angeles, CA", "lat": 34.019, "lng": -118.411},
  "distance_miles": 2015.3,
  "duration_hours": 29.4,
  "fuel_stops": [
    {"opis_id": 1234, "name": "QUIKTRIP #7208", "address": "I-294 & ...", "city": "Bellwood", "state": "IL",
     "lat": 41.88, "lng": -87.87, "route_mile": 14.0, "distance_from_route_miles": 1.2,
     "price_per_gallon": "3.079", "gallons": "19.300", "cost": "59.42"}
  ],
  "number_of_stops": 8,
  "total_gallons": "201.530",
  "total_fuel_cost": "618.54",
  "map": {"type": "FeatureCollection", "features": ["route LineString, start/finish and stop Points"]},
  "map_url": "http://127.0.0.1:8000/api/v1/route-plan/map/?start=...",
  "assumptions": {"vehicle_max_range_miles": 500.0, "vehicle_mpg": 10.0, "start_tank": "empty", "...": "..."},
  "meta": {"routing_api_calls": 1, "route_cached": false, "stations_considered": 97, "elapsed_ms": 812}
}
```

Errors always use the same shape: `{"error": {"code": "...", "message": "...", "details": {...}}}`.

| Status | When |
| --- | --- |
| 400 `invalid_request` | missing or invalid parameter, unknown city, location outside the US, start = finish |
| 422 `route_not_found` | the routing engine cannot connect the points |
| 422 `fuel_plan_infeasible` | the route has a gap between stations longer than 500 miles, or no station near an empty-tank start |
| 429 | rate limit exceeded (default 30 requests/min per IP) |
| 502 / 503 | the routing provider failed, is unavailable, or isn't configured |

---

## How it works

```
request ─► validate & resolve locations (offline Census gazetteer, no API call)
        ─► route: cache hit? ─ no ─► 1 × ORS directions call ─► cache 24 h
        ─► resample route every ~1 mile
        ─► in-memory station index: bbox prefilter + vectorised haversine → stations ≤ 5 mi from route
        ─► greedy optimal refuelling ─► Decimal money maths ─► JSON / map
```

### 1. Station coordinates (one-time import)
The CSV has no coordinates. Geocoding about 6,600 stations through an online API on every request would be slow and would blow through rate limits. Instead, `import_fuel_stations` geocodes each station **offline**, by city and state, against the bundled **US Census Bureau Gazetteer** files (public domain, in `data/gazetteer/`). It looks up places first, then county subdivisions as a fallback. City names are normalised, so `St.` matches `Saint`, `Mc Calla` matches `McCalla`, and `Nashville` matches `Nashville-Davidson`.

- **97.4 %** of US stations resolve offline; `--geocode-missing` covers the rest once through ORS and brings coverage to 100 %. Its results are written to `data/station_geocode_overrides.csv` (committed), so later imports run offline again.
- The import is idempotent: it upserts on the OPIS ID and removes stations that are no longer in the file.
- Canadian rows are skipped because the scope is the USA.
- Duplicate OPIS IDs collapse to the **lowest** listed price.

### 2. One routing call
`apps/routing/services/ors_client.py` makes a single `POST /v2/directions/driving-car/geojson` request.
- `City, ST` input is resolved locally, so geocoding the start and finish costs no API call.
- The route is cached by rounded coordinates. Asking again, or opening `map_url`, reuses it.
- The HTTP session keeps connections alive and has timeouts. Only 502/503/504 responses are retried, with backoff.

### 3. Stations along the route
`apps/stations/services/station_index.py` loads every station into numpy arrays once per process. The route is processed in chunks: a bounding-box test discards most stations, and exact haversine distances are computed only for what remains. Each station within `FUEL_CORRIDOR_MILES` (default 5) gets a mile marker along the route.

### 4. Cheapest fuel plan
`apps/routing/services/fuel_optimizer.py` is a pure function with no Django dependency. It applies the classic greedy algorithm for refuelling on a fixed route:

> At each stop, if a cheaper station (or the destination) is reachable, buy only enough fuel to reach the **nearest** cheaper one. Otherwise this is the cheapest fuel within reach, so **fill the tank** and move on to the cheapest station in range.

This gives the minimum cost for per-gallon pricing. The test suite checks it against an exhaustive dynamic-programming solver on 25 random station layouts.

---

## Assumptions

| Topic | Assumption |
| --- | --- |
| Vehicle | 500-mile range, 10 MPG, so a 50-gallon tank. All three values are configurable through env vars. |
| Start tank (default `empty`) | The vehicle starts empty, so the reported total covers **every mile** of the trip (distance ÷ 10 mpg). Fuel burned reaching the first stop is billed at that stop's price. The first stop must be within `FIRST_STOP_MAX_MILES` (50). Every station in that window is tried as the first stop and the cheapest overall plan wins. |
| Start tank `full` | The vehicle leaves with 500 miles of fuel already paid for. Only fuel bought on the way is counted. |
| Destination | The vehicle doesn't need fuel left in the tank on arrival. |
| Station location | City centre from the Census Gazetteer, which is approximate. This is why stations are matched within a 5-mile corridor. |
| Detours | The few miles off the route to reach a station are not added to distance or cost. |
| Prices | The lowest retail price listed for each OPIS ID in the CSV, assumed current and constant. |
| Optimality | The plan is strictly cost-optimal. It doesn't charge for the time a stop takes, so it may include a small top-up when that is marginally cheaper. |
| Geography | Inputs are validated against bounding boxes for the contiguous US, Alaska and Hawaii. |

---

## Project layout

```
config/                     settings split by environment (base / local / production / test), urls
apps/
  common/geo.py             pure numpy geometry: haversine, resampling, simplification, US bounds
  stations/                 FuelStation model, admin, Census gazetteer, CSV importer, in-memory index
    management/commands/import_fuel_stations.py
  routing/
    api/                    DRF serializers, views, urls, error envelope
    services/               ors_client, location_resolver, fuel_optimizer, route_planner
    templates/routing/      Leaflet map page (CSP nonce, SRI-pinned CDN assets)
data/                       fuel price CSV, Census gazetteer zips, geocode overrides
docs/postman_collection.json
```

## Security and production readiness

- **Secrets:** all secrets come from the environment (`django-environ`). `.env` is gitignored. The ORS key is sent only in a request header and is never logged or returned.
- **Safe defaults:** `DEBUG=False` by default. `production.py` turns on HSTS, SSL redirect, secure cookies and proxy SSL headers, and `manage.py check --deploy` passes.
- **Content-Security-Policy:** applied site-wide through Django 6's built-in CSP middleware. The map page uses nonces (no `unsafe-inline`) and loads Leaflet with Subresource Integrity hashes. Popup text is inserted with `textContent` to prevent XSS.
- **Rate limiting:** DRF anonymous throttling protects the free routing quota.
- **Input validation:** a serializer validates everything (length limits, coordinate ranges, US bounds).
- **Error handling:** upstream failures map to clean 4xx/5xx responses with no stack traces or provider payloads.
- **Money maths:** uses `Decimal` with `ROUND_HALF_UP`, so the line items always add up to the total.
- **Container:** the Docker image runs as a non-root user and serves static files with WhiteNoise.

## Development

```bash
pytest                         # 95 tests, ORS mocked with `responses`, no network
ruff check . && ruff format --check .
python manage.py check --deploy --settings=config.settings.production
```

CI (`.github/workflows/ci.yml`) runs lint, deploy checks, a migration drift check and the tests.

### Docker

```bash
docker build -t fuel-route-optimizer .
docker run --rm -p 8000:8000 --env-file .env \
  -e DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1 -e DJANGO_SECURE_SSL_REDIRECT=False \
  fuel-route-optimizer
```

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | (required) | Django secret key |
| `DJANGO_DEBUG` | `False` (`True` in local settings) | Debug mode |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Allowed hosts |
| `DATABASE_URL` | SQLite | e.g. `postgres://user:pass@host:5432/db` |
| `CACHE_URL` | local memory | e.g. `redis://localhost:6379/0` (needs `pip install redis`), to share the route cache across workers |
| `ORS_API_KEY` | (required) | OpenRouteService key |
| `ORS_BASE_URL` | `https://api.heigit.org/openrouteservice` | Directions API base (post-2026 HeiGIT URL) |
| `ORS_GEOCODE_BASE_URL` | `https://api.heigit.org/pelias/v1` | Geocoding base, used only by `--geocode-missing` |
| `VEHICLE_MAX_RANGE_MILES` / `VEHICLE_MPG` | `500` / `10` | Vehicle model |
| `FUEL_CORRIDOR_MILES` | `5` | Maximum distance from the route for a station to count |
| `FIRST_STOP_MAX_MILES` | `50` | Window for the first stop when starting empty |
| `ROUTE_CACHE_TTL_SECONDS` | `86400` | Route cache lifetime |
| `API_THROTTLE_ANON` | `30/min` | Per-IP rate limit |

## Data attribution
- Fuel prices: provided assessment CSV (OPIS).
- Place coordinates: U.S. Census Bureau, 2026 Gazetteer Files (public domain).
- Routing: © openrouteservice.org by HeiGIT | Map data © OpenStreetMap contributors.
