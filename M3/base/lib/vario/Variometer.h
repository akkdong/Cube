// Variometer.h
//

#ifndef __VARIOMETER_H__
#define __VARIOMETER_H__

#include <stdint.h>

#include "abstract/Barometer.h"
#include "abstract/VarioFilter.h"
#include "abstract/VerticalAccel.h"


///////////////////////////////////////////////////////////////////////////////////////////////
// class Variometer

class Variometer
{
public:
	Variometer();

public:
	virtual int				begin(IBarometer* baro, IVarioFilter* filter, IVerticalAccel* accel = nullptr);
	virtual void			end();

	virtual int				update();
	virtual int				updatePeriodic();
	
	virtual void			resetUpdate();

	float					getPressure() { return pressure; }
	float					getTemperature() { return temperature; }
	float					getAltitudeFiltered() { return altitudeFiltered; }
	float					getAltitudeCalibrated() { return altitudeFiltered + altitudeDrift; }
	float					getAltitude() { return altitude; }
	float					getVelocity() { return vario; }

	void					calibrateAltitude(float altitudeRef) { altitudeDrift = altitudeRef - altitudeFiltered; }
	void					calibrateSeaLevel(float altitudeRef);
	
protected:
	int						measure();
	void					updateInternal();

	float					calculateSeaLevel(float pressure, float temperature, float altitude);
	float					pressureToAltitudeISA(float pressurePa, float seaLevelPa);

protected:
	// sensors
    IBarometer *            baroSensor;
    IVerticalAccel *        accelSensor;
    // filter
    IVarioFilter*           varioFilter;

    // vario timing & warmup
	int						updateCount;
	float					warmupAltSum;
	uint32_t				lastUpdateUs;
	uint32_t				lastFilterUs;
    
	float					pressure;
	float					temperature;
	float					seaLevel;
	float					altitudeDrift;
	float					altitude;
    float                   altitudeFiltered;
	
    float                   vario;
};


#endif // __VARIOMETER_H__
