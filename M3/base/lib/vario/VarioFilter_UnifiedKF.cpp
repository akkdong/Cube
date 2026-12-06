// VarioFilter_UnifiedKF.cpp
//

#include <math.h>
#include "VarioFilter_UnifiedKF.h"

namespace {
constexpr float kMinVariance = 1.0e-9f;
constexpr float kMinInnovSigma = 1.0e-4f;
constexpr float kMaxNormInnovForEma = 3.5f;
constexpr float kInitPosVar = 0.5f;   // m^2
constexpr float kInitVelVar = 0.5f;   // (m/s)^2
constexpr float kInitBiasVar = 0.25f; // (0.5 m/s^2)^2

inline float clampf(float x, float lo, float hi)
{
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}
}


VarioFilter_UnifiedKF::VarioFilter_UnifiedKF()
{
    UnifiedKFConfig defaults;
    begin(defaults, 0.0f);
}

int VarioFilter_UnifiedKF::begin(const UnifiedKFConfig& cfg, float altitude)
{
    rZ_             = cfg.sigmaZ * cfg.sigmaZ;
    qABaroBase_     = cfg.sigmaABaro * cfg.sigmaABaro;
    qABaroMax_      = cfg.sigmaABaroMax * cfg.sigmaABaroMax;
    adaptGain_      = cfg.adaptGain;
    adaptThreshold_ = cfg.adaptThreshold;
    adaptTauSec_    = cfg.adaptTauSec;
    huberSigma_     = cfg.huberSigma;
    qAImu_          = cfg.sigmaAImu * cfg.sigmaAImu;
    qBImu_          = cfg.sigmaBImu * cfg.sigmaBImu;

    if (qABaroMax_ < qABaroBase_)
        qABaroMax_ = qABaroBase_;

    reset(altitude);
    return 0;
}

void VarioFilter_UnifiedKF::end()
{
}

void VarioFilter_UnifiedKF::reset(float altitude)
{
    z_ = altitude;
    v_ = 0.0f;
    b_ = 0.0f;

    Pzz_ = kInitPosVar;
    Pzv_ = 0.0f;
    Pzb_ = 0.0f;
    Pvv_ = kInitVelVar;
    Pvb_ = 0.0f;
    Pbb_ = kInitBiasVar;

    innovEma_ = 0.0f;
    qAEff_ = qABaroBase_;
    wasImuMode_ = false;
}

void VarioFilter_UnifiedKF::update(float altitude, float va, float dt, bool hasAccel,
                                   float* altitudeFiltered, float* vv)
{
    if (dt <= 0.0f || !isfinite(altitude))
    {
        if (altitudeFiltered) *altitudeFiltered = z_;
        if (vv) *vv = v_;
        return;
    }

    const float dt2   = dt * dt;
    const float dt2_2 = 0.5f * dt2;
    const float dt3_2 = dt2_2 * dt;
    const float dt4_4 = dt2_2 * dt2_2;

    if (!hasAccel)
    {
        // -----------------------------------------------------------------
        // Mode 1: Baro-only Adaptive 2-State Constant-Velocity KF [z, v]
        // -----------------------------------------------------------------
        if (wasImuMode_)
        {
            b_ = 0.0f;
            Pzb_ = 0.0f;
            Pvb_ = 0.0f;
            wasImuMode_ = false;
        }

        // 1) Predict state
        z_ += v_ * dt;

        // 2) Signed-innovation EMA adaptive process noise Q
        const float pzzBase = Pzz_ + 2.0f * dt * Pzv_ + dt2 * Pvv_ + dt4_4 * qABaroBase_;
        const float sBase = pzzBase + rZ_;
        const float yPre = altitude - z_;
        const float sigmaPre = sqrtf(sBase > kMinVariance ? sBase : kMinVariance);

        if (adaptGain_ > 0.0f)
        {
            const float tau = adaptTauSec_ > 1.0e-3f ? adaptTauSec_ : 1.0e-3f;
            const float alpha = 1.0f - expf(-dt / tau);
            const float zNorm = clampf(yPre / sigmaPre, -kMaxNormInnovForEma, kMaxNormInnovForEma);
            innovEma_ = (1.0f - alpha) * innovEma_ + alpha * zNorm;

            const float excess = fabsf(innovEma_) - adaptThreshold_;
            if (excess > 0.0f)
            {
                const float scale = 1.0f + adaptGain_ * excess * excess;
                const float candidate = qABaroBase_ * scale;
                qAEff_ = candidate < qABaroMax_ ? candidate : qABaroMax_;
            }
            else
            {
                qAEff_ = qABaroBase_;
            }
        }
        else
        {
            qAEff_ = qABaroBase_;
        }

        // 3) Predict 2x2 symmetric covariance
        const float pzz = Pzz_ + 2.0f * dt * Pzv_ + dt2 * Pvv_ + dt4_4 * qAEff_;
        const float pzv = Pzv_ + dt * Pvv_ + dt3_2 * qAEff_;
        const float pvv = Pvv_ + dt2 * qAEff_;

        // 4) Measurement update with Huber-style outlier protection
        const float y = altitude - z_;
        float rEff = rZ_;
        const float sNom = pzz + rEff;
        const float sigmaNom = sqrtf(sNom > kMinVariance ? sNom : kMinVariance);
        const float absYSigma = fabsf(y) / (sigmaNom > kMinInnovSigma ? sigmaNom : kMinInnovSigma);
        if (huberSigma_ > 0.0f && absYSigma > huberSigma_)
        {
            const float ratio = absYSigma / huberSigma_;
            rEff = rZ_ * ratio * ratio;
        }

        const float S = pzz + rEff;
        const float sInv = 1.0f / (S > kMinVariance ? S : kMinVariance);
        const float kz = pzz * sInv;
        const float kv = pzv * sInv;

        z_ += kz * y;
        v_ += kv * y;

        // 5) Joseph-form 2x2 covariance update (guarantees symmetry & PSD)
        const float omKz = 1.0f - kz;
        const float newPzz = omKz * omKz * pzz + kz * kz * rEff;
        const float newPzv = omKz * (pzv - kv * pzz) + kz * kv * rEff;
        const float newPvv = kv * kv * pzz - 2.0f * kv * pzv + pvv + kv * kv * rEff;

        Pzz_ = newPzz > kMinVariance ? newPzz : kMinVariance;
        Pzv_ = newPzv;
        Pvv_ = newPvv > kMinVariance ? newPvv : kMinVariance;
    }
    else
    {
        // -----------------------------------------------------------------
        // Mode 2: Baro + IMU Bias-Aware 3-State KF [z, v, b_a]
        // -----------------------------------------------------------------
        if (!wasImuMode_)
        {
            b_ = 0.0f;
            Pzb_ = 0.0f;
            Pvb_ = 0.0f;
            Pbb_ = kInitBiasVar;
            wasImuMode_ = true;
        }

        // 1) Exact kinematics prediction (0.5 * a * dt^2)
        const float accel = va - b_;
        z_ += v_ * dt + accel * dt2_2;
        v_ += accel * dt;

        // 2) Predict 3x3 symmetric covariance: P^- = F P F^T + Q
        //    F = [[1, dt, -dt^2/2], [0, 1, -dt], [0, 0, 1]]
        const float t00 = Pzz_ + dt * Pzv_ - dt2_2 * Pzb_;
        const float t01 = Pzv_ + dt * Pvv_ - dt2_2 * Pvb_;
        const float t02 = Pzb_ + dt * Pvb_ - dt2_2 * Pbb_;

        const float t11 = Pvv_ - dt * Pvb_;
        const float t12 = Pvb_ - dt * Pbb_;

        const float pzz = t00 + dt * t01 - dt2_2 * t02 + dt4_4 * qAImu_;
        const float pzv = t01 - dt * t02 + dt3_2 * qAImu_;
        const float pzb = t02;
        const float pvv = t11 - dt * t12 + dt2 * qAImu_;
        const float pvb = t12;
        const float pbb = Pbb_ + qBImu_ * dt;

        qAEff_ = qAImu_;

        // 3) Measurement update with Huber-style outlier protection
        const float y = altitude - z_;
        float rEff = rZ_;
        const float sNom = pzz + rEff;
        const float sigmaNom = sqrtf(sNom > kMinVariance ? sNom : kMinVariance);
        const float absYSigma = fabsf(y) / (sigmaNom > kMinInnovSigma ? sigmaNom : kMinInnovSigma);
        if (huberSigma_ > 0.0f && absYSigma > huberSigma_)
        {
            const float ratio = absYSigma / huberSigma_;
            rEff = rZ_ * ratio * ratio;
        }

        const float S = pzz + rEff;
        const float sInv = 1.0f / (S > kMinVariance ? S : kMinVariance);
        const float kz = pzz * sInv;
        const float kv = pzv * sInv;
        const float kb = pzb * sInv;

        z_ += kz * y;
        v_ += kv * y;
        b_ += kb * y;

        // 4) Joseph-form 3x3 symmetric covariance update:
        //    A = (I - K H) * P^-
        //    P^+ = A * (I - K H)^T + K * rEff * K^T
        const float omKz = 1.0f - kz;
        const float a00 = omKz * pzz;
        const float a01 = omKz * pzv;
        const float a02 = omKz * pzb;
        const float a10 = pzv - kv * pzz;
        const float a11 = pvv - kv * pzv;
        const float a12 = pvb - kv * pzb;
        const float a20 = pzb - kb * pzz;
        const float a22 = pbb - kb * pzb;

        const float newPzz = a00 * omKz + kz * kz * rEff;
        const float newPzv = -a00 * kv + a01 + kz * kv * rEff;
        const float newPzb = -a00 * kb + a02 + kz * kb * rEff;
        const float newPvv = -a10 * kv + a11 + kv * kv * rEff;
        const float newPvb = -a10 * kb + a12 + kv * kb * rEff;
        const float newPbb = -a20 * kb + a22 + kb * kb * rEff;

        Pzz_ = newPzz > kMinVariance ? newPzz : kMinVariance;
        Pzv_ = newPzv;
        Pzb_ = newPzb;
        Pvv_ = newPvv > kMinVariance ? newPvv : kMinVariance;
        Pvb_ = newPvb;
        Pbb_ = newPbb > kMinVariance ? newPbb : kMinVariance;
    }

    if (altitudeFiltered) *altitudeFiltered = z_;
    if (vv) *vv = v_;
}
