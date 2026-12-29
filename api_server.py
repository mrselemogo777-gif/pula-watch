"""FastAPI server for Pula Watch — serves classifier, forecaster, and latest forecast."""
import json
import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pathlib import Path

app = FastAPI(title="Pula Watch API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Load models
bundle = joblib.load("models/drought_ensemble.pkl")
rf, xgb = bundle["rf"], bundle["xgb"]
features = joblib.load("models/features.pkl")

df = pd.read_csv("utils/bwa-rainfall-engineered.csv", parse_dates=["date"])
df = df[df.r3q.notna()].copy()


class PredictRequest(BaseModel):
    district: str
    year: int
    dekad: str


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "version": "1.0.0",
        "models_loaded": True,
        "latest_forecast_exists": Path("utils/latest_forecast.json").exists(),
    }


@app.get("/forecast/latest")
def forecast_latest():
    """Return the latest auto-generated forecast + live soil moisture."""
    path = Path("utils/latest_forecast.json")
    if not path.exists():
        raise HTTPException(status_code=404, detail="No forecast generated yet")
    with open(path) as f:
        data = json.load(f)
        
    try:
        soil_data = get_all_soil_moisture()["data"]
        soil_map = {item["district"]: item for item in soil_data}
        
        for p in data.get("predictions", []):
            p["ndvi_date"] = data.get("ndvi_date", "Unknown")
            d_name = p["district"]
            if d_name in soil_map:
                p["soil_moisture"] = soil_map[d_name]["soil_moisture"]
                p["soil_moisture_status"] = soil_map[d_name]["status"]
    except Exception as e:
        print(f"Failed to merge soil moisture: {e}")
        
    return data


@app.post("/predict")
def predict(req: PredictRequest):
    target = pd.to_datetime(req.dekad).date()
    matches = df[(df["district"] == req.district) & (df["date"].dt.date == target)]
    if matches.empty:
        raise HTTPException(status_code=404, detail="Dekad not found")

    row = matches.iloc[0]
    X = pd.DataFrame([row[features].fillna(0).to_dict()])[features]

    rf_p = float(rf.predict_proba(X)[0, 1])
    xgb_p = float(xgb.predict_proba(X)[0, 1])
    prob = (rf_p + xgb_p) / 2

    tier = "HIGH" if prob >= 0.80 else "ELEVATED" if prob >= 0.65 else "LOW"

    return {
        "district": req.district,
        "dekad": req.dekad,
        "probability": round(prob, 4),
        "tier": tier,
        "lagged_3mo_ratio": round(float(row["lagged_3mo_ratio"]), 3),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

import requests

@app.get("/soil-moisture")
def get_all_soil_moisture():
    """Fetches live ERA5-Land soil moisture from Open-Meteo for all districts."""
    coords = {
        "CENTRAL": (-22.0, 26.0), "CHOBE": (-18.5, 24.5), "GHANZI": (-22.0, 21.7),
        "KGALAGADI": (-24.5, 21.0), "KGATLENG": (-24.2, 26.4), "KWENENG": (-24.0, 25.0),
        "NORTH EAST": (-20.9, 27.5), "NORTH WEST": (-20.0, 24.0), 
        "SOUTH EAST": (-24.9, 25.7), "SOUTHERN": (-24.8, 24.8)
    }
    
    results = []
    for district, (lat, lon) in coords.items():
        # Open-Meteo API (ERA5-Land)
        url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&hourly=soil_moisture_0_to_7cm&forecast_days=1"
        try:
            response = requests.get(url, timeout=5)
            data = response.json()
            moisture_values = data.get("hourly", {}).get("soil_moisture_0_to_7cm", [])
            
            if moisture_values:
                current_moisture = moisture_values[-1]
                # Status logic
                status = "DRY" if current_moisture < 0.15 else "WET" if current_moisture > 0.35 else "NORMAL"
                results.append({
                    "district": district,
                    "soil_moisture": round(current_moisture, 3),
                    "status": status
                })
        except Exception as e:
            print(f"Error fetching {district}: {e}")
            
    return {"status": "success", "data": results, "source": "Open-Meteo ERA5-Land"}

from pydantic import BaseModel
import json
from datetime import datetime

class FieldReport(BaseModel):
    water: str
    grass: str
    notes: str
    timestamp: str
    zero_tillage: bool = False
    mulching: bool = False
    kraal_manure: bool = False

@app.post("/report")
def submit_field_report(report: FieldReport):
    """Receives offline reports from extension officers and saves them."""
    reports_file = Path("utils/field_reports.json")
    
    # Read existing reports or create new list
    if reports_file.exists():
        with open(reports_file, "r") as f:
            all_reports = json.load(f)
    else:
        all_reports = []
        
    # Append the new report
    new_report = report.dict()
    new_report["received_at"] = datetime.now().isoformat()
    all_reports.append(new_report)
    
    # Save back to disk
    with open(reports_file, "w") as f:
        json.dump(all_reports, f, indent=2)
        
    return {"status": "success", "message": "Report saved to national database"}

# Coordinates for all 10 districts
COORDS = {
    "CENTRAL": (-22.0, 26.0), "CHOBE": (-18.5, 24.5), "GHANZI": (-22.0, 21.7),
    "KGALAGADI": (-24.5, 21.0), "KGATLENG": (-24.2, 26.4), "KWENENG": (-24.0, 25.0),
    "NORTH EAST": (-20.9, 27.5), "NORTH WEST": (-20.0, 24.0), 
    "SOUTH EAST": (-24.9, 25.7), "SOUTHERN": (-24.8, 24.8)
}

@app.get("/forecast/rainfall/merged")
def get_merged_forecast():
    """Fetches live 10-day forecasts for ALL districts, comparing to real quarterly baselines."""
    import datetime
    today = datetime.datetime.now()
    # Determine which dekad-of-month we are in: 1-10 = dekad 1, 11-20 = dekad 2, 21-31 = dekad 3
    day = today.day
    dekad_of_month = 1 if day <= 10 else (2 if day <= 20 else 3)
    current_month = today.month
    
    results = []
    for district, (lat, lon) in COORDS.items():
        # 1. Get REAL same-dekad baseline from CSV (same month, same dekad-of-month)
        historical = df[
            (df['district'] == district) & 
            (df['month'] == current_month) &
            (df['date'].dt.day.apply(lambda d: 1 if d <= 10 else (2 if d <= 20 else 3)) == dekad_of_month)
        ]
        
        if historical.empty:
            real_baseline = None
        else:
            real_baseline = historical['rfh'].mean()
            
        # 2. Get LIVE 10-day forecast
        url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&daily=precipitation_sum&hourly=temperature_2m,relative_humidity_2m&forecast_days=10"
        try:
            response = requests.get(url, timeout=5)
            data = response.json()
            precip_values = data.get("daily", {}).get("precipitation_sum", [])
            hourly_temps = data.get("hourly", {}).get("temperature_2m", [])
            hourly_humidity = data.get("hourly", {}).get("relative_humidity_2m", [])
            
            total_10day = sum(precip_values) if precip_values else 0.0
            max_temp = max(hourly_temps) if hourly_temps else 0.0
            
            # Calculate HOURLY THI and take the true daily maximum
            max_thi = 0.0
            if hourly_temps and hourly_humidity and len(hourly_temps) == len(hourly_humidity):
                for t, rh in zip(hourly_temps, hourly_humidity):
                    # NRC Formula
                    thi = (1.8 * t + 32) - (0.55 - 0.0055 * rh) * (1.8 * t - 26.8)
                    if thi > max_thi:
                        max_thi = thi
            
            # 3. Calculate anomaly
            if real_baseline and real_baseline > 0:
                anomaly_pct = (total_10day / real_baseline) * 100
            else:
                anomaly_pct = 100.0
                
            status = "DRY" if anomaly_pct < 70 else "WET" if anomaly_pct > 130 else "NORMAL"
            
            results.append({
                "district": district,
                "forecast_mm": round(total_10day, 1),
                "max_temp_c": round(max_temp, 1),
                "max_thi": round(max_thi, 1),
                "baseline_mm": round(float(real_baseline), 1) if real_baseline else 0.0,
                "anomaly_pct": round(anomaly_pct, 1),
                "status": status
            })
        except Exception as e:
            print(f"Forecast failed for {district}: {e}")
            results.append({
                "district": district,
                "forecast_mm": None,
                "max_temp_c": None,
                "max_thi": None,
                "baseline_mm": round(float(real_baseline), 1) if real_baseline else None,
                "anomaly_pct": None,
                "status": "ERROR"
            })
            
    return {"status": "success", "data": results}


import geopandas as gpd
from shapely.geometry import Point

BOTSWANA_GDF = None
try:
    BOTSWANA_GDF = gpd.read_file("utils/bwa_admbnda_adm1_2011.shp")
    name_col = None
    for col in ['ADM1_EN', 'admin1Name', 'ADM1_NAME', 'NAME_1']:
        if col in BOTSWANA_GDF.columns:
            name_col = col
            break
    if name_col:
        BOTSWANA_GDF['district_name'] = BOTSWANA_GDF[name_col].str.upper()
    else:
        BOTSWANA_GDF['district_name'] = BOTSWANA_GDF.index.astype(str)
    print(f"✅ Loaded {len(BOTSWANA_GDF)} Botswana district polygons for fire filtering.")
except Exception as e:
    print(f"⚠️ Could not load Botswana shapefile: {e}")

@app.get("/fires")
def get_active_fires():
    """Fetches live 24h thermal anomalies INSIDE Botswana borders from NASA FIRMS (NOAA-20)."""
    import csv
    import io
    import requests

    url = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/noaa-20-viirs-c2/csv/J1_VIIRS_C2_Southern_Africa_24h.csv"

    try:
        response = requests.get(url, timeout=15)
        response.raise_for_status()

        fires = []
        fires_by_district = {}
        reader = csv.DictReader(io.StringIO(response.text))
        for row in reader:
            try:
                lat = float(row["latitude"])
                lon = float(row["longitude"])
                if not (-27.0 <= lat <= -18.0 and 20.0 <= lon <= 29.0):
                    continue
                if BOTSWANA_GDF is not None:
                    point = Point(lon, lat)
                    match = BOTSWANA_GDF[BOTSWANA_GDF.geometry.contains(point)]
                    if match.empty:
                        continue
                    district = match.iloc[0]['district_name']
                else:
                    district = "UNKNOWN"
                fires.append({
                    "lat": lat,
                    "lon": lon,
                    "brightness": float(row.get("bright_ti4", 0)),
                    "confidence": row.get("confidence", "nominal"),
                    "acq_date": row.get("acq_date", ""),
                    "district": district
                })
                fires_by_district[district] = fires_by_district.get(district, 0) + 1
            except (ValueError, KeyError):
                continue

        est_co2_tonnes = round(len(fires) * 18.5, 1)
        return {
            "status": "success",
            "count": len(fires),
            "estimated_co2_tonnes": est_co2_tonnes,
            "fires_by_district": fires_by_district,
            "fires": fires[:20],
            "source": "NASA FIRMS NOAA-20 VIIRS 24h (Polygon-filtered to Botswana)"
        }
    except Exception as e:
        return {"status": "error", "count": 0, "estimated_co2_tonnes": 0.0, "fires_by_district": {}, "message": str(e)}

@app.get("/reports")
def get_all_reports():
    """Returns all offline field reports submitted by extension officers."""
    reports_file = Path("utils/field_reports.json")
    if not reports_file.exists():
        return {"status": "success", "count": 0, "reports": []}
    
    try:
        with open(reports_file, "r") as f:
            all_reports = json.load(f)
        return {"status": "success", "count": len(all_reports), "reports": all_reports}
    except Exception as e:
        return {"status": "error", "message": str(e)}

from services.solar_borehole import BoreholeRequest, calculate_borehole_solar

@app.post("/solar-borehole")
def size_solar_borehole(req: BoreholeRequest):
    """Sizes a solar borehole pumping system using hydraulic physics."""
    return calculate_borehole_solar(req)

@app.get("/solar-coords")
def get_solar_by_coords(lat: float, lon: float):
    """Fetches real NASA POWER solar data for an EXACT GPS coordinate."""
    import requests
    url = f"https://power.larc.nasa.gov/api/temporal/daily/point?parameters=ALLSKY_SFC_SW_DWN&community=RE&longitude={lon}&latitude={lat}&start=20230101&end=20231231&format=JSON"
    
    try:
        response = requests.get(url, timeout=15)
        data = response.json()
        solar_data = data.get("properties", {}).get("parameter", {}).get("ALLSKY_SFC_SW_DWN", {})
        values = [v for k, v in solar_data.items() if v != -999.0]
        
        if not values:
            return {"status": "error", "message": "No solar data returned"}
            
        avg_daily_irradiance = sum(values) / len(values)
        
        return {
            "status": "success",
            "lat": lat,
            "lon": lon,
            "avg_daily_irradiance_kwh_m2": round(avg_daily_irradiance, 2),
            "source": "NASA POWER API (Exact GPS coordinates)"
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
