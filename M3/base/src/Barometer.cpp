// Barometer.cpp
//

#include <Arduino.h>
#include <math.h>

#include "abstract/Barometer.h"
#include "bsp.h"
#include "logger.h"


///////////////////////////////////////////////////////////////////////////////////////////////
// class Barometer declaration

class Barometer : public IBarometer
{
public:
    Barometer();

public:
    bool getData(float* p, float* t);

protected:
    #if USE_UPDATE_TICK
    uint32_t    lastTick;
    #endif
};


///////////////////////////////////////////////////////////////////////////////////////////////
// class Barometer implementation

Barometer::Barometer() 
    #if USE_UPDATE_TICK
    : lastTick(millis())
    #endif
{
}

bool Barometer::getData(float* p, float* t)
{
    //
    #if USE_UPDATE_TICK
    uint32_t tick = millis();
    if (tick - lastTick < 1000 / SENSOR_UPDATE_FREQUENCY)
        return false;
    lastTick = tick;
    #endif

    float pressure = 0.0f;
    float temperature = 0.0f;

    // Single atomic 6-byte I2C burst read (0xF7..0xFC)
    if (!baro.getPressureAndTemperature(&pressure, &temperature))
        return false;

    // Physical sanity check (approx -1,400 m to +11,700 m, -50 C to +85 C)
    if (!isfinite(pressure) || !isfinite(temperature))
        return false;
    if (pressure < 20000.0f || pressure > 120000.0f)
        return false;
    if (temperature < -50.0f || temperature > 85.0f)
        return false;

    *p = pressure;
    *t = temperature;

    return true;
}




///////////////////////////////////////////////////////////////////////////////////////////////
//

IBarometer* CreateBarometer()
{
    static Barometer _baro;
    return &_baro;
}
