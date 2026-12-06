// VarioFilter.h
//

#ifndef __VARIO_FILTER_H__
#define __VARIO_FILTER_H__


///////////////////////////////////////////////////////////////////////////////////////////////
// interface IVarioFilter

struct IVarioFilter
{
    // altitude         : barometric altitude [m]
    // va               : earth-frame vertical linear acceleration [m/s^2] (used when hasAccel == true)
    // dt               : actual elapsed time since previous filter update [s]
    // hasAccel         : true if va is a valid IMU measurement, false for baro-only mode
    // altitudeFiltered : output filtered altitude [m]
    // vv               : output filtered vertical speed [m/s]
    virtual void update(float altitude, float va, float dt, bool hasAccel,
                        float* altitudeFiltered, float* vv) = 0;
    virtual void reset(float altitude) = 0;
};



///////////////////////////////////////////////////////////////////////////////////////////////
//

IVarioFilter* CreateVarioFilter();


#endif // __VARIO_FILTER_H__
