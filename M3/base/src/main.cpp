#include <Arduino.h>
#include <math.h>
#include "bsp.h"
#include "logger.h"

#include "Variometer.h"
#include "VarioSentence.h"
#include "keypad.h"
#include "Beeper.h"
#include "CubeSentence.h"
#include "HostCommand.h"

#ifndef DEBUG_MODE
#define DEBUG_MODE               0
#endif // DEBUG_MODE

#define VFILTER_HARINAIR_KF2     1
#define VFILTER_HARINAIR_KF3     2
#define VFILTER_HARINAIR_KF4d    3
#define VFILTER_ROBIN_KF         4
#define VFILTER_UNIFIED_KF       5

#define USE_KALMAN_FILTER        VFILTER_UNIFIED_KF

#if USE_KALMAN_FILTER == VFILTER_HARINAIR_KF2
#include "VarioFilter_HarInAirKF2.h"
#elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF3
#include "VarioFilter_HarInAirKF3.h"
#elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF4d
#include "VarioFilter_HarInAirKF4d.h"
#elif USE_KALMAN_FILTER == VFILTER_ROBIN_KF
#include "VarioFilter_RobinKF.h"
#elif USE_KALMAN_FILTER == VFILTER_UNIFIED_KF
#include "VarioFilter_UnifiedKF.h"
#else
#error "Invalid vario kalman-filter"
#endif

#if USE_KALMAN_FILTER == VFILTER_HARINAIR_KF2
VarioFilter_HarInAirKF2     varioFilter;
#elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF3
VarioFilter_HarInAirKF3     varioFilter;
#elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF4d
VarioFilter_HarInAirKF4d    varioFilter;
#elif USE_KALMAN_FILTER == VFILTER_ROBIN_KF
VarioFilter_RobinKF         varioFilter;
#elif USE_KALMAN_FILTER == VFILTER_UNIFIED_KF
VarioFilter_UnifiedKF       varioFilter;
#endif


class KeypadHandler : public IKeypadCallback
{
public:
    KeypadHandler() {}

    virtual void onPressed(uint8_t key);
    virtual void onLongPressed(uint8_t key);
    virtual void onReleased(uint8_t key);
};

Variometer vario;
VarioSentence varioSentense(VARIOMETER_LK8_SENTENCE);
KeypadHandler keyHandler;
Keypad keyPad;
Beeper beeper;
uint8_t mute = 1;

CubeSentence cubeNmea;
HostCommand hostCommand;
HostCommand debugCommand;

static float altitude = 0.0f, vSpeed = 0.0f;
static float dampingFactor = 1.0f;
static uint32_t varioInterval = 1000;
static int addCount = 0;

struct AltLogSession
{
  bool      active;
  Stream*   stream;
  uint32_t  startMs;
  uint32_t  durationMs;
  uint32_t  count;
  double    altMean;
  double    altM2;
  double    velSqSum;
  float     velPeak;
};

static AltLogSession altLog = { false, nullptr, 0, 0, 0, 0.0, 0.0, 0.0, 0.0f };

void startAltLog(Stream& stream, uint16_t durationSec)
{
  altLog.active     = true;
  altLog.stream     = &stream;
  altLog.startMs    = millis();
  altLog.durationMs = (uint32_t)durationSec * 1000UL;
  altLog.count      = 0;
  altLog.altMean    = 0.0;
  altLog.altM2      = 0.0;
  altLog.velSqSum   = 0.0;
  altLog.velPeak    = 0.0f;

  char hdr[96];
  snprintf(hdr, sizeof(hdr), "# ALTLOG START duration_s=%u freq_hz=%d",
           (unsigned)durationSec, SENSOR_UPDATE_FREQUENCY);
  altLog.stream->println(hdr);
  altLog.stream->println("ms,pressure_pa,temp_c,alt_raw_m,alt_filt_m,vel_mps");
}

void stopAltLog()
{
  if (!altLog.active)
    return;

  if (altLog.stream != nullptr)
  {
    double altStd = (altLog.count > 1) ? sqrt(altLog.altM2 / (double)(altLog.count - 1)) : 0.0;
    double velRms = (altLog.count > 0) ? sqrt(altLog.velSqSum / (double)altLog.count) : 0.0;

    char summary[128];
    snprintf(summary, sizeof(summary),
             "# STATS n=%lu alt_raw_mean=%.3f alt_raw_std=%.4f vel_rms=%.4f vel_peak=%.3f",
             (unsigned long)altLog.count, altLog.altMean, altStd, velRms, altLog.velPeak);
    altLog.stream->println("# ALTLOG END");
    altLog.stream->println(summary);
  }

  altLog.active = false;
}

void logAltSample(float prs, float temp, float altRaw, float altFilt, float vel)
{
  if (!altLog.active || altLog.stream == nullptr)
    return;

  uint32_t nowMs = millis();
  uint32_t elapsedMs = nowMs - altLog.startMs;

  // Welford online mean/variance for raw baro altitude & RMS/peak for velocity
  altLog.count++;
  double delta = (double)altRaw - altLog.altMean;
  altLog.altMean += delta / (double)altLog.count;
  double delta2 = (double)altRaw - altLog.altMean;
  altLog.altM2 += delta * delta2;

  altLog.velSqSum += (double)vel * (double)vel;
  float absVel = fabsf(vel);
  if (absVel > altLog.velPeak)
    altLog.velPeak = absVel;

  char line[96];
  snprintf(line, sizeof(line), "%lu,%.2f,%.2f,%.3f,%.3f,%.3f",
           (unsigned long)elapsedMs, prs, temp, altRaw, altFilt, vel);
  altLog.stream->println(line);

  if (altLog.durationMs > 0 && elapsedMs >= altLog.durationMs)
    stopAltLog();
}



void KeypadHandler::onPressed(uint8_t key) 
{
  LOGi("key-pressed: %d", key);

  cubeNmea.start("M3KBD");
  cubeNmea.append((int)key);
  cubeNmea.append((int)1);
  cubeNmea.finish();
}

void KeypadHandler::onLongPressed(uint8_t key) 
{
  LOGi("key-long-pressed: %d", key);

  cubeNmea.start("M3KBD");
  cubeNmea.append((int)key);
  cubeNmea.append((int)2);
  cubeNmea.finish();
}

void KeypadHandler::onReleased(uint8_t key) 
{
  LOGi("key-released: %d", key);

  cubeNmea.start("M3KBD");
  cubeNmea.append((int)key);
  cubeNmea.append((int)0);
  cubeNmea.finish();
}

void processCommand(Stream& stream, HostCommand& cmd)
{
  while (stream.available())
  {
    int code = cmd.push(stream.read());
    switch (code)
    {
    case HostCommand::CMD_MUTE:
      mute = cmd.getLastCommand().mute.state;
      LOGv("Receive Mute: %d", mute);
      if (mute)
        beeper.setMute();
      break;
    case HostCommand::CMD_ALTLOG:
      if (cmd.getLastCommand().altLog.enable)
        startAltLog(stream, cmd.getLastCommand().altLog.durationSec);
      else
        stopAltLog();
      break;
    }
  }
}

void setup() 
{
  bsp_hal_init();

  #if USE_KALMAN_FILTER == VFILTER_HARINAIR_KF2
  varioFilter.begin(40.0f, 1000000.0f, 0);
  #elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF3
  varioFilter.begin(KF_ZMEAS_VARIANCE, KF_ZACCEL_VARIANCE, KF_ACCELBIAS_VARIANCE, 0);
  #elif USE_KALMAN_FILTER == VFILTER_HARINAIR_KF4d

  // injects additional uncertainty depending on magnitude of acceleration
  // helps respond quickly to large accelerations while heavily filtering
  // in low acceleration situations.  Range : 0.5 - 1.5
  #define KF_ACCEL_VARIANCE_DEFAULT   100     // 50 ~ 150
  #define KF_ADAPT_DEFAULT            10     // 50 ~ 150

  varioFilter.begin(KF_ACCEL_VARIANCE_DEFAULT * 1000.0f, KF_ADAPT_DEFAULT / 100.0f, 0, 0, 0);
  #elif USE_KALMAN_FILTER == VFILTER_ROBIN_KF
  varioFilter.Configure(30.0f, 4.0f, altitude);
  #elif USE_KALMAN_FILTER == VFILTER_UNIFIED_KF
  UnifiedKFConfig kfCfg;
  kfCfg.sigmaZ         = KF_UNIFIED_SIGMA_Z;
  kfCfg.sigmaABaro     = KF_UNIFIED_SIGMA_A_BARO;
  kfCfg.sigmaABaroMax  = KF_UNIFIED_SIGMA_A_BARO_MAX;
  kfCfg.adaptGain      = KF_UNIFIED_ADAPT_GAIN;
  kfCfg.adaptThreshold = KF_UNIFIED_ADAPT_THRESHOLD;
  kfCfg.adaptTauSec    = KF_UNIFIED_ADAPT_TAU_SEC;
  kfCfg.huberSigma     = KF_UNIFIED_HUBER_SIGMA;
  kfCfg.sigmaAImu      = KF_UNIFIED_SIGMA_A_IMU;
  kfCfg.sigmaBImu      = KF_UNIFIED_SIGMA_B_IMU;
  varioFilter.begin(kfCfg, 0.0f);
  #endif

  // Future IMU integration: pass CreateVerticalAccel() as 3rd argument
  vario.begin(CreateBarometer(), &varioFilter, nullptr);
  keyPad.begin(CreateKeypadInput(), &keyHandler);
  beeper.begin(CreateTonePlayer());

  // outputs a sinus signal with frequency ~1000Hz and max. amplitude (default)
  //dac1.outputCW(1000);
  // outputs a sinus signal with frequency ~1000Hz, max. amplitude (default) and 180° phaseshift
  //dac2.outputCW(1000, DAC_CW_SCALE_1, DAC_CW_PHASE_180);  
}

void loop() 
{
  static uint8_t lastChar = 0;
  while (SerialGPS.available())
  {
    lastChar = SerialGPS.read();
    SerialHost.write(lastChar);
    #if DEBUG_MODE
    SerialDebug.write(lastChar);
    #endif

    if (lastChar == '\n')
      break;
  }

  if (cubeNmea.available() && (/*lastChar == 0 ||*/ lastChar == '\n'))
  {
    while (cubeNmea.available())
    {
      lastChar = cubeNmea.read();
      SerialHost.write(lastChar);
      #if DEBUG_MODE
      SerialDebug.write(lastChar);
      #endif

      if (lastChar == '\n')
        break;
    }
  }

  #if PROCESS_HOST_ONLY
  while (SerialHost.available())
  {
    int cmd = hostCommand.push(SerialHost.read());
    switch (cmd)
    {
    case HostCommand::CMD_MUTE:
      mute = hostCommand.getLastCommand().mute.state;
      LOGv("Receive Mute: %d", mute);
      if (mute)
        beeper.setMute();
      break;
    }
  }
  #else
  processCommand(SerialHost, hostCommand);
  processCommand(SerialDebug, debugCommand);
  #endif

  keyPad.update();
  beeper.update();

  if (vario.update() > 0)
  {
    // update vertical-speed, barometric-altitude, temperature
    float altRaw = vario.getAltitude();
    float alt = vario.getAltitudeFiltered();
    float vel = vario.getVelocity();

    if (altLog.active)
      logAltSample(vario.getPressure(), vario.getTemperature(), altRaw, alt, vel);

    //altitude = altitude + (alt - altitude) * dampingFactor;
    //vSpeed = vSpeed + (vel - vSpeed) * dampingFactor;
    altitude += alt;
    vSpeed += vel;
    addCount += 1;

    // update beep, vario-nmea, ...
    if (mute == 0)
      beeper.setVelocity(vel);
  }

  static uint32_t lastTick = millis();
  if (millis() - lastTick >= varioInterval && addCount > 0)
  {
    //
    lastTick = millis();

    //
    float temp = vario.getTemperature();
    float prs = vario.getPressure();
    altitude /= addCount;
    vSpeed /= addCount;
    LOGv("Accum: %d, Altitude: %f, VSpeed: %f", addCount, altitude, vSpeed);

    cubeNmea.start("M3VAR");
    cubeNmea.append(temp, 2);
    cubeNmea.append(prs, 0);
    cubeNmea.append(altitude, 0);
    cubeNmea.append(vSpeed, 2);
    cubeNmea.append(mute ? 1 : 0);
    cubeNmea.finish();

    altitude = 0;
    vSpeed = 0;
    addCount= 0;
  }
}


// $GPXXX,...,*xx
//
// $VARIO,{pressure},{temerature},{vertical-speed}*xx
// $KEY,{key number},{key state}*xx
//
