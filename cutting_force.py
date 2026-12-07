"""Milling cutting-force estimation (Kienzle specific-force model).

Pure Python, NO Fusion dependencies -> unit-testable standalone.
Metric units throughout.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

REFERENCE_RAKE_DEG = 6.0
RAKE_FORCE_SLOPE = 0.01
EFFECTIVE_DIA_FACTOR = 0.8


@dataclass
class CutInputs:
    diameter_mm: float          # D  tool diameter
    flutes: int                 # z  number of teeth
    feed_per_tooth_mm: float    # fz
    radial_depth_mm: float      # ae radial engagement (stepover)
    axial_depth_mm: float       # ap axial engagement (stepdown)
    kc11: float                 # kc1.1 material specific cutting force [N/mm^2]
    mc: float                   # Kienzle exponent
    spindle_rpm: float | None = None          # n   (optional)
    cutting_speed_m_min: float | None = None  # vc  (optional; derived from n,D)
    feed_mm_min: float | None = None          # vf  (optional; derived from fz,z,n)
    lead_angle_deg: float = 90.0              # kr  (90 = square end mill)
    radial_ratio: float = 0.4
    axial_ratio: float = 0.3
    rake_min_deg: float | None = None
    rake_max_deg: float | None = None
    stickout_mm: float | None = None
    tool_modulus_gpa: float = 600.0


@dataclass
class CutResult:
    mean_chip_mm: float
    engagement_deg: float
    teeth_in_cut: float
    specific_force: float
    tangential_N: float
    radial_N: float
    axial_N: float
    resultant_N: float
    peak_tooth_N: float
    cutting_power_W: float
    torque_Nm: float
    mrr_cm3_min: float
    band_lo: float = 1.0
    band_hi: float = 1.0
    bending_N: float = 0.0
    deflection_um: float = 0.0
    warnings: list[str] = field(default_factory=list)


def _rake_factor(rake_deg: float) -> float:
    return max(0.05, 1.0 - (rake_deg - REFERENCE_RAKE_DEG) * RAKE_FORCE_SLOPE)


def _zero_result(warnings: list[str]) -> CutResult:
    return CutResult(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, warnings=warnings)


def estimate(i: CutInputs) -> CutResult:
    warnings: list[str] = []
    D, z, fz = i.diameter_mm, i.flutes, i.feed_per_tooth_mm
    ae, ap = i.radial_depth_mm, i.axial_depth_mm

    if D <= 0 or z <= 0 or fz <= 0 or ap <= 0 or ae <= 0:
        warnings.append("Missing/zero geometry; result is zero. Check operation parameters.")
        return _zero_result(warnings)

    if not (0.0 < i.lead_angle_deg < 180.0):
        warnings.append(f"Invalid lead angle ({i.lead_angle_deg:.3g} deg); must be in (0, 180).")
        return _zero_result(warnings)

    if i.kc11 <= 0 or not (0.0 <= i.mc < 1.0):
        warnings.append(f"Invalid Kienzle parameters (kc11={i.kc11}, mc={i.mc}).")
        return _zero_result(warnings)

    kr = math.radians(i.lead_angle_deg)
    sin_kr = math.sin(kr)

    if ae > D:
        warnings.append(f"ae ({ae:.3g}) > D ({D:.3g}); clamped to D (slot).")
        ae = D
    immersion = ae / D

    phi = math.acos(max(-1.0, min(1.0, 1.0 - 2.0 * immersion)))
    teeth_in_cut = z * phi / (2.0 * math.pi)
    hm = (2.0 * immersion * fz / phi) * sin_kr
    kc = i.kc11 * hm ** (-i.mc)

    ft = kc * ae * ap * fz * z / (math.pi * D)
    fr = i.radial_ratio * ft
    fa = i.axial_ratio * ft
    resultant = math.sqrt(ft * ft + fr * fr + fa * fa)

    h_max = fz * math.sin(min(phi, math.pi / 2.0)) * sin_kr
    chip_width = ap / sin_kr
    peak_tooth = i.kc11 * h_max ** (-i.mc) * h_max * chip_width

    bending = math.sqrt(ft * ft + fr * fr)
    deflection_um = 0.0
    if i.stickout_mm and i.stickout_mm > 0:
        if i.tool_modulus_gpa <= 0:
            warnings.append(f"Invalid tool modulus ({i.tool_modulus_gpa} GPa); deflection skipped.")
        else:
            d_eff = EFFECTIVE_DIA_FACTOR * D
            second_moment = math.pi * d_eff ** 4 / 64.0
            e_mod = i.tool_modulus_gpa * 1000.0
            deflection_um = (bending * i.stickout_mm ** 3
                             / (3.0 * e_mod * second_moment)) * 1000.0

    def _pos_kin(val: float | None, label: str) -> float | None:
        if val is None:
            return None
        if val < 0:
            warnings.append(f"Negative {label} ({val}) ignored.")
            return None
        return val if val > 0 else None

    n = _pos_kin(i.spindle_rpm, "spindle_rpm")
    vc = _pos_kin(i.cutting_speed_m_min, "cutting_speed_m_min")
    vf = _pos_kin(i.feed_mm_min, "feed_mm_min")

    if vc is None and n is not None:
        vc = math.pi * D * n / 1000.0
    if n is None and vc is not None:
        n = vc * 1000.0 / (math.pi * D)
    if vf is None and n is not None:
        vf = fz * z * n

    pc_W = ft * vc / 60.0 if vc else 0.0
    torque = ft * (D / 2.0) / 1000.0
    mrr = (ae * ap * vf / 1000.0) if vf else 0.0

    band_lo = band_hi = 1.0
    if i.rake_min_deg is not None and i.rake_max_deg is not None:
        lo_rake, hi_rake = sorted((i.rake_min_deg, i.rake_max_deg))
        band_hi = _rake_factor(lo_rake)
        band_lo = _rake_factor(hi_rake)

    return CutResult(
        mean_chip_mm=hm,
        engagement_deg=math.degrees(phi),
        teeth_in_cut=teeth_in_cut,
        specific_force=kc,
        tangential_N=ft,
        radial_N=fr,
        axial_N=fa,
        resultant_N=resultant,
        peak_tooth_N=peak_tooth,
        cutting_power_W=pc_W,
        torque_Nm=torque,
        mrr_cm3_min=mrr,
        band_lo=band_lo,
        band_hi=band_hi,
        bending_N=bending,
        deflection_um=deflection_um,
        warnings=warnings,
    )
