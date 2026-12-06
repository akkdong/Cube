// VarioFilter_UnifiedKF.h
//
// IMU-ready unified Kalman filter in SI units (m, m/s, m/s^2, s).
// - Baro-only mode (hasAccel == false): Adaptive 2-state Constant-Velocity KF [z, v]
//   with signed-innovation EMA adaptive Q and Huber-style outlier protection.
// - Baro+IMU mode  (hasAccel == true) : Bias-aware 3-state KF [z, v, b_a]
//   with exact 0.5*a*dt^2 kinematics, dt-scaled bias random walk, Joseph-form
//   covariance update, and Huber-style outlier protection.

#ifndef __VARIO_FILTER_UNIFIED_KF_H__
#define __VARIO_FILTER_UNIFIED_KF_H__

#include "abstract/VarioFilter.h"


struct UnifiedKFConfig
{
    // Barometric altitude measurement noise std [m]
    float sigmaZ            = 0.15f;

    // Baro-only mode: base and ceiling dynamic vertical acceleration std [m/s^2]
    float sigmaABaro        = 0.45f;
    float sigmaABaroMax     = 1.20f;

    // Baro-only adaptive Q parameters (signed normalized innovation EMA)
    float adaptGain         = 15.0f;
    float adaptThreshold    = 1.20f;
    float adaptTauSec       = 0.30f;

    // Huber-style baro outlier gate (in innovation sigmas; <= 0 disables)
    float huberSigma        = 4.0f;

    // IMU fusion mode: vertical accel noise std [m/s^2] and bias RW [m/s^2 / sqrt(s)]
    float sigmaAImu         = 0.12f;
    float sigmaBImu         = 0.03f;
};


class VarioFilter_UnifiedKF : public IVarioFilter
{
public:
    VarioFilter_UnifiedKF();

    int     begin(const UnifiedKFConfig& cfg = UnifiedKFConfig(), float altitude = 0.0f);
    void    end();

    // IVarioFilter
    void    update(float altitude, float va, float dt, bool hasAccel,
                   float* altitudeFiltered, float* vv) override;
    void    reset(float altitude) override;

    // Diagnostics
    float   getAccelBias() const { return b_; }
    float   getEffectiveAccelVariance() const { return qAEff_; }
    bool    isImuMode() const { return wasImuMode_; }

private:
    // Configuration (stored as variances where appropriate)
    float   rZ_;
    float   qABaroBase_;
    float   qABaroMax_;
    float   adaptGain_;
    float   adaptThreshold_;
    float   adaptTauSec_;
    float   huberSigma_;
    float   qAImu_;
    float   qBImu_;

    // State vector [z (m), v (m/s), b_a (m/s^2)]
    float   z_;
    float   v_;
    float   b_;

    // Symmetric 3x3 covariance matrix upper triangle
    float   Pzz_;
    float   Pzv_;
    float   Pzb_;
    float   Pvv_;
    float   Pvb_;
    float   Pbb_;

    // Adaptive state
    float   innovEma_;
    float   qAEff_;
    bool    wasImuMode_;
};


#endif // __VARIO_FILTER_UNIFIED_KF_H__
