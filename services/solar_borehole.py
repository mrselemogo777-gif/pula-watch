from pydantic import BaseModel, Field

class BoreholeRequest(BaseModel):
    district: str = Field(..., example="Central")
    daily_water_liters: float = Field(..., gt=0, example=15000)
    borehole_depth_m: float = Field(..., gt=0, example=80)
    peak_sun_hours: float = Field(..., gt=0, example=6.1)
    diesel_price_bwp: float = Field(default=17.20, gt=0)

class BoreholeSizingResponse(BaseModel):
    district: str
    total_dynamic_head_m: float
    recommended_solar_kw: float
    recommended_pump_hp: float
    daily_diesel_saved_liters: float
    annual_savings_bwp: float
    annual_co2_avoided_tonnes_est: float
    methodology_note: str

def calculate_borehole_solar(req: BoreholeRequest) -> BoreholeSizingResponse:
    tdh_m = req.borehole_depth_m * 1.15
    hydraulic_kwh_day = (req.daily_water_liters * tdh_m * 9.81) / 3_600_000
    system_efficiency = 0.55
    required_solar_kw = hydraulic_kwh_day / (system_efficiency * req.peak_sun_hours)
    pump_kw = (hydraulic_kwh_day / req.peak_sun_hours) / 0.65
    pump_hp = pump_kw * 1.341
    daily_diesel_liters = hydraulic_kwh_day * 0.40
    annual_diesel_liters = daily_diesel_liters * 365
    annual_savings_bwp = annual_diesel_liters * req.diesel_price_bwp
    annual_co2_tonnes = (annual_diesel_liters * 2.68) / 1000

    return BoreholeSizingResponse(
        district=req.district,
        total_dynamic_head_m=round(tdh_m, 1),
        recommended_solar_kw=round(required_solar_kw, 2),
        recommended_pump_hp=round(pump_hp, 1),
        daily_diesel_saved_liters=round(daily_diesel_liters, 1),
        annual_savings_bwp=round(annual_savings_bwp, 2),
        annual_co2_avoided_tonnes_est=round(annual_co2_tonnes, 2),
        methodology_note="Est. (IPCC Tier-1 diesel displacement factor; NASA POWER GHI)"
    )
