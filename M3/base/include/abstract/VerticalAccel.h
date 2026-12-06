// VerticalAccel.h
//

#ifndef __VERTICAL_ACCEL_H__
#define __VERTICAL_ACCEL_H__


///////////////////////////////////////////////////////////////////////////////////////////////
// interface IVerticalAccel
//
// Abstraction for a future IMU (accelerometer + gyroscope / AHRS) providing
// gravity-compensated, earth-frame vertical linear acceleration in m/s^2
// (positive upwards / zenith).

struct IVerticalAccel
{
    virtual ~IVerticalAccel() {}

    // Returns true if a valid earth-frame vertical linear acceleration sample
    // [m/s^2] was written to *azMps2.
    virtual bool getVerticalAccel(float* azMps2) = 0;
};


#endif // __VERTICAL_ACCEL_H__
