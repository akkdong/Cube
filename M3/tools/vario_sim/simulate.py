#!/usr/bin/env python3
"""
M3 Variometer Kalman Filter Simulator & Parameter Tuner
=======================================================
Pure Python 3 (stdlib only) simulator matching the C++ M3/base firmware math.
Evaluates:
  1. Sensor config (BMP280 IIR/OSRS/ODR mismatch vs optimized X8@33Hz & X16@20Hz)
  2. Altitude formula (chip temperature drift vs ISA standard atmosphere)
  3. Filter models:
     - Baseline (current firmware: BMP280 IIR X16 + 43.7ms/40ms stale reads + buggy KF3)
     - Fixed-KF3 (Baro-only, corrected 0.5*a*dt^2, SI units)
     - 2-State Fixed-Q KF (Baro-only)
     - 2-State Adaptive-Q KF (Baro-only, NIS-based)
     - 3-State Singer KF (Baro-only, decaying acceleration)
     - UnifiedKF in Baro+IMU fusion mode (future IMU validation)
  4. Parameter grid-search tuner + SVG comparison plots.
"""

import math
import os
import random
import statistics
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Physical Constants & Atmosphere
# ---------------------------------------------------------------------------
ISA_P0 = 101325.0
ISA_SCALE = 44330.77
ISA_EXP = 0.1902632  # R*L / (g*M) = 1 / 5.25588
ISA_INV_EXP = 5.25588


def alt_to_pressure_isa(alt_m: float, p0: float = ISA_P0) -> float:
    return p0 * ((1.0 - alt_m / ISA_SCALE) ** ISA_INV_EXP)


def pressure_to_alt_isa(p_pa: float, p0: float = ISA_P0) -> float:
    return ISA_SCALE * (1.0 - ((p_pa / p0) ** ISA_EXP))


def pressure_to_alt_legacy_temp(p_pa: float, temp_c: float, p0: float = ISA_P0) -> float:
    # Exact formula from M3/base/lib/vario/Variometer.cpp:128
    return (1.0 - ((p_pa / p0) ** (1.0 / 5.25579))) * ((temp_c + 273.15) / 0.0065)


# ---------------------------------------------------------------------------
# BMP280 Sensor Simulator (including ODR, IIR, noise, and stale reads)
# ---------------------------------------------------------------------------
@dataclass
class Bmp280Config:
    name: str
    meas_period_s: float   # Sensor internal update period (e.g. 0.0437s for X16+T2, 0.0225s for X8+T1)
    poll_period_s: float   # MCU polling period (e.g. 0.040s for 25Hz, 0.030s for 33.3Hz, 0.050s for 20Hz)
    iir_coeff: int         # 1 (Off), 2, 4, 8, 16
    sigma_p_pa: float      # Raw pressure RMS noise [Pa] before IIR (BMP280 datasheet: X16~1.3Pa, X8~2.1Pa)
    use_legacy_temp: bool = False
    poll_jitter_s: float = 0.002  # Loop jitter in seconds (e.g. +0..4ms)
    fixed_dt_assumed: Optional[float] = None  # If set, filter assumes fixed dt instead of true dt


@dataclass
class ImuConfig:
    sigma_a_mps2: float = 0.08     # White noise std on vertical linear accel [m/s^2]
    bias_init_mps2: float = 0.30   # Initial residual bias [m/s^2]
    bias_drift_mps2_per_s: float = 0.002  # Slow thermal drift [m/s^2 per s]


# ---------------------------------------------------------------------------
# Filter Implementations (matching C++ firmware equations)
# ---------------------------------------------------------------------------
class BaseFilter:
    def reset(self, altitude: float) -> None:
        raise NotImplementedError

    def update(self, altitude: float, va: float, dt: float, has_accel: bool) -> Tuple[float, float]:
        raise NotImplementedError


class LegacyBuggyKF3(BaseFilter):
    """Exact replica of current M3/base/lib/vario/VarioFilter_HarInAirKF3.cpp."""
    def __init__(self, z_var: float = 500.0, a_var: float = 6000.0, ab_var: float = 1.0):
        self.z_var = z_var
        self.a_var = a_var
        self.ab_var = ab_var
        self.reset(0.0)

    def reset(self, altitude: float) -> None:
        self.z = altitude
        self.v = 0.0
        self.a_bias = 0.0
        self.Pzz = 1.0
        self.Pzv = 0.0
        self.Pza = 0.0
        self.Pvz = 0.0
        self.Pvv = 1.0
        self.Pva = 0.0
        self.Paz = 0.0
        self.Pav = 0.0
        self.Paa = 100000.0

    def update(self, altitude: float, va: float, dt: float, has_accel: bool) -> Tuple[float, float]:
        # Replicate hardcoded dt = 1/25 if caller passes it
        accel = va - self.a_bias
        self.v += accel * dt
        self.z += self.v * dt  # BUG in legacy code: effectively z += v*dt + a*dt^2

        dt2div2 = dt * dt / 2.0
        dt3div2 = dt2div2 * dt
        dt4div4 = dt2div2 * dt2div2

        t00 = self.Pzz + dt * self.Pvz - dt2div2 * self.Paz
        t01 = self.Pzv + dt * self.Pvv - dt2div2 * self.Pav
        t02 = self.Pza + dt * self.Pva - dt2div2 * self.Paa

        t10 = self.Pvz - dt * self.Paz
        t11 = self.Pvv - dt * self.Pav
        t12 = self.Pva - dt * self.Paa

        t20 = self.Paz
        t21 = self.Pav
        t22 = self.Paa

        self.Pzz = t00 + dt * t01 - dt2div2 * t02
        self.Pzv = t01 - dt * t02
        self.Pza = t02

        self.Pvz = t10 + dt * t11 - dt2div2 * t12
        self.Pvv = t11 - dt * t12
        self.Pva = t12

        self.Paz = t20 + dt * t21 - dt2div2 * t22
        self.Pav = t21 - dt * t22
        self.Paa = t22

        self.Pzz += dt4div4 * self.a_var
        self.Pzv += dt3div2 * self.a_var
        self.Pvz += dt3div2 * self.a_var
        self.Pvv += dt * dt * self.a_var
        self.Paa += self.ab_var

        innov = altitude - self.z
        s_inv = 1.0 / (self.Pzz + self.z_var)

        kz = self.Pzz * s_inv
        kv = self.Pvz * s_inv
        ka = self.Paz * s_inv

        self.z += kz * innov
        self.v += kv * innov
        self.a_bias += ka * innov

        self.Paz -= ka * self.Pzz
        self.Pav -= ka * self.Pzv
        self.Paa -= ka * self.Pza

        self.Pvz -= kv * self.Pzz
        self.Pvv -= kv * self.Pzv
        self.Pva -= kv * self.Pza

        self.Pzz -= kz * self.Pzz
        self.Pzv -= kz * self.Pzv
        self.Pza -= kz * self.Pza

        return self.z, self.v


class FixedKF3(BaseFilter):
    """Corrected 3-state KF [z, v, aBias] in SI units with Joseph form & dt-scaled bias RW."""
    def __init__(self, sigma_z: float = 0.22, sigma_a: float = 0.80, sigma_b: float = 0.05):
        self.r_z = sigma_z * sigma_z
        self.q_a = sigma_a * sigma_a
        self.q_b = sigma_b * sigma_b  # [m^2/s^5] continuous random walk PSD
        self.reset(0.0)

    def reset(self, altitude: float) -> None:
        self.z = altitude
        self.v = 0.0
        self.b = 0.0
        self.P = [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ]

    def update(self, altitude: float, va: float, dt: float, has_accel: bool) -> Tuple[float, float]:
        dt2 = dt * dt
        dt2_2 = 0.5 * dt2
        a = va - self.b
        self.z += self.v * dt + a * dt2_2
        self.v += a * dt

        # F = [[1, dt, -dt^2/2], [0, 1, -dt], [0, 0, 1]]
        F = [
            [1.0, dt, -dt2_2],
            [0.0, 1.0, -dt],
            [0.0, 0.0, 1.0],
        ]
        # FP = F * P
        FP = [[sum(F[i][k] * self.P[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        # Pn = FP * F^T
        Pn = [[sum(FP[i][k] * F[j][k] for k in range(3)) for j in range(3)] for i in range(3)]

        # Process noise Q
        Pn[0][0] += (0.25 * dt2 * dt2) * self.q_a
        Pn[0][1] += (0.5 * dt2 * dt) * self.q_a
        Pn[1][0] += (0.5 * dt2 * dt) * self.q_a
        Pn[1][1] += dt2 * self.q_a
        Pn[2][2] += self.q_b * dt

        y = altitude - self.z
        S = Pn[0][0] + self.r_z
        s_inv = 1.0 / S
        K = [Pn[0][0] * s_inv, Pn[1][0] * s_inv, Pn[2][0] * s_inv]

        self.z += K[0] * y
        self.v += K[1] * y
        self.b += K[2] * y

        # Joseph form: P = (I - KH) Pn (I - KH)^T + K R K^T
        I_KH = [
            [1.0 - K[0], 0.0, 0.0],
            [-K[1], 1.0, 0.0],
            [-K[2], 0.0, 1.0],
        ]
        tmp = [[sum(I_KH[i][k] * Pn[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        Pnew = [
            [sum(tmp[i][k] * I_KH[j][k] for k in range(3)) + K[i] * K[j] * self.r_z for j in range(3)]
            for i in range(3)
        ]
        # Enforce symmetry
        for i in range(3):
            for j in range(i + 1, 3):
                avg = 0.5 * (Pnew[i][j] + Pnew[j][i])
                Pnew[i][j] = Pnew[j][i] = avg
            Pnew[i][i] = max(Pnew[i][i], 1e-9)
        self.P = Pnew
        return self.z, self.v


class SingerKF3(BaseFilter):
    """Baro-only 3-state Singer model [z, v, a] with exponentially decaying acceleration."""
    def __init__(self, sigma_z: float = 0.18, sigma_a: float = 0.75, tau_a: float = 2.0):
        self.r_z = sigma_z * sigma_z
        self.sigma_a2 = sigma_a * sigma_a
        self.tau_a = tau_a
        self.reset(0.0)

    def reset(self, altitude: float) -> None:
        self.z = altitude
        self.v = 0.0
        self.a = 0.0
        self.P = [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ]

    def update(self, altitude: float, va: float, dt: float, has_accel: bool) -> Tuple[float, float]:
        alpha = 1.0 / self.tau_a
        e = math.exp(-alpha * dt)
        # Exact Singer discretization
        f02 = (alpha * dt - 1.0 + e) / (alpha * alpha)
        f12 = (1.0 - e) / alpha
        f22 = e

        self.z += self.v * dt + self.a * f02
        self.v += self.a * f12
        self.a *= f22

        F = [
            [1.0, dt, f02],
            [0.0, 1.0, f12],
            [0.0, 0.0, f22],
        ]
        FP = [[sum(F[i][k] * self.P[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        Pn = [[sum(FP[i][k] * F[j][k] for k in range(3)) for j in range(3)] for i in range(3)]

        # Discrete Singer Q approximation (accurate for alpha*dt << 1)
        q_a_disc = self.sigma_a2 * (1.0 - e * e)
        Pn[0][0] += q_a_disc * f02 * f02
        Pn[0][1] += q_a_disc * f02 * f12
        Pn[1][0] += q_a_disc * f02 * f12
        Pn[0][2] += q_a_disc * f02
        Pn[2][0] += q_a_disc * f02
        Pn[1][1] += q_a_disc * f12 * f12
        Pn[1][2] += q_a_disc * f12
        Pn[2][1] += q_a_disc * f12
        Pn[2][2] += q_a_disc

        y = altitude - self.z
        S = Pn[0][0] + self.r_z
        s_inv = 1.0 / S
        K = [Pn[0][0] * s_inv, Pn[1][0] * s_inv, Pn[2][0] * s_inv]

        self.z += K[0] * y
        self.v += K[1] * y
        self.a += K[2] * y

        I_KH = [
            [1.0 - K[0], 0.0, 0.0],
            [-K[1], 1.0, 0.0],
            [-K[2], 0.0, 1.0],
        ]
        tmp = [[sum(I_KH[i][k] * Pn[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        Pnew = [
            [sum(tmp[i][k] * I_KH[j][k] for k in range(3)) + K[i] * K[j] * self.r_z for j in range(3)]
            for i in range(3)
        ]
        for i in range(3):
            for j in range(i + 1, 3):
                avg = 0.5 * (Pnew[i][j] + Pnew[j][i])
                Pnew[i][j] = Pnew[j][i] = avg
            Pnew[i][i] = max(Pnew[i][i], 1e-9)
        self.P = Pnew
        return self.z, self.v


class UnifiedKF(BaseFilter):
    """
    Proposed IMU-Ready Unified Kalman Filter (SI units: m, m/s, m/s^2, s).
    - Baro-only (has_accel=False): Adaptive 2-State Constant-Velocity KF [z, v]
      with smoothed-innovation adaptive process noise Q and Huber outlier protection.
    - Baro+IMU (has_accel=True): Bias-Aware 3-State KF [z, v, b_a]
      with exact 0.5*a*dt^2 kinematics, dt-scaled bias RW, Joseph form, and Huber outlier gate.
    """
    def __init__(
        self,
        sigma_z: float = 0.18,
        sigma_a_baro: float = 0.35,
        sigma_a_baro_max: float = 3.0,
        adapt_gain: float = 2.0,
        adapt_threshold: float = 1.5,
        adapt_tau_s: float = 0.25,
        huber_sigma: float = 4.0,
        sigma_a_imu: float = 0.15,
        sigma_b_imu: float = 0.03,
    ):
        self.r_z = sigma_z * sigma_z
        self.q_a_baro_base = sigma_a_baro * sigma_a_baro
        self.q_a_baro_max = sigma_a_baro_max * sigma_a_baro_max
        self.adapt_gain = adapt_gain
        self.adapt_threshold = adapt_threshold
        self.adapt_tau_s = adapt_tau_s
        self.huber_sigma = huber_sigma
        self.q_a_imu = sigma_a_imu * sigma_a_imu
        self.q_b_imu = sigma_b_imu * sigma_b_imu
        self.reset(0.0)

    def reset(self, altitude: float) -> None:
        self.z = altitude
        self.v = 0.0
        self.b = 0.0
        self.Pzz = 0.5
        self.Pzv = 0.0
        self.Pzb = 0.0
        self.Pvv = 0.5
        self.Pvb = 0.0
        self.Pbb = 0.25  # (0.5 m/s^2)^2 initial accel bias uncertainty
        self.innov_ema = 0.0
        self.q_a_eff = self.q_a_baro_base
        self.was_imu_mode = False

    def update(self, altitude: float, va: float, dt: float, has_accel: bool) -> Tuple[float, float]:
        if dt <= 0.0:
            return self.z, self.v

        dt2 = dt * dt
        dt2_2 = 0.5 * dt2
        dt3_2 = dt2_2 * dt
        dt4_4 = dt2_2 * dt2_2

        if not has_accel:
            # --- Mode 1: Baro-only Adaptive 2-State CV KF ---
            if self.was_imu_mode:
                self.b = 0.0
                self.Pzb = 0.0
                self.Pvb = 0.0
                self.was_imu_mode = False

            # 1) Predict state
            self.z += self.v * dt

            # 2) Compute base-predicted innovation first to adapt Q cleanly
            pzz_base = self.Pzz + 2.0 * dt * self.Pzv + dt2 * self.Pvv + dt4_4 * self.q_a_baro_base
            s_base = pzz_base + self.r_z
            y_pre = altitude - self.z
            sigma_pre = math.sqrt(max(s_base, 1e-9))

            # Signed innovation EMA (cancels zero-mean white noise & single spikes,
            # builds quickly on real sustained thermal entry/exit!)
            if self.adapt_gain > 0.0:
                alpha_ema = 1.0 - math.exp(-dt / max(self.adapt_tau_s, 1e-3))
                # Clamp single-sample normalized innovation for EMA so outliers don't inflate Q
                z_norm = max(-3.5, min(3.5, y_pre / sigma_pre))
                self.innov_ema = (1.0 - alpha_ema) * self.innov_ema + alpha_ema * z_norm
                excess = max(0.0, abs(self.innov_ema) - self.adapt_threshold)
                scale = 1.0 + self.adapt_gain * excess * excess
                self.q_a_eff = min(self.q_a_baro_max, self.q_a_baro_base * scale)
            else:
                self.q_a_eff = self.q_a_baro_base

            # 3) Predict covariance with effective Q
            pzz = self.Pzz + 2.0 * dt * self.Pzv + dt2 * self.Pvv + dt4_4 * self.q_a_eff
            pzv = self.Pzv + dt * self.Pvv + dt3_2 * self.q_a_eff
            pvv = self.Pvv + dt2 * self.q_a_eff

            # 4) Measurement update with Huber-style outlier protection
            y = altitude - self.z
            r_eff = self.r_z
            s_nom = pzz + r_eff
            abs_y_sigma = abs(y) / math.sqrt(max(s_nom, 1e-9))
            if self.huber_sigma > 0.0 and abs_y_sigma > self.huber_sigma:
                ratio = abs_y_sigma / self.huber_sigma
                r_eff = self.r_z * (ratio * ratio)

            S = pzz + r_eff
            s_inv = 1.0 / S
            kz = pzz * s_inv
            kv = pzv * s_inv

            self.z += kz * y
            self.v += kv * y

            # 5) Joseph form 2x2 covariance update
            om_kz = 1.0 - kz
            new_pzz = om_kz * om_kz * pzz + kz * kz * r_eff
            new_pzv = om_kz * (pzv - kv * pzz) + kz * kv * r_eff
            new_pvv = (
                kv * kv * pzz
                - 2.0 * kv * pzv
                + pvv
                + kv * kv * r_eff
            )

            self.Pzz = max(new_pzz, 1e-9)
            self.Pzv = new_pzv
            self.Pvv = max(new_pvv, 1e-9)
            return self.z, self.v

        else:
            # --- Mode 2: Baro + IMU 3-State Bias-Aware KF ---
            if not self.was_imu_mode:
                self.b = 0.0
                self.Pzb = 0.0
                self.Pvb = 0.0
                self.Pbb = 0.25
                self.was_imu_mode = True

            # 1) Predict state (exact 0.5*a*dt^2 kinematics)
            accel = va - self.b
            self.z += self.v * dt + accel * dt2_2
            self.v += accel * dt

            # 2) Predict 3x3 symmetric covariance: P^- = F P F^T + Q
            # F = [[1, dt, -dt^2/2], [0, 1, -dt], [0, 0, 1]]
            Pzz, Pzv, Pzb = self.Pzz, self.Pzv, self.Pzb
            Pvv, Pvb, Pbb = self.Pvv, self.Pvb, self.Pbb

            t00 = Pzz + dt * Pzv - dt2_2 * Pzb
            t01 = Pzv + dt * Pvv - dt2_2 * Pvb
            t02 = Pzb + dt * Pvb - dt2_2 * Pbb

            t11 = Pvv - dt * Pvb
            t12 = Pvb - dt * Pbb

            pzz = t00 + dt * t01 - dt2_2 * t02 + dt4_4 * self.q_a_imu
            pzv = t01 - dt * t02 + dt3_2 * self.q_a_imu
            pzb = t02
            pvv = t11 - dt * t12 + dt2 * self.q_a_imu
            pvb = t12
            pbb = Pbb + self.q_b_imu * dt

            # 3) Measurement update with Huber outlier protection
            y = altitude - self.z
            r_eff = self.r_z
            s_nom = pzz + r_eff
            abs_y_sigma = abs(y) / math.sqrt(max(s_nom, 1e-9))
            if self.huber_sigma > 0.0 and abs_y_sigma > self.huber_sigma:
                ratio = abs_y_sigma / self.huber_sigma
                r_eff = self.r_z * (ratio * ratio)

            S = pzz + r_eff
            s_inv = 1.0 / S
            kz = pzz * s_inv
            kv = pzv * s_inv
            kb = pzb * s_inv

            self.z += kz * y
            self.v += kv * y
            self.b += kb * y

            # 4) Joseph form 3x3 symmetric covariance update:
            # (I - K H) has row 0 = [1-kz, 0, 0], row 1 = [-kv, 1, 0], row 2 = [-kb, 0, 1]
            # Let A = (I - K H) * Pn
            om_kz = 1.0 - kz
            a00, a01, a02 = om_kz * pzz, om_kz * pzv, om_kz * pzb
            a10, a11, a12 = pzv - kv * pzz, pvv - kv * pzv, pvb - kv * pzb
            a20, a21, a22 = pzb - kb * pzz, pvb - kb * pzv, pbb - kb * pzb

            # P^+ = A * (I - K H)^T + K * r_eff * K^T
            new_pzz = a00 * om_kz + kz * kz * r_eff
            new_pzv = -a00 * kv + a01 + kz * kv * r_eff
            new_pzb = -a00 * kb + a02 + kz * kb * r_eff
            new_pvv = -a10 * kv + a11 + kv * kv * r_eff
            new_pvb = -a10 * kb + a12 + kv * kb * r_eff
            new_pbb = -a20 * kb + a22 + kb * kb * r_eff

            self.Pzz = max(new_pzz, 1e-9)
            self.Pzv = new_pzv
            self.Pzb = new_pzb
            self.Pvv = max(new_pvv, 1e-9)
            self.Pvb = new_pvb
            self.Pbb = max(new_pbb, 1e-9)
            return self.z, self.v


# ---------------------------------------------------------------------------
# Flight Scenarios (Paragliding)
# ---------------------------------------------------------------------------
def scenario_static(t: float) -> Tuple[float, float, float]:
    """Static ground test: alt=1000m, v=0, a=0."""
    return 1000.0, 0.0, 0.0


def scenario_thermal_step_ramp(t: float) -> Tuple[float, float, float]:
    """
    Paragliding thermal entry & exit:
      0..10s: steady sink -1.2 m/s
     10..11s: smooth ramp from -1.2 to +2.5 m/s (a = +3.7 m/s^2)
     11..25s: steady climb +2.5 m/s
     25..26s: smooth ramp from +2.5 to -1.5 m/s (a = -4.0 m/s^2)
     26..40s: steady sink -1.5 m/s
    """
    z0 = 1000.0
    if t < 10.0:
        v = -1.2
        a = 0.0
        z = z0 + v * t
    elif t < 11.0:
        dt = t - 10.0
        a = 3.7
        v = -1.2 + a * dt
        z = z0 - 12.0 + (-1.2 * dt + 0.5 * a * dt * dt)
    elif t < 25.0:
        dt = t - 11.0
        z11 = z0 - 12.0 + (-1.2 + 0.5 * 3.7)
        v = 2.5
        a = 0.0
        z = z11 + v * dt
    elif t < 26.0:
        dt = t - 25.0
        z25 = z0 - 12.0 + (-1.2 + 0.5 * 3.7) + 2.5 * 14.0
        a = -4.0
        v = 2.5 + a * dt
        z = z25 + (2.5 * dt + 0.5 * a * dt * dt)
    else:
        dt = t - 26.0
        z26 = z0 - 12.0 + (-1.2 + 0.5 * 3.7) + 2.5 * 14.0 + (2.5 - 2.0)
        v = -1.5
        a = 0.0
        z = z26 + v * dt
    return z, v, a


def scenario_weak_thermal_and_turbulence(t: float) -> Tuple[float, float, float]:
    """
      0..10s: zero sink (0 m/s)
     10..11s: gentle entry to +0.5 m/s weak thermal
     11..25s: +0.5 m/s weak climb
     25..45s: sinusoidal turbulence 0.5 + 1.5 * sin(2*pi*(t-25)/8)
    """
    z0 = 1000.0
    if t < 10.0:
        return z0, 0.0, 0.0
    elif t < 11.0:
        dt = t - 10.0
        a = 0.5
        return z0 + 0.5 * a * dt * dt, a * dt, a
    elif t < 25.0:
        dt = t - 11.0
        return z0 + 0.25 + 0.5 * dt, 0.5, 0.0
    else:
        dt = t - 25.0
        w = 2.0 * math.pi / 8.0
        z25 = z0 + 0.25 + 0.5 * 14.0
        z = z25 + 0.5 * dt + (1.5 / w) * (1.0 - math.cos(w * dt))
        v = 0.5 + 1.5 * math.sin(w * dt)
        a = 1.5 * w * math.cos(w * dt)
        return z, v, a


def scenario_temp_drift_and_spike(t: float) -> Tuple[float, float, float]:
    """Static altitude 1000m; sensor layer injects chip heating +2C/20s and a +1.5m gust spike at t=15s."""
    return 1000.0, 0.0, 0.0


# ---------------------------------------------------------------------------
# Simulation Engine
# ---------------------------------------------------------------------------
@dataclass
class SimResult:
    times: List[float]
    true_z: List[float]
    true_v: List[float]
    meas_z: List[float]
    est_z: List[float]
    est_v: List[float]
    est_b: List[float] = field(default_factory=list)


def run_simulation(
    scenario_fn: Callable[[float], Tuple[float, float, float]],
    duration_s: float,
    bmp_cfg: Bmp280Config,
    flt: BaseFilter,
    imu_cfg: Optional[ImuConfig] = None,
    inject_temp_drift: bool = False,
    inject_spike_at_s: Optional[float] = None,
    seed: int = 42,
    warmup_samples: int = 5,
) -> SimResult:
    rng = random.Random(seed)

    # Simulate BMP280 internal sampling timeline at exact sensor meas_period_s
    # and MCU polling timeline at poll_period_s (+ optional jitter).
    t_sensor = 0.0
    t_poll = 0.0
    z_init, _, _ = scenario_fn(0.0)
    p_filtered = alt_to_pressure_isa(z_init)
    temp_c = 25.0

    # Pre-run sensor ticks up to current poll time
    def advance_sensor_to(target_t: float) -> Tuple[float, float]:
        nonlocal t_sensor, p_filtered, temp_c
        while t_sensor <= target_t + 1e-9:
            tz, _, _ = scenario_fn(t_sensor)
            p_true = alt_to_pressure_isa(tz)
            # Add gust spike in pressure (~18 Pa = -1.5m altitude jump)
            if inject_spike_at_s is not None and abs(t_sensor - inject_spike_at_s) < bmp_cfg.meas_period_s * 1.2:
                p_true -= 18.0  # +1.5m sudden altitude spike
            p_raw = p_true + rng.gauss(0.0, bmp_cfg.sigma_p_pa)
            # BMP280 internal IIR filter: y_n = ((N-1)*y_{n-1} + x_n) / N
            n = bmp_cfg.iir_coeff
            if n <= 1:
                p_filtered = p_raw
            else:
                p_filtered = ((n - 1.0) * p_filtered + p_raw) / n
            if inject_temp_drift:
                temp_c = 25.0 + 2.0 * min(1.0, t_sensor / 20.0) + rng.gauss(0.0, 0.02)
            else:
                temp_c = 25.0 + rng.gauss(0.0, 0.01)
            t_sensor += bmp_cfg.meas_period_s
        return p_filtered, temp_c

    times, true_z, true_v, meas_z, est_z, est_v, est_b = [], [], [], [], [], [], []
    last_t = None
    warm_buf: List[float] = []
    initialized = False

    while t_poll <= duration_s:
        p_read, t_read = advance_sensor_to(t_poll)
        if bmp_cfg.use_legacy_temp:
            alt_meas = pressure_to_alt_legacy_temp(p_read, t_read)
        else:
            alt_meas = pressure_to_alt_isa(p_read)

        tz, tv, ta = scenario_fn(t_poll)

        # Warmup averaging (skip for legacy baseline to faithfully model its 1-sample reset)
        if not initialized:
            if warmup_samples <= 1:
                flt.reset(alt_meas)
                initialized = True
            else:
                warm_buf.append(alt_meas)
                if len(warm_buf) >= warmup_samples:
                    flt.reset(sum(warm_buf) / len(warm_buf))
                    initialized = True
                    last_t = t_poll
                    jitter = rng.uniform(0.0, bmp_cfg.poll_jitter_s) if bmp_cfg.poll_jitter_s > 0 else 0.0
                    t_poll += bmp_cfg.poll_period_s + jitter
                    continue
                else:
                    jitter = rng.uniform(0.0, bmp_cfg.poll_jitter_s) if bmp_cfg.poll_jitter_s > 0 else 0.0
                    t_poll += bmp_cfg.poll_period_s + jitter
                    continue

        dt_real = bmp_cfg.poll_period_s if last_t is None else (t_poll - last_t)
        dt_used = bmp_cfg.fixed_dt_assumed if bmp_cfg.fixed_dt_assumed is not None else dt_real
        last_t = t_poll

        if imu_cfg is not None:
            bias_true = imu_cfg.bias_init_mps2 + imu_cfg.bias_drift_mps2_per_s * t_poll
            va_meas = ta + bias_true + rng.gauss(0.0, imu_cfg.sigma_a_mps2)
            has_accel = True
        else:
            va_meas = 0.0
            has_accel = False

        ez, ev = flt.update(alt_meas, va_meas, dt_used, has_accel)

        times.append(t_poll)
        true_z.append(tz)
        true_v.append(tv)
        meas_z.append(alt_meas)
        est_z.append(ez)
        est_v.append(ev)
        est_b.append(getattr(flt, "b", getattr(flt, "a_bias", 0.0)))

        # Next poll time
        jitter = rng.uniform(0.0, bmp_cfg.poll_jitter_s) if bmp_cfg.poll_jitter_s > 0 else 0.0
        if bmp_cfg.fixed_dt_assumed is not None:
            # Legacy loop: lastUpdateTick = tick (accumulates jitter drift!)
            t_poll += bmp_cfg.poll_period_s + jitter
        else:
            # Corrected loop: periodic anchor with small observation jitter
            t_poll += bmp_cfg.poll_period_s

    return SimResult(times, true_z, true_v, meas_z, est_z, est_v, est_b)


# ---------------------------------------------------------------------------
# Metrics Computation
# ---------------------------------------------------------------------------
def compute_static_metrics(res: SimResult, skip_s: float = 3.0) -> Dict[str, float]:
    vals = [v for t, v in zip(res.times, res.est_v) if t >= skip_s]
    abs_vals = sorted(abs(v) for v in vals)
    rms = math.sqrt(sum(v * v for v in vals) / len(vals))
    p99 = abs_vals[int(0.99 * (len(abs_vals) - 1))]
    peak = max(abs_vals)
    false_beeps = sum(1 for v in vals if v > 0.2)
    return {"rms": rms, "p99": p99, "peak": peak, "false_beeps": false_beeps}


def compute_thermal_metrics(res: SimResult) -> Dict[str, float]:
    # Thermal ramp starts at t=10.0s (-1.2 -> +2.5 m/s, delta = +3.7 m/s)
    # Midpoint (50% of step) = -1.2 + 0.5*3.7 = +0.65 m/s (true reaches at t=10.5s)
    # 90% of step = -1.2 + 0.9*3.7 = +2.13 m/s (true reaches at t=10.9s)
    # Beep threshold (+0.2 m/s): true reaches at t = 10 + 1.4/3.7 = 10.378s
    t_50 = None
    t_90 = None
    t_beep = None
    max_v_climb = -999.0
    for t, v in zip(res.times, res.est_v):
        if 10.0 <= t <= 20.0:
            if t_beep is None and v >= 0.2:
                t_beep = t
            if t_50 is None and v >= 0.65:
                t_50 = t
            if t_90 is None and v >= 2.13:
                t_90 = t
            if v > max_v_climb:
                max_v_climb = v

    lag_beep = (t_beep - 10.378) if t_beep is not None else 99.0
    lag_50 = (t_50 - 10.50) if t_50 is not None else 99.0
    lag_90 = (t_90 - 10.90) if t_90 is not None else 99.0
    overshoot_pct = max(0.0, (max_v_climb - 2.5) / 3.7 * 100.0)

    errs = [ev - tv for t, ev, tv in zip(res.times, res.est_v, res.true_v) if t >= 3.0]
    rmse = math.sqrt(sum(e * e for e in errs) / len(errs))
    return {
        "lag_beep": lag_beep,
        "lag_50": lag_50,
        "lag_90": lag_90,
        "overshoot_pct": overshoot_pct,
        "rmse": rmse,
    }


def compute_drift_spike_metrics(res: SimResult) -> Dict[str, float]:
    # Temp drift: check max velocity during t=3..14s (before spike at 15s)
    drift_vals = [abs(v) for t, v in zip(res.times, res.est_v) if 3.0 <= t <= 14.0]
    # Spike at t=15s: check peak velocity during t=14.8..19.0s
    spike_vals = [abs(v) for t, v in zip(res.times, res.est_v) if 14.8 <= t <= 19.0]
    return {
        "max_drift_v": max(drift_vals) if drift_vals else 0.0,
        "max_spike_v": max(spike_vals) if spike_vals else 0.0,
    }


# ---------------------------------------------------------------------------
# SVG Plot Generator (Pure Python, no matplotlib required)
# ---------------------------------------------------------------------------
def write_svg_plot(
    filepath: str,
    title: str,
    series: List[Tuple[str, str, List[float], List[float], str]],
    x_range: Tuple[float, float],
    y_range: Tuple[float, float],
    x_label: str = "Time (s)",
    y_label: str = "Vertical Speed (m/s)",
) -> None:
    """series: list of (label, color, xs, ys, dasharray)"""
    W, H = 960, 420
    ml, mr, mt, mb = 70, 220, 45, 50
    pw, ph = W - ml - mr, H - mt - mb

    xmin, xmax = x_range
    ymin, ymax = y_range

    def sx(x: float) -> float:
        return ml + (x - xmin) / (xmax - xmin) * pw

    def sy(y: float) -> float:
        yc = max(ymin, min(ymax, y))
        return mt + (1.0 - (yc - ymin) / (ymax - ymin)) * ph

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
        '<rect width="100%" height="100%" fill="#0f172a"/>',
        f'<text x="{ml + pw/2:.1f}" y="26" fill="#f8fafc" font-family="Segoe UI, sans-serif" font-size="16" font-weight="bold" text-anchor="middle">{title}</text>',
    ]

    # Grid
    nx_ticks = 8
    for i in range(nx_ticks + 1):
        xv = xmin + (xmax - xmin) * i / nx_ticks
        px = sx(xv)
        lines.append(f'<line x1="{px:.1f}" y1="{mt}" x2="{px:.1f}" y2="{mt+ph}" stroke="#1e293b" stroke-width="1"/>')
        lines.append(f'<text x="{px:.1f}" y="{mt+ph+18}" fill="#94a3b8" font-family="Segoe UI, sans-serif" font-size="11" text-anchor="middle">{xv:.0f}</text>')

    ny_ticks = 8
    for i in range(ny_ticks + 1):
        yv = ymin + (ymax - ymin) * i / ny_ticks
        py = sy(yv)
        stroke = "#334155" if abs(yv) < 1e-6 else "#1e293b"
        lines.append(f'<line x1="{ml}" y1="{py:.1f}" x2="{ml+pw}" y2="{py:.1f}" stroke="{stroke}" stroke-width="1"/>')
        lines.append(f'<text x="{ml-8}" y="{py+4:.1f}" fill="#94a3b8" font-family="Segoe UI, sans-serif" font-size="11" text-anchor="end">{yv:.1f}</text>')

    # Plot frame
    lines.append(f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="none" stroke="#475569" stroke-width="1"/>')
    lines.append(f'<text x="{ml + pw/2:.1f}" y="{H-10}" fill="#cbd5e1" font-family="Segoe UI, sans-serif" font-size="12" text-anchor="middle">{x_label}</text>')
    lines.append(f'<text x="18" y="{mt + ph/2:.1f}" fill="#cbd5e1" font-family="Segoe UI, sans-serif" font-size="12" text-anchor="middle" transform="rotate(-90 18 {mt + ph/2:.1f})">{y_label}</text>')

    # Data series
    for idx, (label, color, xs, ys, dash) in enumerate(series):
        pts = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in zip(xs, ys) if xmin <= x <= xmax)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        width = "2.2" if idx == 0 else "1.8"
        lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="{width}"{dash_attr} points="{pts}"/>')

        # Legend
        ly = mt + 18 + idx * 24
        lx = ml + pw + 14
        lines.append(f'<line x1="{lx}" y1="{ly-4}" x2="{lx+22}" y2="{ly-4}" stroke="{color}" stroke-width="2.2"{dash_attr}/>')
        lines.append(f'<text x="{lx+28}" y="{ly}" fill="#e2e8f0" font-family="Segoe UI, sans-serif" font-size="11">{label}</text>')

    lines.append("</svg>")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# Main Benchmark & Grid-Search Tuner
# ---------------------------------------------------------------------------
def main() -> None:
    out_dir = os.path.dirname(os.path.abspath(__file__))

    # Sensor configurations
    bmp_legacy = Bmp280Config(
        name="Legacy (X16, IIR X16, 25Hz stale)",
        meas_period_s=0.0437,
        poll_period_s=0.040,
        iir_coeff=16,
        sigma_p_pa=1.3,
        use_legacy_temp=True,
        poll_jitter_s=0.003,
        fixed_dt_assumed=0.040,
    )
    bmp_x8_33hz = Bmp280Config(
        name="BMP280 X8, IIR Off, 33Hz (30ms)",
        meas_period_s=0.0225,
        poll_period_s=0.030,
        iir_coeff=1,
        sigma_p_pa=2.1,
        use_legacy_temp=False,
        poll_jitter_s=0.0,
    )
    bmp_x8_iir2_33hz = Bmp280Config(
        name="BMP280 X8, IIR X2, 33Hz (30ms)",
        meas_period_s=0.0225,
        poll_period_s=0.030,
        iir_coeff=2,
        sigma_p_pa=2.1,
        use_legacy_temp=False,
        poll_jitter_s=0.0,
    )
    bmp_x16_20hz = Bmp280Config(
        name="BMP280 X16, IIR Off, 20Hz (50ms)",
        meas_period_s=0.0409,
        poll_period_s=0.050,
        iir_coeff=1,
        sigma_p_pa=1.3,
        use_legacy_temp=False,
        poll_jitter_s=0.0,
    )

    print("=" * 100)
    print("PART 1: BMP280 Sensor Configuration Comparison (Matched 2-State KF, Stat Peak ~0.12-0.14 m/s)")
    print("=" * 100)
    print(f"{'Sensor Config':36s} | {'Stat RMS':>8s} | {'Stat Peak':>9s} | {'BeepLag':>7s} | {'Lag50':>6s} | {'Lag90':>6s} | {'OS%':>5s} | {'RMSE':>6s}")
    print("-" * 100)
    sensor_tests = [
        (bmp_x8_33hz, 0.18, 0.65),
        (bmp_x8_iir2_33hz, 0.15, 0.65),
        (bmp_x16_20hz, 0.12, 0.65),
    ]
    for cfg, sz, sa in sensor_tests:
        s_rms, s_peak, t_beep, t_50, t_90, t_os, t_rmse = [], [], [], [], [], [], []
        for seed in range(10, 20):
            r_s = run_simulation(scenario_static, 60.0, cfg, UnifiedKF(sz, sa, sa, adapt_gain=0.0), seed=seed)
            ms = compute_static_metrics(r_s)
            r_t = run_simulation(scenario_thermal_step_ramp, 40.0, cfg, UnifiedKF(sz, sa, sa, adapt_gain=0.0), seed=seed)
            mt = compute_thermal_metrics(r_t)
            s_rms.append(ms["rms"])
            s_peak.append(ms["peak"])
            t_beep.append(mt["lag_beep"])
            t_50.append(mt["lag_50"])
            t_90.append(mt["lag_90"])
            t_os.append(mt["overshoot_pct"])
            t_rmse.append(mt["rmse"])
        print(
            f"{cfg.name:36s} | {statistics.mean(s_rms):8.3f} | {max(s_peak):9.3f} | "
            f"{statistics.mean(t_beep):7.3f} | {statistics.mean(t_50):6.3f} | {statistics.mean(t_90):6.3f} | "
            f"{statistics.mean(t_os):5.1f} | {statistics.mean(t_rmse):6.3f}"
        )

    # Select BMP280 X16, IIR Off, 20Hz (50ms) — lower noise & zero stale reads!
    best_bmp = bmp_x16_20hz
    best_sz = 0.15  # BMP280 X16 ~0.11m nominal + real-world wind/EMI margin

    print("\n" + "=" * 100)
    print("PART 2: Grid Search Tuning for Baro-only UnifiedKF on X16@20Hz (Constraint: 0 False Beeps, Peak < 0.14, OS < 12%)")
    print("=" * 100)
    best_score = 999.0
    best_params = None
    candidates = []
    for sigma_a_base in [0.30, 0.35, 0.40, 0.45]:
        for adapt_gain in [0.0, 5.0, 10.0, 15.0]:
            for adapt_thresh in [1.2, 1.4, 1.6]:
                for sa_max in [1.0, 1.2, 1.5]:
                    if adapt_gain == 0.0 and (adapt_thresh != 1.4 or sa_max != 1.0):
                        continue
                    max_peak = 0.0
                    total_fb = 0
                    rms_list, bp_list, lag50_list, lag90_list, os_list, rmse_list = [], [], [], [], [], []
                    for seed in range(100, 106):
                        flt_s = UnifiedKF(
                            sigma_z=best_sz,
                            sigma_a_baro=sigma_a_base,
                            sigma_a_baro_max=sa_max,
                            adapt_gain=adapt_gain,
                            adapt_threshold=adapt_thresh,
                            adapt_tau_s=0.30,
                        )
                        ms = compute_static_metrics(run_simulation(scenario_static, 60.0, best_bmp, flt_s, seed=seed))
                        max_peak = max(max_peak, ms["peak"])
                        total_fb += ms["false_beeps"]
                        rms_list.append(ms["rms"])

                        flt_t = UnifiedKF(
                            sigma_z=best_sz,
                            sigma_a_baro=sigma_a_base,
                            sigma_a_baro_max=sa_max,
                            adapt_gain=adapt_gain,
                            adapt_threshold=adapt_thresh,
                            adapt_tau_s=0.30,
                        )
                        mt = compute_thermal_metrics(run_simulation(scenario_thermal_step_ramp, 40.0, best_bmp, flt_t, seed=seed))
                        bp_list.append(mt["lag_beep"])
                        lag50_list.append(mt["lag_50"])
                        lag90_list.append(mt["lag_90"])
                        os_list.append(mt["overshoot_pct"])
                        rmse_list.append(mt["rmse"])

                    avg_bp = statistics.mean(bp_list)
                    avg_lag50 = statistics.mean(lag50_list)
                    avg_lag90 = statistics.mean(lag90_list)
                    avg_os = statistics.mean(os_list)
                    avg_rmse = statistics.mean(rmse_list)
                    avg_rms = statistics.mean(rms_list)

                    if total_fb == 0 and max_peak < 0.140 and avg_os < 10.5:
                        score = avg_bp + avg_lag50 + 0.5 * avg_lag90 + 0.4 * avg_rmse + 0.02 * avg_os
                        candidates.append((score, sigma_a_base, sa_max, adapt_gain, adapt_thresh, avg_rms, max_peak, avg_bp, avg_lag50, avg_lag90, avg_os, avg_rmse))
                        if score < best_score:
                            best_score = score
                            best_params = (sigma_a_base, sa_max, adapt_gain, adapt_thresh)

    candidates.sort(key=lambda x: x[0])
    print(f"{'sa_base':>7s} {'sa_max':>6s} {'a_gain':>6s} {'thresh':>6s} | {'StRMS':>6s} {'StPeak':>6s} | {'BeepL':>6s} {'Lag50':>6s} {'Lag90':>6s} {'OS%':>5s} {'RMSE':>6s}")
    print("-" * 92)
    for row in candidates[:10]:
        _, sa, sam, ag, th, srms, spk, bp, l50, l90, os_p, rmse = row
        print(f"{sa:7.2f} {sam:6.1f} {ag:6.1f} {th:6.2f} | {srms:6.3f} {spk:6.3f} | {bp:6.3f} {l50:6.3f} {l90:6.3f} {os_p:5.1f} {rmse:6.3f}")

    if best_params is None:
        best_params = (0.38, 1.2, 5.0, 1.6)
    opt_sa, opt_samax, opt_ag, opt_th = best_params
    opt_tau = 0.30
    print(f"\n>> Selected Optimal Baro-only Params: sigma_z={best_sz}, sigma_a_base={opt_sa}, sigma_a_max={opt_samax}, adapt_gain={opt_ag}, adapt_thresh={opt_th}, adapt_tau={opt_tau}")

    # -----------------------------------------------------------------------
    # PART 3: Full Head-to-Head Model Comparison across all 5 Scenarios
    # -----------------------------------------------------------------------
    print("\n" + "=" * 115)
    print("PART 3: Head-to-Head Model Comparison (Averaged over 10 Monte-Carlo Seeds)")
    print("=" * 115)

    imu_cfg = ImuConfig(sigma_a_mps2=0.08, bias_init_mps2=0.30, bias_drift_mps2_per_s=0.002)

    def make_models():
        return [
            ("1. Baseline (Legacy KF3+IIR16)", bmp_legacy, None, lambda: LegacyBuggyKF3(500.0, 6000.0, 1.0), 1),
            ("2. Fixed KF3 (Baro-only, SI)", best_bmp, None, lambda: FixedKF3(best_sz, 0.35, 0.05), 5),
            ("3. 2-State Fixed-Q (Baro-only)", best_bmp, None, lambda: UnifiedKF(best_sz, 0.55, 0.55, adapt_gain=0.0), 5),
            ("4. 3-State Singer (Baro-only)", best_bmp, None, lambda: SingerKF3(best_sz, 0.45, 1.5), 5),
            ("5. UnifiedKF Adaptive (Baro)", best_bmp, None, lambda: UnifiedKF(best_sz, opt_sa, opt_samax, opt_ag, opt_th, opt_tau), 5),
            ("6. UnifiedKF (Baro + IMU)", best_bmp, imu_cfg, lambda: UnifiedKF(best_sz, opt_sa, opt_samax, opt_ag, opt_th, opt_tau, 4.0, 0.12, 0.03), 5),
        ]

    header = (
        f"{'Model':31s} | {'StRMS':>5s} {'StPk':>5s} {'FB':>3s} | "
        f"{'BeepL':>5s} {'Lag50':>5s} {'Lag90':>5s} {'OS%':>5s} {'ThRMS':>5s} | "
        f"{'WkRMS':>5s} | {'Drift':>5s} {'Spike':>5s}"
    )
    print(header)
    print("-" * 115)

    plot_thermal_series = []
    plot_static_series = []
    plot_spike_series = []
    colors = ["#ef4444", "#f59e0b", "#38bdf8", "#a855f7", "#22c55e", "#f472b6"]

    for idx, (name, bcfg, icfg, factory, warm) in enumerate(make_models()):
        st_rms, st_pk, st_fb = [], [], []
        th_bp, th_50, th_90, th_os, th_rm = [], [], [], [], []
        wk_rm = []
        dr_v, sp_v = [], []

        for seed in range(200, 210):
            rs = run_simulation(scenario_static, 60.0, bcfg, factory(), icfg, seed=seed, warmup_samples=warm)
            ms = compute_static_metrics(rs)
            st_rms.append(ms["rms"])
            st_pk.append(ms["peak"])
            st_fb.append(ms["false_beeps"])

            rt = run_simulation(scenario_thermal_step_ramp, 40.0, bcfg, factory(), icfg, seed=seed, warmup_samples=warm)
            mt = compute_thermal_metrics(rt)
            th_bp.append(mt["lag_beep"])
            th_50.append(mt["lag_50"])
            th_90.append(mt["lag_90"])
            th_os.append(mt["overshoot_pct"])
            th_rm.append(mt["rmse"])

            rw = run_simulation(scenario_weak_thermal_and_turbulence, 45.0, bcfg, factory(), icfg, seed=seed, warmup_samples=warm)
            w_errs = [ev - tv for t, ev, tv in zip(rw.times, rw.est_v, rw.true_v) if t >= 3.0]
            wk_rm.append(math.sqrt(sum(e * e for e in w_errs) / len(w_errs)))

            rd = run_simulation(
                scenario_temp_drift_and_spike, 25.0, bcfg, factory(), icfg,
                inject_temp_drift=True, inject_spike_at_s=15.0, seed=seed, warmup_samples=warm
            )
            md = compute_drift_spike_metrics(rd)
            dr_v.append(md["max_drift_v"])
            sp_v.append(md["max_spike_v"])

            if seed == 200:
                if idx == 0:
                    plot_thermal_series.append(("True VSpeed", "#ffffff", rt.times, rt.true_v, "6,4"))
                    plot_static_series.append(("Beep Thresh (+0.2)", "#94a3b8", [0.0, 60.0], [0.2, 0.2], "4,4"))
                    plot_spike_series.append(("True VSpeed (0)", "#ffffff", [0.0, 25.0], [0.0, 0.0], "6,4"))
                if idx in (0, 2, 4, 5):
                    short_name = name.split(" ", 1)[1]
                    plot_thermal_series.append((short_name, colors[idx], rt.times, rt.est_v, ""))
                    plot_static_series.append((short_name, colors[idx], rs.times, rs.est_v, ""))
                    plot_spike_series.append((short_name, colors[idx], rd.times, rd.est_v, ""))

        print(
            f"{name:31s} | {statistics.mean(st_rms):5.3f} {max(st_pk):5.3f} {sum(st_fb):3d} | "
            f"{statistics.mean(th_bp):5.2f} {statistics.mean(th_50):5.2f} {statistics.mean(th_90):5.2f} "
            f"{statistics.mean(th_os):5.1f} {statistics.mean(th_rm):5.3f} | "
            f"{statistics.mean(wk_rm):5.3f} | {statistics.mean(dr_v):5.3f} {statistics.mean(sp_v):5.3f}"
        )

    # Check IMU bias convergence
    r_imu = run_simulation(
        scenario_thermal_step_ramp, 40.0, best_bmp,
        UnifiedKF(best_sz, opt_sa, opt_samax, opt_ag, opt_th, opt_tau, 4.0, 0.12, 0.03),
        imu_cfg, seed=200, warmup_samples=5
    )
    bias_true_end = imu_cfg.bias_init_mps2 + imu_cfg.bias_drift_mps2_per_s * 40.0
    print(f"\n[IMU Mode Bias Check @ t=40s] True bias = {bias_true_end:.3f} m/s^2, Estimated bias = {r_imu.est_b[-1]:.3f} m/s^2")

    # Robustness check under 1.8x harsher pressure noise (e.g., wind turbulence on harness: 2.3 Pa)
    bmp_harsh = Bmp280Config(
        name="BMP280 X16, Harsh Noise (2.3Pa), 20Hz",
        meas_period_s=0.0409,
        poll_period_s=0.050,
        iir_coeff=1,
        sigma_p_pa=2.3,
        use_legacy_temp=False,
        poll_jitter_s=0.0,
    )
    harsh_peaks, harsh_fbs = [], []
    for seed in range(300, 310):
        rh = run_simulation(
            scenario_static, 60.0, bmp_harsh,
            UnifiedKF(best_sz, opt_sa, opt_samax, opt_ag, opt_th, opt_tau),
            seed=seed, warmup_samples=5
        )
        mh = compute_static_metrics(rh)
        harsh_peaks.append(mh["peak"])
        harsh_fbs.append(mh["false_beeps"])
    print(f"[Harsh Noise 2.3Pa Robustness @ 10 seeds] Max Static Peak = {max(harsh_peaks):.3f} m/s, Total False Beeps = {sum(harsh_fbs)}")

    # Write SVG plots
    write_svg_plot(
        os.path.join(out_dir, "plot_thermal.svg"),
        "Thermal Entry & Exit (-1.2 -> +2.5 -> -1.5 m/s)",
        plot_thermal_series,
        x_range=(8.0, 32.0),
        y_range=(-2.5, 3.5),
    )
    write_svg_plot(
        os.path.join(out_dir, "plot_static.svg"),
        "Static Ground Noise (True = 0 m/s, Beep Threshold = +0.2 m/s)",
        plot_static_series,
        x_range=(3.0, 60.0),
        y_range=(-0.4, 0.4),
    )
    write_svg_plot(
        os.path.join(out_dir, "plot_drift_spike.svg"),
        "Chip Heating (+2C/20s) + Sudden +1.5m Gust Spike @ t=15s",
        plot_spike_series,
        x_range=(3.0, 24.0),
        y_range=(-0.6, 1.2),
    )
    print(f"\nSaved SVG plots to: {out_dir}")


if __name__ == "__main__":
    main()
