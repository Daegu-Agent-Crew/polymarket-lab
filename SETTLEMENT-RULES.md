# Settlement Rules v2.1 - CLE3-1 / CLE2-33 #174

상태: **승인·적용 완료** (2026-12-08 09:17 회장님 승인, 커밋 8379d23)
이전 판(2026-12-03)의 "Pending chairman approval" 문구는 v2.1에서 정리했다.

## 1. 정산 규칙

### 기본 (양측 베팅이 있는 경우)
적중측이 미적중측 원금을 자기 원금 비율로 나눠 갖는다(pari-mutuel).
지급액 = 원금 + (미적중 풀 × 원금 / 적중 원금 합). 보조금 없음.

### 단독 적중 (적중측만 있고 미적중측 원금 = 0)
- 지급액 = 원금 × 1.2, 순익 = 원금 × 0.2
- 1.2배의 +0.2배는 **house points reserve에서만** 지출한다.
- reserve가 부족하면 정산을 실패시킨다. 포인트를 찍어내거나 규칙을 조용히 낮추지 않는다.
- 구현: `scripts/simulate_settlement.py --policy solo-floor-v1 --house-reserve <p>`
  (0.01p 단위, 최대잔여 배분, 동률은 bet id 순 — 결정적)

### 적중측이 없는 경우
원금 전액 소멸(burn). 배분 없음.

### 베팅이 없는 시장
지급·소멸 없음.

### 소급 적용
M2(daeguru2 No 30p 단독 적중): legacy 지급 30p/순익 0p → v2 지급 36p/순익 +6p.
2026-12-08 회장님 승인으로 소급 적용했고, house 보조 6p를 지출로 기록했다.

## 2. 원장 필드 계약 (leaderboard.json)

`won`은 **순익**이지 지급총액이 아니다. 지급총액은 `grossPayout`에 따로 적는다.
(2026-12-08 소급 적용 때 지급총액 36을 `won`에 넣어 `net ≠ won - lost`가 된 오류를 v2.1에서 바로잡았다.)

| 필드 | 의미 |
|---|---|
| `staked` | 정산 완료 시장에 건 포인트 합(원금 포함) |
| `grossPayout` | 적중 베팅 지급액 합(원금 포함) |
| `won` | 적중 베팅 순익 합 = `grossPayout` - 적중 원금 |
| `lost` | 미적중으로 소멸한 원금 합 |
| `net` | `won - lost` |
| `bets` / `hits` | 정산 완료 베팅 수 / 적중 수 |
| `openStakes` | 진행 중 시장에 건 포인트(순위·손익 미반영) |
| `houseSubsidySpent` | house reserve에서 지출한 보조금 누계 |

시장별 `history[]` 항목에는 `staked` / `grossPayout` / `subsidy` / `burned`를,
베팅별로는 `payout`(지급액, 원금 포함)과 `result`(hit/miss)를 기록한다.
`markets.json`의 resolved 시장에는 적용 규칙(`rule`: `legacy` | `v2`)을 고정한다.

## 3. 불변식

1. 시장별: `grossPayout + burned = staked + subsidy`
2. 전체: `Σ net = houseSubsidySpent - burned`
3. 순위 집계는 정산 완료 시장만. 진행 중 베팅은 `openStakes`로만 표시.
4. 같은 정산을 두 번 돌려도 잔액이 변하지 않아야 한다(멱등).

## 4. 검증

```
python scripts/verify_ledger.py          # 원장 재계산 대조, 불일치 시 exit 1
python -m unittest discover -s tests -v  # 정산 엔진 + 수집기 + 원장 테스트
```

## 5. 남은 외부 의존

- 정산 크론 `dg1-predict-market-settle`은 이 리포 밖에 있다. 위 필드 계약(`staked`/`grossPayout`/`won`/`lost`/`net`/`openStakes`)으로 쓰도록 맞춰야 한다. 맞추기 전에는 대시보드가 `won`을 순익으로 표시하므로, 크론이 지급총액을 `won`에 넣으면 화면이 다시 어긋난다.
- house reserve의 초기 잔액·잔여량은 아직 원장에 없다(지출 누계만 기록).

---
agent:daeguru2 · v2.1 2026-12-11
