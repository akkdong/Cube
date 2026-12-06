# M3/base 수직속도(Variometer) 개선 및 IMU 확장 대비 구현 계획

## 목표
1. **기반 파이프라인 개선 (1단계)**: BMP280 센서 설정 최적화(지연·중복 샘플 제거), 6바이트 I2C 버스트 리드, ISA 표준 고도 변환(온도 드리프트 제거), `micros()` 기반 실측 `dt` 및 워밍업 초기화 적용.
2. **IMU 확장 대비 통합 칼만 필터 도입 (2단계)**: SI 단위(`m`, `m/s`, `m/s²`, `s`)로 통일되고 수치적으로 안정적인(Joseph form + 이상치 방어) 칼만 필터를 구현하여, **현재 Baro-only 환경**의 성능을 극대화하면서도 **향후 IMU 추가 시 필터·인터페이스 변경 없이 즉시 퓨전 모드로 전환**할 수 있게 설계.
3. **시뮬레이션 검증 및 파라미터 튜닝 (3단계)**: C++ 펌웨어와 수식이 동일한 Python 시뮬레이터를 구축하여 현재 구현 대비 지연 시간·정지 노이즈·오버슈트·IMU 퓨전 성능을 정량 비교하고 최적 파라미터 확정.

---

## 전체 아키텍처 (IMU 확장 대응)

```mermaid
flowchart LR
    BMP["BMP280 (I2C Burst, IIR Off/X2)"] --> BARO["IBarometer (유효성 검사)"]
    IMU["향후 IMU (I2C, 중력보정 수직가속도)"] -.->|"옵션 (현재 nullptr)"| ACC["IVerticalAccel"]
    BARO --> VARIO["Variometer (ISA 고도, micros dt, 워밍업)"]
    ACC -.-> VARIO
    VARIO --> KF["VarioFilter_UnifiedKF (SI 단위)"]
    KF -->|"hasAccel=false: Adaptive 2-State KF"| OUT["altFiltered, vel"]
    KF -.->|"hasAccel=true: Bias-Aware 3-State KF"| OUT
    OUT --> BEEP["Beeper (즉각 반응)"]
    OUT --> NMEA["M3VAR NMEA (disp 전송)"]
```

---

## 1단계: 센서·물리식·타이밍 기반 개선

### 1-1. BMP280 드라이버 버스트 리드 및 설정 최적화
* **[bme280.h](file:///d:/Work/Private/Cube/M3/base/lib/devices/bme280.h) / [bme280.cpp](file:///d:/Work/Private/Cube/M3/base/lib/devices/bme280.cpp)**
  * `bool getPressureAndTemperature(float* pressure, float* temperature) const` 메서드 추가.
  * `0xF7`부터 **6바이트를 단일 I2C 버스트 리드**로 읽어 압력·온도 레지스터의 시간 정합성(shadow register latching) 보장.
  * `rawTemperature == 0x800000` 또는 `rawPressure == 0x800000`, `var1 == 0` 등의 오류 시 `false` 반환.
* **[Barometer.cpp](file:///d:/Work/Private/Cube/M3/base/src/Barometer.cpp)**
  * `getTemperature()` / `getPressure()` 개별 호출을 `getPressureAndTemperature()` 단일 호출로 교체.
  * 물리적 유효 범위 검사 추가: `isfinite(p) && isfinite(t) && p >= 20000.0f && p <= 120000.0f`.
* **[bsp.cpp](file:///d:/Work/Private/Cube/M3/base/src/bsp.cpp)**
  * 현재 `osrs_p = X16, osrs_t = X2, filter = X16` → 측정시간 ~43.7 ms(최대 ~50.5 ms), 내부 IIR 지연 ~0.7~1.0초, 25 Hz 폴링과 충돌(중복 샘플 발생).
  * 개선안(시뮬레이션으로 최종 선정):
    * **후보 A (33 Hz / 30 ms 주기 권장)**: `osrs_t = X1`, `osrs_p = X8`, `filter = Off` (또는 `X2`), `standbyTime = Ms0_5` → 측정시간 typ 22.5 ms (max 26.2 ms)로 **30 ms 주기 폴링 시 100% 새 샘플 보장**, 내부 IIR 지연 제거.
    * **후보 B (20 Hz / 50 ms 주기)**: `osrs_t = X1`, `osrs_p = X16`, `filter = Off`, `standbyTime = Ms0_5` → 측정시간 typ 40.9 ms (max 47.5 ms)로 50 ms 주기 폴링 시 100% 새 샘플 보장.

### 1-2. ISA 표준 기압고도 변환 (온도 드리프트 제거)
* **[Variometer.cpp](file:///d:/Work/Private/Cube/M3/base/lib/vario/Variometer.cpp)**
  * 기존 식은 BMP280 내부 칩 온도를 곱해 기기 발열/일사 변화 시 가짜 상승률을 유발.
  * 항공 표준 대기(ISA) 공식으로 변경 (`double` 정밀도로 `1.0 - pow(...)` 유효숫자 손실 방지):
    ```cpp
    static constexpr double ISA_SCALE = 44330.77;
    static constexpr double ISA_EXPONENT = 0.1902632; // R*L / (g*M)
    altitude = (float)(ISA_SCALE * (1.0 - pow((double)pressure / (double)seaLevel, ISA_EXPONENT)));
    ```
  * `calculateSeaLevel()`도 동일한 ISA 역공식으로 통일.

### 1-3. 실측 `dt` 측정 및 워밍업 초기화
* **[Variometer.h](file:///d:/Work/Private/Cube/M3/base/lib/vario/Variometer.h) / [Variometer.cpp](file:///d:/Work/Private/Cube/M3/base/lib/vario/Variometer.cpp)**
  * `micros()` 기반으로 이전 유효 측정 이후 실제 경과 시간 `dt` (`float`, 초 단위) 계산.
  * `dt` 이상치 방어: `dt < 0.005f`이면 스킵, `dt > 0.25f`이면 필터 리셋(장시간 블로킹 후 속도 폭주 방지).
  * 폴링 주기를 `lastUpdateUs += updatePeriodUs` 방식으로 보정하여 드리프트 최소화.
  * **워밍업 초기화**: 시작/리셋 후 처음 3샘플을 버리고 다음 5샘플의 평균 고도로 `varioFilter->reset(avgAltitude)` 수행 후, 그 다음 샘플부터 필터 갱신 시작.

---

## 2단계: IMU 확장 대비 인터페이스 및 칼만 필터 설계

### 2-1. 추상 인터페이스 확장
* **[NEW] `base/include/abstract/VerticalAccel.h`**:
  ```cpp
  struct IVerticalAccel
  {
      // 중력 제거된 지구 좌표계 수직 가속도 [m/s^2] (상승 방향 양수)
      virtual bool getVerticalAccel(float* azMps2) = 0;
  };
  ```
  * `Variometer::begin(IBarometer* baro, IVarioFilter* filter, IVerticalAccel* accel = nullptr)`로 선택적 주입. 현재는 `nullptr` 전달 → 추후 IMU 드라이버 + 자세 추정(Madgwick/Mahony) 모듈만 연결하면 `Variometer`와 필터 코드는 그대로 동작.
* **[VarioFilter.h](file:///d:/Work/Private/Cube/M3/base/include/abstract/VarioFilter.h)**:
  ```cpp
  struct IVarioFilter
  {
      // altitude [m], va [m/s^2], dt [s], hasAccel (true: IMU 유효)
      virtual void update(float altitude, float va, float dt, bool hasAccel,
                          float* altitudeFiltered, float* vv) = 0;
      virtual void reset(float altitude) = 0;
  };
  ```

### 2-2. 통합 칼만 필터: `VarioFilter_UnifiedKF` (신규, SI 단위)
* **[NEW] `base/lib/vario/VarioFilter_UnifiedKF.h` / `.cpp`**
* 상태 벡터: $x = [z,\; v,\; b_a]^T$ (단위: `m`, `m/s`, `m/s²`).
* **공통 개선 사항**:
  * **정확한 운동학 예측**: $z \leftarrow z + v\Delta t + \frac{1}{2}a\Delta t^2$, $v \leftarrow v + a\Delta t$ (기존 `KF3`의 $\frac{1}{2}$ 누락 버그 해소).
  * **Joseph Form 공분산 업데이트** + 대칭성 강제 + 대각 원소 하한 보호(float32 장시간 안정성).
  * **Innovation Gate (이상치/돌풍 스파이크 억제)**: 정규화 혁신값 $|y| / \sqrt{S}$가 임계치를 초과하는 단발성 압력 스파이크에 대해 Huber-style 측정 분산 확대($R_{\text{eff}}$ 증가) 적용.
* **모드 1 — Baro-only (`hasAccel == false`, 현재 하드웨어)**:
  * 상태 $[z, v]$만 활성화하는 **2-state Adaptive Constant Velocity KF**로 동작 ($b_a = 0$, $P_{\cdot a} = 0$).
  * **Adaptive Process Noise ($Q$)**:
    * 혁신값 $y = z_{\text{meas}} - \hat{z}$의 단기 지수이동평균(또는 NIS $\gamma = y^2 / S$의 평활값 $\bar{\gamma}$)을 모니터링.
    * 정지/등속 시: $\sigma_a^2 = \sigma_{a,\text{base}}^2$ (낮은 값 → 정숙, false beep 방지).
    * 열기류 진입/이탈 시: $\bar{\gamma}$가 임계치를 넘으면 $\sigma_a^2$를 동적으로 증폭(최대 $\sigma_{a,\text{max}}^2$ 클램핑) → 칼만 게인을 빠르게 올려 반응 지연 최소화.
  * *(시뮬레이션 비교군으로 3-state Singer 감쇠 가속도 모델도 함께 검증하여 Baro-only 최적 모델 최종 선택)*
* **모드 2 — Baro + IMU (`hasAccel == true`, 향후 확장)**:
  * 전체 3-state $[z, v, b_a]$ 활성화 (수정된 `HarInAir KF3` + `dt` 비례 바이어스 랜덤워크 $Q_{bb} = \sigma_b^2 \Delta t$).
  * 가속도 입력 $a = v_a - b_a$로 예측하여 지연 시간을 ~0.1~0.2초 수준으로 단축하고, 기압 고도로 $b_a$ 드리프트를 지속 보정.
* **기존 필터 버그 수정 및 설정 정리**:
  * [VarioFilter_HarInAirKF3.cpp](file:///d:/Work/Private/Cube/M3/base/lib/vario/VarioFilter_HarInAirKF3.cpp): 상태 예측 `0.5f * accel * dt * dt` 수정, `#include <Arduino.h>` 소문자 수정, 실측 `dt` 반영.
  * [VarioFilter_HarInAirKF4d.cpp](file:///d:/Work/Private/Cube/M3/base/lib/vario/VarioFilter_HarInAirKF4d.cpp): `Pvv*dt2div2` → `Pvv*dt2` 오타 수정, `!isfinite(sdetinv)` 체크 보완.
  * [VarioFilter_HarInAirKF2.cpp](file:///d:/Work/Private/Cube/M3/base/lib/vario/VarioFilter_HarInAirKF2.cpp): `#include <Arduino.h>` 수정, 실측 `dt` 반영.
  * [config.h](file:///d:/Work/Private/Cube/M3/base/include/config.h) & [main.cpp](file:///d:/Work/Private/Cube/M3/base/src/main.cpp): 모든 필터 파라미터를 SI 단위로 [config.h](file:///d:/Work/Private/Cube/M3/base/include/config.h)에 중앙화하고 `USE_KALMAN_FILTER`로 선택 가능하게 구성.

---

## 3단계: 시뮬레이션 검증 및 파라미터 튜닝 계획

### 시뮬레이션 스크립트 구성
* 순수 Python 3.11 스크립트(`tools/vario_sim/simulate.py` 또는 scratch)로 C++ 필터와 동일한 수식을 구현하고 SVG 비교 그래프 및 지표 테이블을 생성.

### 테스트 시나리오 (5종)
| 시나리오 | 조건 | 핵심 평가 지표 |
|---|---|---|
| **1. 지상 정지 (Static)** | $v = 0$ (60s), BMP280 노이즈 | RMS 오차, 최대 피크, False Beep 횟수 (`vel > 0.2 m/s`) |
| **2. 열기류 진입/이탈 (Thermal)** | `-1.2 -> +2.5 -> -1.5 m/s` 램프/스텝 | 50%/90% 도달 지연(초), 오버슈트(%), 정착 시간 |
| **3. 약한 열기류 + 난기류** | `0 -> +0.5 m/s` 및 `±1.5 m/s` 정현파 | 감지 지연, 전체 RMSE |
| **4. 칩 온도 드리프트 + 돌풍 스파이크** | +2°C / 20s 발열 + ±1.5 m 순간 스파이크 | 드리프트 오차, 스파이크 시 속도 튐(m/s) |
| **5. IMU 퓨전 (확장 검증)** | BMP280 + 가속도계(바이어스 0.3 m/s² + 노이즈) | 바이어스 수렴 시간, 열기류 지연(<0.2s 목표), RMSE |

### 비교 대상 및 튜닝 절차
1. **비교 모델**:
   * `Current (Baseline)`: 현재 펌웨어 그대로 (BMP280 IIR `X16` + 43.7ms/40ms 중복 샘플 + 온도 포함 고도식 + 버그 `KF3`)
   * `BMP280 최적화 + Fixed KF3 (Baro-only)`
   * `BMP280 최적화 + 2-State KF (Fixed Q)`
   * `BMP280 최적화 + 2-State Adaptive KF (Baro-only)`
   * `BMP280 최적화 + 3-State Singer KF (Baro-only)`
   * `UnifiedKF (Baro + IMU 퓨전 모드)`
2. **파라미터 튜닝**:
   * 제약 조건: **정지 상태 99.9% 피크 < 0.15 m/s (비퍼 상승 임계치 `0.2 m/s` 미만, 오경보 0회)**.
   * 목적 함수: 위 제약 하에서 **열기류 진입 50%/90% 도달 지연 최소화 + 오버슈트 < 10%**.
   * 도출된 최적 파라미터를 `config.h`에 반영 후 최종 코드 점검.

---

## 진행 순서 제안
1. **먼저 시뮬레이터를 작성·실행**하여 BMP280 설정(`X8 @ 33Hz` vs `X16 @ 20Hz`)과 필터 후보군(`Adaptive 2-State` vs `Singer 3-State` vs `Fixed KF3` + `IMU 3-State`)의 성능을 비교하고 최적 파라미터를 확정합니다.
2. 확정된 설계와 파라미터로 **`M3/base` 펌웨어 코드(1단계 + 2단계)를 구현**합니다.
3. 구현된 C++ 수식이 시뮬레이션과 일치하는지 최종 검증합니다.
