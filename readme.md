# macro_in_house

KOSIS / FRED 데이터를 받아 리서치 리포트(엑셀)를 만듭니다.

## 쓰는 법 — 세 단계

| | 무엇을 | 어디서 |
| --- | --- | --- |
| 1 | 원하는 데이터를 적는다 | `series.yaml` |
| 2 | **`1_update_data.py` 를 Run** | 데이터를 받아 `data/*.csv` |
| 3 | **`2_make_report.py` 를 Run** | 리포트를 만들어 `research/*/output/*.xlsx` |

명령어는 없습니다. PyCharm에서 파일을 열고 Run(Ctrl+Shift+F10) 하면 됩니다.
매달 하는 일은 2단계와 3단계, 두 번의 Run뿐입니다.

## 1단계 — series.yaml

계열 하나당 항목 하나. 이름이 곧 CSV 파일 이름이 됩니다.

```yaml
kr_total_production_index:
  kosis:
    wide: true
    url: "https://kosis.kr/openapi/Param/statisticsParameterData.do?...&apiKey=KOSIS_API_KEY&..."
```

- **KOSIS**: 생성된 URL을 그대로 붙여넣습니다. `apiKey` 값은 `KOSIS_API_KEY`
  로 바꿔둡니다(실제 키는 `.env` 에서 오고 URL 안의 값은 무시됩니다).
- **FRED**: `fred: {id: UNRATE, start: "2000-01-01"}`
- **날짜는 건드리지 않습니다.** URL 안의 `startPrdDe`/`endPrdDe` 는 무시되고
  항상 이번 달까지 자동 요청됩니다. 1월이 돼도 그대로 돕니다.
- `wide: true` — 한 달에 여러 항목이 있는 표(품목별 등). 빠뜨리면 1단계가
  "중복 날짜가 합쳐졌다"고 경고합니다. 그러면 켜고 다시 Run.
- 분기/연간 표(`prdSe=Q`/`Y`)만 예외로 URL의 날짜를 그대로 씁니다.

**키가 없는 출처는 건너뜁니다.** `.env` 에 `FRED_API_KEY` 가 없으면 FRED 계열만
조용히 빠지고 KOSIS 계열은 정상적으로 받습니다. series.yaml 에서 지울 필요
없습니다 — 키를 넣으면 다음 Run 부터 받습니다. 2단계는 어느 계열이 왜
빠졌는지 알려줍니다. 한 계열이 실패해도 나머지는 계속 받습니다.

## 산출물

리서치 하나당 엑셀 파일 하나. `research/<이름>/output/ip_report_YYYYMM.xlsx`

**숫자를 박아 넣지 않습니다.** 값이 든 칸은 원자료 두 군데뿐이고, 전년비, 회귀,
전망, 구간, 격차는 전부 엑셀 수식입니다. 설정 시트의 신뢰수준이나 편향창을 바꾸면
표가 즉시 다시 계산됩니다. 어느 칸이든 F2 를 누르면 그 숫자의 근거가 보이고,
수식 탭의 '참조되는 셀 추적'으로 원자료까지 거슬러 올라갈 수 있습니다.

| 시트 | 내용 |
| --- | --- |
| 리포트 | 품목 전년비 + 전산업 실적/전망, 요약과 코멘트 칸 (전부 참조) |
| 설정 | **노란 칸**: 신뢰수준, 편향창. 여기만 고치면 됩니다 |
| 데이터 | 계산 엔진. 전년비 → 회귀예측 → 잔차 → 편향보정 → 전망 → 구간 |
| 회귀 | SLOPE / INTERCEPT / RSQ / STEYX / DEVSQ — 엑셀이 직접 회귀 |
| 품목_전년비 / 품목지수 | 원자료를 참조해 계산 |
| 원자료_수출물량 | **값**: 수출물량지수 201개 품목. 평균의 근거 |
| 전망기록 | 전망은 기록된 그대로(봉인), 오차와 적중만 수식 |
| 검증 / 검증_월별 | 사전검증. 요약 통계는 수식 |

값이 든 칸은 `원자료_수출물량` 전체와 `데이터!B열`(전산업지수) 둘뿐입니다.
구버전 호환을 위해 2010년 이후 함수(`NORM.S.INV` 등)는 쓰지 않습니다.

같은 달 파일이 이미 있으면 덮어쓰지 않고 `_2`, `_3` 을 붙입니다. 엑셀에
직접 적어둔 요약과 코멘트가 날아가지 않습니다.

## 구조

```
series.yaml          <- 1단계: 받을 데이터
1_update_data.py     <- 2단계: Run
2_make_report.py     <- 3단계: Run
pull.py              최근 24개월 갱신 + 병합
backfill.py          전체 이력 (처음 받을 때 자동 호출)
macro_data/          공용 데이터 계층: fred, kosis, merge, merge_wide
data/                계열당 CSV 하나 (git 제외)
data/_changes/       수정된 값의 기록
research/<이름>/      리서치 하나 — config.py + build_table.py
```

## 리서치를 새로 만들 때

`research/` 아래에 폴더를 만들고 `config.py` 와 `build_table.py` 를 넣으면
3단계에서 자동으로 찾습니다. 기존 폴더를 복사해서 시작하되,
**복사한 `output/` 폴더는 지우세요** — 남의 전망기록이 섞입니다.

데이터를 받는 부분(`macro_data/`)은 모든 리서치가 함께 씁니다. KOSIS의 버릇은
누구에게나 같으니 한 번만 고치면 됩니다. 반대로 분석 로직은 리서치마다
다르므로 공유하지 않습니다 — 복사해서 각자 바꾸는 편이 낫습니다.
공용으로 뺄지는 세 번째 리서치를 쓸 때, 세 번 다 똑같이 복사한 것만.

## 준비

```
pip install -r requirements.txt
```

`.env.example` 을 `.env` 로 복사하고 가진 키만 채우면 됩니다
(`KOSIS_API_KEY`, `FRED_API_KEY`). 빈 칸으로 두면 그 출처만 건너뜁니다.
콘솔 출력은 ASCII로 유지하세요
(한국어 윈도우 콘솔은 cp949라 비ASCII 문자에서 죽습니다).
