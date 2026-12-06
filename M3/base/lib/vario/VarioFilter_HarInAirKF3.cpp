// VarioFilter_HarInAirKVarioFilter_HarInAirKF2F2.cpp
//

#ifdef ARDUINO
#include <Arduino.h>
#else
#include <SDL2/SDL.h>
#endif

#include "VarioFilter_HarInAirKF3.h"
#include "utils.h"

#define KALMAN_UPDATE_FREQ          (25)




///////////////////////////////////////////////////////////////////////////////////////////////
//

VarioFilter_HarInAirKF3::VarioFilter_HarInAirKF3()
{
}


int VarioFilter_HarInAirKF3::begin(float zVariance, float zAccelVariance, float zAccelBiasVariance, float altitude)
{
	// init values
	zAccelVariance_ = zAccelVariance;
    zAccelBiasVariance_ = zAccelBiasVariance;
	zVariance_ = zVariance;

	//
	reset(altitude);

	return 0;
}

void VarioFilter_HarInAirKF3::update(float altitude, float va, float dt, bool /*hasAccel*/,
                                     float* altitudeFilteredPtr, float* varioPtr)
{
	if (dt <= 0.0f)
		dt = 1.0f / KALMAN_UPDATE_FREQ;

	//
	// prediction (exact kinematics matching F matrix: z += v*dt + 0.5*a*dt^2)
	//
	float accel = va - aBias_;
	z_ += v_ * dt + 0.5f * accel * dt * dt;
	v_ += accel * dt;

	// Predict State Covariance matrix
	float t00,t01,t02;
	float t10,t11,t12;
	float t20,t21,t22;

	float dt2div2 = dt * dt / 2.0f;
	float dt3div2 = dt2div2 * dt;
	float dt4div4 = dt2div2 * dt2div2;

	t00 = Pzz_ + dt * Pvz_ - dt2div2 * Paz_;
	t01 = Pzv_ + dt * Pvv_ - dt2div2 * Pav_;
	t02 = Pza_ + dt * Pva_ - dt2div2 * Paa_;

	t10 = Pvz_ - dt * Paz_;
	t11 = Pvv_ - dt * Pav_;
	t12 = Pva_ - dt * Paa_;

	t20 = Paz_;
	t21 = Pav_;
	t22 = Paa_;

	Pzz_ = t00 + dt * t01 - dt2div2 * t02;
	Pzv_ = t01 - dt * t02;
	Pza_ = t02;

	Pvz_ = t10 + dt * t11 - dt2div2 * t12;
	Pvv_ = t11 - dt * t12;
	Pva_ = t12;

	Paz_ = t20 + dt * t21 - dt2div2 * t22;
	Pav_ = t21 - dt * t22;
	Paa_ = t22;

	Pzz_ += dt4div4 * zAccelVariance_;
	Pzv_ += dt3div2 * zAccelVariance_;

	Pvz_ += dt3div2 * zAccelVariance_;
	Pvv_ += dt * dt * zAccelVariance_;

	Paa_ += zAccelBiasVariance_;

	// Error
	float innov = altitude - z_;
	float sInv = 1.0f / (Pzz_ + zVariance_);

	// Kalman gains
	float kz = Pzz_ * sInv;
	float kv = Pvz_ * sInv;
	float ka = Paz_ * sInv;

	// Update state
	z_ += kz * innov;
	v_ += kv * innov;
	aBias_ += ka * innov;

	*altitudeFilteredPtr = z_;
	*varioPtr = v_;

	// Update state covariance matrix
	Paz_ -= ka * Pzz_;
	Pav_ -= ka * Pzv_;
	Paa_ -= ka * Pza_;

	Pvz_ -= kv * Pzz_;
	Pvv_ -= kv * Pzv_;
	Pva_ -= kv * Pza_;

	Pzz_ -= kz * Pzz_;
	Pzv_ -= kz * Pzv_;
	Pza_ -= kz * Pza_;
}

void VarioFilter_HarInAirKF3::reset(float altitude)
{
	z_ = altitude;
	v_ = 0.0f; // vInitial;
	t_ = get_tick();

	aBias_ = 0.0f; // aBiasInitial;

	Pzz_ = 1.0f;
	Pzv_ = 0.0f;
	Pza_ = 0.0f;

	Pvz_ = 0.0f;
	Pvv_ = 1.0f;
	Pva_ = 0.0f;

	Paz_ = 0.0f;
	Pav_ = 0.0;
	Paa_ = 100000.0f;
}
