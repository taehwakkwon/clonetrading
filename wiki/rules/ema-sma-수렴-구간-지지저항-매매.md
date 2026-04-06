---
action: '상승 추세에서 수렴 구간 지지 확인 시 롱, 하락 추세에서 수렴 구간 저항 확인 시 숏. EMA-SMA 간격이 벌어지는 구간은 눌림으로
  판단하여 진입 대기. SL: 수렴 구간 이탈 시(지지면 아래, 저항이면 위) ±1.5%'
condition: 'EMA와 SMA(같은 기간, 예: 25일)가 수렴하여 겹치는 구간 형성 + 해당 구간이 가격의 지지(상승 추세) 또는 저항(하락
  추세)으로 작용 + 캔들이 수렴 구간에 도달'
confidence: 0.5
created: '2026-04-05'
direction: long
entry_zone: EMA와 SMA가 수렴하여 겹치는 가격대
hit_count: 0
last_verified: null
market:
- crypto
max_leverage: 3
miss_count: 0
name: EMA-SMA 수렴 구간 지지저항 매매
sources:
- bulljangdantawang
status: active
stop_loss: 수렴 구간 이탈 -1.5%
take_profit: +3~5% 또는 채널 반대편
---

## 설명
EMA(민감)와 SMA(둔감)가 겹치는 구간은 시장 참여자들의 평균 매수가가 집중된 구간으로 강한 지지/저항 역할. 두 선이 벌어지면 눌림(조정) 구간이므로 추격 진입보다 수렴 구간 도달 대기가 유리

## 출처
- [bulljangdantawang](raw/bulljangdantawang/2025-07-10-22c3d1e0-d90b-81ee-95fc-c8da807e2882.md): EMA(민감)와 SMA(둔감)가 겹치는 구간은 시장 참여자들의 평균 매수가가 집중된 구간으로 강한 지지/저항 역할. 두 선이 벌어지면 눌림(조정) 구간이므로 추격 진입보다 수렴 구

## 검증 이력
| 날짜 | 상황 | 결과 | 성과 |
|------|------|------|------|