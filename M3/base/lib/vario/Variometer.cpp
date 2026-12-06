// Variometer.cpp
//

#include <math.h>

#include "config.h"
#include "Variometer.h"
#include "logger.h"
#include "utils.h"

namespace {
constexpr double kIsaScaleMeters = 44330.77;          // T0 / L = 288.15 / 0.0065 [m]
constexpr double kIsaExponent = 0.1902632;            // R*L / (g*M) = 1 / 5.25588
constexpr double kIsaInvExponent = 5.25588;           // g*M / (R*L)
constexpr uint32_t kUpdatePeriodUs = 1000000UL / SENSOR_UPDATE_FREQUENCY;
constexpr float kMinFilterDtSec = 0.005f;
constexpr float kMaxFilterDtSec = 0.250f;
constexpr int kWarmupDiscardCount = 3;
constexpr int kWarmupAverageCount = 5;
constexpr int kWarmupTotalSamples = kWarmupDiscardCount + kWarmupAverageCount;
}


///////////////////////////////////////////////////////////////////////////////////////////////
// class Variometer

Variometer::Variometer() 
    : baroSensor(nullptr)
    , accelSensor(nullptr)
    , varioFilter(nullptr)
    , updateCount(0)
    , warmupAltSum(0.0f)
    , lastUpdateUs(0)
    , lastFilterUs(0)
    , pressure(101325.0f)
    , temperature(15.0f)
    , seaLevel(101325.0f)
    , altitudeDrift(0.0f)
    , altitude(0.0f)
    , altitudeFiltered(0.0f)
    , vario(0.0f)
{
}

int Variometer::begin(IBarometer* baro, IVarioFilter* filter, IVerticalAccel* accel)
{
    baroSensor = baro;
    varioFilter = filter;
    accelSensor = accel;

    pressure = seaLevel;
    temperature = 15.0f;
    altitudeDrift = 0.0f;
    altitude = 0.0f;
    altitudeFiltered = 0.0f;
    vario = 0.0f;

    updateCount = 0;
    warmupAltSum = 0.0f;
    lastUpdateUs = micros();
    lastFilterUs = lastUpdateUs;

    return 0;
}

void Variometer::end()
{
}

int Variometer::update()
{
    uint32_t nowUs = micros();
    uint32_t elapsedUs = nowUs - lastUpdateUs;
    if (elapsedUs < kUpdatePeriodUs)
        return -1;

    // Advance schedule anchor without accumulating loop jitter drift;
    // resync if delayed by more than 2 periods.
    if (elapsedUs > (kUpdatePeriodUs * 2UL))
        lastUpdateUs = nowUs;
    else
        lastUpdateUs += kUpdatePeriodUs;

    if (measure() < 0)
        return -1;

    updateInternal();
    
    return (updateCount > kWarmupTotalSamples) ? 1 : 0;
}

int Variometer::updatePeriodic()
{
    if (measure() < 0)
        return -1;

    updateInternal();

    return (updateCount > kWarmupTotalSamples) ? 1 : 0;
}

void Variometer::resetUpdate()
{
}

void Variometer::calibrateSeaLevel(float altitudeRef)
{
    seaLevel = calculateSeaLevel(pressure, temperature, altitudeRef);

    updateCount = 0;
    warmupAltSum = 0.0f;
}

float Variometer::calculateSeaLevel(float pressurePa, float /*temperature*/, float altitudeM)
{
    // ISA inverse barometric formula (independent of sensor chip temperature)
    double base = 1.0 - ((double)altitudeM / kIsaScaleMeters);
    if (base <= 0.05)
        return seaLevel;

    return (float)((double)pressurePa / pow(base, kIsaInvExponent));
}

float Variometer::pressureToAltitudeISA(float pressurePa, float seaLevelPa)
{
    // ISA standard atmosphere formula (double precision prevents cancellation near seaLevel)
    return (float)(kIsaScaleMeters * (1.0 - pow((double)pressurePa / (double)seaLevelPa, kIsaExponent)));
}

int Variometer::measure()
{
    float p, t;
    if (!baroSensor || !baroSensor->getData(&p, &t))
        return -1;

    pressure = p;
    temperature = t;

    return 0; // updated
}

void Variometer::updateInternal()
{
    uint32_t nowUs = micros();
    altitude = pressureToAltitudeISA(pressure, seaLevel);

    if (!isfinite(altitude))
    {
        LOGe("Invalid baro altitude. Skipping sample.");
        return;
    }

    // Warmup: discard initial transient samples, then average to seed filter z0
    if (updateCount < kWarmupTotalSamples)
    {
        updateCount++;
        if (updateCount > kWarmupDiscardCount)
        {
            warmupAltSum += altitude;
        }
        if (updateCount == kWarmupTotalSamples)
        {
            float initAlt = warmupAltSum / (float)kWarmupAverageCount;
            varioFilter->reset(initAlt);
            altitudeFiltered = initAlt;
            vario = 0.0f;
            lastFilterUs = nowUs;
        }
        return;
    }

    float dt = (float)(uint32_t)(nowUs - lastFilterUs) * 1.0e-6f;
    if (dt < kMinFilterDtSec)
        return;

    lastFilterUs = nowUs;

    if (dt > kMaxFilterDtSec)
    {
        LOGe("Vario dt too large (%.3fs). Resetting filter.", dt);
        varioFilter->reset(altitude);
        altitudeFiltered = altitude;
        vario = 0.0f;
        return;
    }

    // Optional IMU vertical acceleration input (gravity-compensated, earth-frame [m/s^2])
    float va = 0.0f;
    bool hasAccel = false;
    if (accelSensor != nullptr)
    {
        float az = 0.0f;
        if (accelSensor->getVerticalAccel(&az) && isfinite(az))
        {
            va = az;
            hasAccel = true;
        }
    }

    float altitude_ = 0.0f, vario_ = 0.0f;
    varioFilter->update(altitude, va, dt, hasAccel, &altitude_, &vario_);

    if (isfinite(altitude_) && isfinite(vario_))
    {
        altitudeFiltered = altitude_;
        vario = vario_;
        if (updateCount == kWarmupTotalSamples)
            updateCount = kWarmupTotalSamples + 1;
    }
    else
    {
        // Something went wrong, re-run warmup reset!
        LOGe("Something is going wrong!! Reset vario filter.");
        updateCount = 0;
        warmupAltSum = 0.0f;
    }
}
