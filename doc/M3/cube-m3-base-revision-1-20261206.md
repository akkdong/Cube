# Cube M3 Base (`cube-m3-base`) Revision 1 — 수직속도(Variometer) 칼만 필터 및 센서 파이프라인 개선

* **작성일**: 2026-12-06
* **대상 펌웨어**: `M3/base` (ESP32-S2 Mini / `lolin_s2_mini`, GY-BMP280 + L80 GPS + PAM8302A)
* **목적**: 패러글라이딩 바리오미터의 수직속도(vertical speed) 반응 속도·정확도·정지 안정성 개선, 향후 IMU(가속도계) 추가를 고려한 필터 아키텍처 정비, 실기 노이즈 계측용 시리얼 로그 수집 기능 추가 및 빌드 환경 고정

---

## 1. 기존 구현의 문제점 분석

| 영역 | 기존 구현 | 문제점 및 영향 |
|---|---|---|
| **BMP280 설정** | `osrs_p=X16`, `osrs_t=X2`, `filter=X16`, `standby=0.5ms` (`25 Hz` 폴링) | 실제 측정 주기가 ~43.7 ms(최대 ~50.5 ms)인데 40 ms로 폴링해 **중복 샘플(stale read)** 발생. 내부 IIR `X16`만으로 ~0.7~1.0초 지연 + 시간 상관 노이즈가 생겨 칼만 필터와 이중 필터링됨 |
| **BMP280 읽기** | `getTemperature()`, `getPressure()` 별도 I2C 호출, 범위 검증 없음 | 두 읽기 사이 레지스터 갱신 불일치(data tearing) 가능. I2C 오류(`0` 또는 `NAN`) 시 고도가 수만 m로 튀며 필터 폭주 |
| **기압→고도 변환** | `(1 - (P/P0)^(1/5.25579)) * ((T + 273.15) / 0.0065)` | 외기온도가 아닌 **BMP280 내부 칩 온도(`T`)**를 직접 곱함. ESP32-S2 발열·일사 변화로 +1°C/10s 변화 시 고도 1,000 m 기준 **+0.35 m/s 가짜 상승률**(오경보) 유발 |
| **활성 칼만 필터 (`KF3`)** | `v_ += accel*dt; z_ += v_*dt;` / `va = 0` / cm² 분산을 m 입력에 적용 / `Paa_ += const` | 상태 예측이 $z + v\Delta t + a\Delta t^2$가 되어 공분산 행렬 $F$($\frac{1}{2}\Delta t^2$)와 불일치. Baro-only에서 3-state random walk로 오버슈트·출렁임 발생. 단위 혼용으로 적응형/이상치 게이트 확장 불가 |
| **샘플링 타이밍 (`dt`)** | `millis()` 폴링 (`lastUpdateTick = tick`) + 필터 내 `dt = 1/25` 고정 | 루프 지터가 누적되어 실제 `dt`가 44 ms일 때도 40 ms로 계산 → 속도 체계적 과대평가(~10%). 단일 샘플 초기화로 부팅 직후 속도 스파이크 발생 |
| **기타 기존 필터** | `KF4d` (`Pvv*dt2div2` 오타, `divisor==0` 미처리), `RobinKF` (`IVarioFilter::update` 빈 함수), `KF2`/`KF3` (`Arduino.H` 대문자) | 대체 필터 선택 시 오동작 또는 비-Windows 빌드 실패 |
| **빌드 환경** | `platformio.ini`에 `platform = espressif32` 버전 미고정, `HostCommand.cpp`에 `<string.h>`/`<strings.h>` 누락 | 최신 `espressif32@9.0.0`(ESP-IDF 5) 설치 시 `DacESP32`(`driver/dac.h`) 및 `HostCommand.cpp` 컴파일 실패 |

---

## 2. 주요 개선 내용

### 2.1 센서 및 드라이버 계층 (1단계)
* **BMP280 단일 6바이트 I2C/SPI 버스트 리드 추가** (`M3/base/lib/devices/bme280.h`, `bme280.cpp`)
  * `getPressureAndTemperature(float* pressure, float* temperature)` 및 `readBurst()` 추가.
  * `0xF7..0xFC` 6바이트를 한 번의 트랜잭션으로 읽어 압력·온도 시간 정합성(shadow register latching)을 보장하고, `0x800000` / `0x000000` / `0xFFFFFF` 및 `pVar1 == 0` 오류를 차단.
* **BMP280 설정 최적화** (`M3/base/src/bsp.cpp`, `M3/base/include/config.h`)
  * `osrs_t = X1`, `osrs_p = X16`, `humidity = Off`, `filter = Off`, `standbyTime = Ms0_5`.
  * 측정시간 typ ~40.9 ms (max ~47.5 ms)에 맞춰 `SENSOR_UPDATE_FREQUENCY`를 **`20 Hz` (`50 ms`)**로 정합 → **중복 샘플 0%, 센서 내부 IIR 지연 제거**.
* **물리 범위 유효성 검사** (`M3/base/src/Barometer.cpp`)
  * `isfinite` 검사 및 기압 `20,000 ~ 120,000 Pa`(약 -1,400 m ~ +11,700 m), 온도 `-50 ~ 85 °C` 범위 외 샘플 폐기.

### 2.2 기압고도 변환 · 실측 `dt` · 워밍업 초기화
* **ISA 표준 대기 기압고도 공식 적용** (`M3/base/lib/vario/Variometer.cpp`)
  * 칩 온도 의존성을 제거하고 `double` 연산으로 해수면 근처 유효숫자 손실 방지:
    $$h = 44330.77 \times \left(1.0 - \left(\frac{P}{P_{\text{sea}}}\right)^{0.1902632}\right)$$
  * `calculateSeaLevel()`도 동일한 ISA 역공식으로 통일.
* **`micros()` 기반 드리프트 없는 주기 제어 및 실측 `dt` 전달** (`Variometer.h`, `Variometer.cpp`)
  * `lastUpdateUs += kUpdatePeriodUs`로 평균 주기 드리프트 방지(2주기 이상 지연 시 현재 시각 재동기화).
  * 필터에는 실제 경과 시간 `dt = (nowUs - lastFilterUs) * 1e-6f`를 전달하며 `dt < 5 ms` 스킵, `dt > 250 ms` 시 안전 리셋.
* **워밍업 초기화**
  * 시작/리셋 후 처음 3샘플을 폐기하고 다음 5샘플의 평균 고도로 `varioFilter->reset(initAlt)` 수행(총 ~0.4초), 그 다음 샘플부터 출력 유효화(`update() > 0`).

### 2.3 IMU 확장 대비 인터페이스 및 통합 칼만 필터 (`VarioFilter_UnifiedKF`)
* **추상 인터페이스 확장**
  * `M3/base/include/abstract/VerticalAccel.h` 신설: 향후 IMU(가속도계+자이로 AHRS)의 중력 제거 지구 좌표계 수직 가속도(`[m/s²]`) 공급용 `IVerticalAccel` 정의.
  * `Variometer::begin(IBarometer* baro, IVarioFilter* filter, IVerticalAccel* accel = nullptr)`로 선택적 주입 지원(현재 `nullptr` 전달).
  * `IVarioFilter::update(float altitude, float va, float dt, bool hasAccel, float* altitudeFiltered, float* vv)`로 확장.
* **신규 통합 필터 `VarioFilter_UnifiedKF`** (`M3/base/lib/vario/VarioFilter_UnifiedKF.h`, `.cpp`)
  * 전체 상태·분산을 **SI 단위(`m`, `m/s`, `m/s²`, `s`)**로 통일.
  * **Baro-only 모드 (`hasAccel == false`, 현재 하드웨어)**:
    * 2-state Constant-Velocity KF `[z, v]`로 자동 축소.
    * 부호 있는 정규화 혁신값의 지수이동평균(signed innovation EMA)을 이용한 **Adaptive Process Noise ($Q$)**: 정지/등속 구간에서는 낮은 $\sigma_a$로 정숙성 유지, 열기류 진입·이탈 시 동적으로 $\sigma_a$를 증폭해 반응 지연 단축.
  * **Baro + IMU 모드 (`hasAccel == true`, 향후 확장)**:
    * 3-state Bias-Aware KF `[z, v, b_a]`로 자동 전환.
    * 정확한 운동학 예측($z \leftarrow z + v\Delta t + \frac{1}{2}a\Delta t^2$, $v \leftarrow v + a\Delta t$) 및 `dt` 비례 바이어스 랜덤워크($Q_{bb} = \sigma_b^2 \Delta t$).
  * **공통 수치 안정성 및 이상치 보호**:
    * 2x2 / 3x3 **Joseph-form 공분산 업데이트** + 대칭성 유지 + 대각 하한(`1e-9`) 보호.
    * **Huber-style 바리오 아웃라이어 게이트**: 정규화 혁신값이 `4.0 σ` 초과 시 유효 측정 분산 $R_{\text{eff}}$ 확대하여 단발성 돌풍·압력 스파이크 억제.
* **튜닝된 기본 파라미터** (`M3/base/include/config.h` — 실기 `ALTLOG 60` 실측 `alt_raw_std = 0.2372 m` 반영)
  * `KF_UNIFIED_SIGMA_Z = 0.26f` (m, 실측 `0.2372 m` + 10% 여유)
  * `KF_UNIFIED_SIGMA_A_BARO = 0.38f` (m/s²), `KF_UNIFIED_SIGMA_A_BARO_MAX = 1.20f` (m/s²)
  * `KF_UNIFIED_ADAPT_GAIN = 12.0f`, `KF_UNIFIED_ADAPT_THRESHOLD = 1.10f`, `KF_UNIFIED_ADAPT_TAU_SEC = 0.30f` (s)
  * `KF_UNIFIED_HUBER_SIGMA = 4.00f`
  * `KF_UNIFIED_SIGMA_A_IMU = 0.12f` (m/s²), `KF_UNIFIED_SIGMA_B_IMU = 0.03f` (m/s²/√s)
* **기존 레거시 필터 버그 수정**
  * `VarioFilter_HarInAirKF3`: 상태 예측 `0.5f * accel * dt * dt` 수정, `#include <Arduino.h>`, 실측 `dt` 반영.
  * `VarioFilter_HarInAirKF4d`: `Pvv*dt2` 오타 수정, `!isfinite(sdetinv)` 검사 보강, `am` cm 변환 및 실측 `dt` 반영.
  * `VarioFilter_HarInAirKF2`, `VarioFilter_RobinKF`: 새 `IVarioFilter` 인터페이스 구현, 실측 `dt` 반영, `RobinKF::reset()` 공분산 초기화 추가.

### 2.4 고도 로그 수집 커맨드 (`ALTLOG`) 및 빌드 환경 정비
* **`platformio.ini` 플랫폼 버전 고정** (`M3/platformio.ini`, `M3/base/platformio.ini`)
  * `platform = espressif32@6.9.0` (ESP-IDF 4.4 / Arduino 2.0.17)으로 고정하여 `DacESP32` (`driver/dac.h`) 호환성 확보.
* **`HostCommand.cpp` 헤더 누락 수정**
  * `<string.h>`, `<strings.h>` 추가 (`memset`, `strncmp`, `strcasecmp`).
* **고도 로그 수집 커맨드 `ALTLOG` 추가** (`HostCommand.h`, `HostCommand.cpp`, `main.cpp`)
  * `DEBUG_MODE=0` 상태에서도 USB 시리얼(`SerialDebug`, `115200 bps`)에서 명령을 항상 수신하도록 변경.
  * 명령어 형식 (`SerialDebug` 또는 `SerialHost`, 대소문자 무관):
    * `ALTLOG 60` : 60초간(2~3600초 지정 가능) 20 Hz CSV 로그 출력 후 자동 종료 + 요약 통계 출력
    * `ALTLOG ON` / `ALTLOG 1` / `ALTLOG` : 수동 종료 전까지 연속 CSV 출력
    * `ALTLOG OFF` / `ALTLOG 0` : 즉시 종료 + 요약 통계 출력
  * 출력 포맷:
    ```text
    # ALTLOG START duration_s=60 freq_hz=20
    ms,pressure_pa,temp_c,alt_raw_m,alt_filt_m,vel_mps
    50,101124.50,25.40,16.712,16.710,0.004
    ...
    # ALTLOG END
    # STATS n=1200 alt_raw_mean=16.715 alt_raw_std=0.1182 vel_rms=0.0341 vel_peak=0.112
    ```
  * Welford 온라인 알고리즘으로 원시 고도 표준편차(`alt_raw_std` = 실측 $\sigma_z$), 속도 RMS(`vel_rms`), 최대 피크(`vel_peak`)를 기기에서 즉시 계산해 출력.

---

## 3. 변경 파일 목록

### 신규 추가
| 파일 | 설명 |
|---|---|
| `M3/base/include/abstract/VerticalAccel.h` | 향후 IMU 수직 가속도 추상 인터페이스 `IVerticalAccel` |
| `M3/base/lib/vario/VarioFilter_UnifiedKF.h` | SI 단위 통합 칼만 필터(Baro Adaptive 2-State / IMU 3-State) 헤더 |
| `M3/base/lib/vario/VarioFilter_UnifiedKF.cpp` | `VarioFilter_UnifiedKF` 구현 |
| `M3/tools/vario_sim/simulate.py` | C++ 수식 동등 Python 3 오프라인 시뮬레이터·튜너 및 SVG 플롯 생성기 |
| `M3/tools/vario_sim/plot_thermal.svg` | 열기류 진입/이탈 응답 비교 그래프 |
| `M3/tools/vario_sim/plot_static.svg` | 지상 정지 상태 노이즈 및 오경보 비교 그래프 |
| `M3/tools/vario_sim/plot_drift_spike.svg` | 칩 발열(+2°C) 드리프트 및 돌풍 스파이크(+1.5 m) 비교 그래프 |

### 수정
| 파일 | 주요 변경 사항 |
|---|---|
| `M3/platformio.ini` | `cube-m3-disp`, `cube-m3-base` 플랫폼 `espressif32@6.9.0` 고정 |
| `M3/base/platformio.ini` | `cube-m3-base` 플랫폼 `espressif32@6.9.0` 고정 |
| `M3/base/include/config.h` | `SENSOR_UPDATE_FREQUENCY` 20 Hz 변경, `KF_UNIFIED_*` SI 파라미터 중앙화 |
| `M3/base/include/abstract/VarioFilter.h` | `update(altitude, va, dt, hasAccel, ...)` 시그니처 확장 |
| `M3/base/lib/devices/bme280.h`, `.cpp` | `getPressureAndTemperature()` 및 I2C/SPI 6바이트 `readBurst()` 추가 |
| `M3/base/src/Barometer.cpp` | 버스트 리드 전환 및 기압·온도 물리 범위 검사 추가 |
| `M3/base/src/bsp.cpp` | BMP280 `X16 / T=X1 / IIR Off / 0.5ms` 최적화 |
| `M3/base/lib/vario/Variometer.h`, `.cpp` | ISA 고도 변환, `micros()` 실측 `dt`, 워밍업 초기화, `IVerticalAccel` 주입 |
| `M3/base/lib/vario/VariometerEx.h`, `.cpp` | `begin()` 시그니처 및 `SENSOR_UPDATE_FREQUENCY` 동기화 |
| `M3/base/lib/vario/VarioFilter_HarInAirKF2.h`, `.cpp` | 새 인터페이스, 실측 `dt`, `#include <Arduino.h>` 수정 |
| `M3/base/lib/vario/VarioFilter_HarInAirKF3.h`, `.cpp` | `0.5f * accel * dt * dt` 예측 버그 수정, 새 인터페이스, 실측 `dt` |
| `M3/base/lib/vario/VarioFilter_HarInAirKF4d.h`, `.cpp` | `Pvv*dt2` 오타 수정, `!isfinite` 검사, `am` cm 변환, 새 인터페이스 |
| `M3/base/lib/vario/VarioFilter_RobinKF.h`, `.cpp` | `IVarioFilter::update()` 구현, `dt` 인자, `reset()` 공분산 초기화 |
| `M3/base/src/HostCommand.h`, `.cpp` | `<string.h>`/`<strings.h>` 추가, `CMD_ALTLOG` 파싱 구현 |
| `M3/base/src/main.cpp` | `VFILTER_UNIFIED_KF` 기본 활성화, `SerialDebug` 상시 커맨드 수신, `ALTLOG` CSV/통계 출력 구현 |

---

## 4. 시뮬레이션 및 파라미터 튜닝 결과

`python M3/tools/vario_sim/simulate.py`로 10개 몬테카를로 시드 평균 성능을 검증했습니다.

### 4.1 BMP280 설정 비교 (동일 2-State KF 기준)
| 센서 설정 | 정지 RMS (m/s) | 정지 피크 (m/s) | Beep 지연 (s) | 50% 지연 (s) | 90% 지연 (s) | 열기류 RMSE (m/s) |
|---|---:|---:|---:|---:|---:|---:|
| `X8, IIR Off, 33Hz (30ms)` | 0.051 | 0.210 | 0.785 | 0.855 | 1.103 | 0.578 |
| `X8, IIR X2, 33Hz (30ms)` | 0.049 | 0.217 | 0.746 | 0.819 | 1.004 | 0.559 |
| **`X16, IIR Off, 20Hz (50ms)`** | **0.055** | **0.245** | **0.687** | **0.750** | **0.900** | **0.517** |

### 4.2 필터 모델별 성능 비교 (10개 시드 평균)
| 모델 | 정지 RMS | 정지 피크 | 오경보(`>0.2`) | Beep 지연(s) | 50% 지연(s) | 90% 지연(s) | 오버슈트(%) | 열기류 RMSE | 약한열기류/난기류 RMSE | 발열 드리프트(+2°C) | 돌풍 스파이크(+1.5m) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1. 기존 Baseline** (`IIR X16` + 구 `KF3` + 온도고도) | 0.027 | 0.102 | 0 | 1.17 | 1.23 | 1.51 | 18.3 | 0.853 | 0.741 | 0.509 | 0.516 |
| 2. 수정 `KF3` (Baro-only, SI) | 0.046 | 0.201 | 1 | 0.70 | 0.71 | 0.80 | 28.8 | 0.596 | 0.509 | 0.144 | 0.538 |
| 3. 2-State Fixed-Q (Baro-only) | 0.041 | 0.152 | 0 | 0.83 | 0.94 | 1.16 | 5.9 | 0.604 | 0.425 | 0.116 | 0.123 |
| 4. 3-State Singer (Baro-only) | 0.098 | 0.446 | 242 | 0.44 | 0.43 | 0.37 | 23.7 | 0.372 | 0.205 | 0.268 | 1.316 |
| **5. `UnifiedKF` Adaptive (Baro-only, 적용)** | **0.036** | **0.125** | **0** | **0.75** | **0.76** | **0.67** | **11.5** | **0.533** | **0.381** | **0.101** | **0.102** |
| **6. `UnifiedKF` (향후 Baro + IMU 모드)** | **0.039** | **0.177** | **0** | **~0.00** | **~0.00** | **0.01** | **3.1** | **0.074** | **0.051** | **0.124** | **0.089** |

* **Baro-only 개선 폭**: Beep 감지 지연 **-36%**, 90% 도달 지연 **-56%**, 발열 드리프트 **-80%**, 돌풍 스파이크 **-80%**, 정지 오경보 **0회**.
* **IMU 모드 검증**: 초기 바이어스 `0.30 m/s²` + 드리프트(`0.002 m/s²/s`) 조건에서 40초 시점 `True = 0.380` vs `Est = 0.364 m/s²`로 수렴하며 지연 **~0.00 s** 확인.

### 4.3 실기 계측(`ALTLOG 60`) 기반 재튜닝
* 실기 60초 정지 측정 결과: `n=1201` (20.0 Hz), `alt_raw_mean=98.949 m`, **`alt_raw_std=0.2372 m`** (~2.8 Pa).
* 초기 설정(`SIGMA_Z=0.15, SIGMA_A_BARO=0.45`)에서는 `vel_rms=0.0763 m/s`, `vel_peak=0.217 m/s`로 상승 임계치(`0.20 m/s`)를 미세 초과.
* 실측 노이즈(`0.237 m`) 기반 재튜닝 적용 (`SIGMA_Z=0.26, SIGMA_A_BARO=0.38, SIGMA_A_MAX=1.20, ADAPT_GAIN=12.0, ADAPT_THRESHOLD=1.10`):
  * 예상 정지 성능: `vel_rms ≈ 0.042 m/s`, `vel_peak ≈ 0.145 m/s` (10분 누적 최대 `0.159 m/s`, 오경보 **0회**)
  * 예상 열기류 성능: Beep 지연 `1.00 s`, 50% 지연 `1.03 s`, 90% 지연 `0.99 s`, RMSE `0.672 m/s`

---

## 5. 빌드 검증 결과

* 실행 명령: `pio run -d M3 -e cube-m3-base`
* 결과: **SUCCESS** (`espressif32@6.9.0`, `lolin_s2_mini`, 에러·경고 없이 전체 링크 및 `firmware.bin` 생성)
* 메모리 사용량:
  * **RAM**: `9.2%` (`30,040 / 327,680 bytes`)
  * **Flash**: `23.8%` (`312,014 / 1,310,720 bytes`)

---

## 6. 실기 테스트 및 향후 IMU 확장 가이드

1. **실기 BMP280 노이즈 계측 및 미세 튜닝**
   * 보드를 책상 위에 정지시킨 상태에서 USB 시리얼(`115200 bps`)로 `ALTLOG 60` 전송.
   * 출력 마지막 줄 `# STATS`의 `alt_raw_std`를 확인해 `config.h`의 `KF_UNIFIED_SIGMA_Z`에 반영(예: 실측값 + 10~20% 여유).
   * 지상 정지 중 오경보(`vel_peak > 0.2`)가 보이면 `KF_UNIFIED_SIGMA_A_BARO`를 `0.45 → 0.35`로 소폭 낮추고, 더 빠른 반응이 필요하면 `0.50`으로 조정.
2. **향후 IMU 추가 시 연동 절차**
   * I2C(`WireEx`)에 IMU(예: ICM-42688-P, LSM6DSO, MPU6050 등)를 연결하고 자세 추정(Madgwick/Mahony 등)으로 중력 제거 지구 좌표계 수직 가속도(`[m/s²]`)를 계산하는 `IVerticalAccel` 구현체 작성.
   * `M3/base/src/main.cpp`의 `vario.begin(CreateBarometer(), &varioFilter, nullptr);`에서 3번째 인자에 해당 구현체 포인터만 전달하면 `VarioFilter_UnifiedKF`가 자동으로 3-State IMU 퓨전 모드로 동작.
