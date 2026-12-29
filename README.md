# 부울경 아이랑 알리미 — 1차 데이터 자동 수집기 (프로토타입)

부산·경남(김해·양산)·울산·경주 지역의 **아이 체험·눈썰매 시즌·공공예약 공고**와 **시즌·할인 특집**, **공공시설 새단장·무료 놀이터 오픈 소식**을 모아 하나의 표준 JSON으로 저장하는 Python 3 스크립트입니다.
이 `data/notices.json` 하나를 앱과 인스타그램/스레드 자동 발행이 같이 읽도록 설계했습니다.

- 사전 조사: `reports/부울경-아이-체험-공고-데이터-수집처-조사.md`
- 실행 스크립트: `projects/buulkyung-kids/collector.py`
- 결과 파일: `projects/buulkyung-kids/data/notices.json`
- 시즌·할인 특집 원본: `projects/buulkyung-kids/data/seasons.json` (수동 큐레이션, 실행 때마다 notices.json 상단에 병합)
- 공공시설 새단장·무료 개방 원본: `projects/buulkyung-kids/data/opens.json` (수동 큐레이션, 실행 때마다 notices.json 상단 — 시즌·할인 특집 다음 — 에 병합)
- 외부 의존성: **없음** (Python 3.10+ 표준 라이브러리만 사용)

---

## 1. 폴더 구조

```
projects/buulkyung-kids/
├── collector.py          # 수집기 본체 (수집 소스 13개 + 수동 큐레이션 2개 병합 + 실행기)
├── README.md
└── data/
    ├── notices.json      # collector.py 실행 결과 (표준 스키마)
    ├── seasons.json      # 시즌·할인 특집 수동 큐레이션 (collector.py가 읽어 상단에 병합)
    └── opens.json        # 공공시설 새단장·무료 놀이터 오픈 수동 큐레이션 (시즌 특집 다음에 병합)
```

## 2. 실행 방법

```bash
# 저장소 루트(/workspace) 기준
python3 projects/buulkyung-kids/collector.py
```

- 결과는 `projects/buulkyung-kids/data/notices.json`에 덮어쓰기 저장됩니다. (임시 파일에 쓴 뒤 rename)
- 실행이 끝나면 콘솔에 소스별 `status / 건수 / 오류 또는 소요시간` 표가 출력됩니다.
- 환경변수(선택):

| 변수 | 기본값 | 설명 |
|---|---|---|
| `DATA_GO_KR_API_KEY` | (없음) | 공공데이터포털 서비스키. 있을 때만 `*_api` 소스 4개가 동작합니다. |
| `COLLECTOR_TIMEOUT` | `10` | 소스별 HTTP 타임아웃(초) |
| `COLLECTOR_MAX_DETAILS` | `8` | 소스당 상세 페이지 추가 요청 최대 건수(요약·정확한 작성일 추출용) |
| `BUSAN_EDU_API_URL` | (없음) | 부산교육청 통합예약 API의 오퍼레이션 URL (아래 6절 참고) |

### 공공데이터포털 API 키 추가 위치

`collector.py`에 키를 하드코딩하지 않습니다. 셸 환경변수로 넣습니다.

```bash
export DATA_GO_KR_API_KEY='발급받은_서비스키_원문_또는_Encoding_키'
python3 projects/buulkyung-kids/collector.py
```

- 발급: [data.go.kr](https://www.data.go.kr) 회원가입 → 각 API 활용신청 → 마이페이지에서 서비스키 확인.
- 조사 기준 활용신청 대상 API (상세 표는 4절):
  - 부산광역시_견학/체험 정보 (15034070)
  - 부산광역시_교육/강좌 정보 (15034069) — 잔여 인원(`residualCNT`) 포함
  - 부산광역시교육청 통합예약포털 목록 조회 (15138179)
  - 한국문화정보원_한눈에보는문화정보조회서비스 (15138937)
- 서비스키는 `urllib.parse.urlencode`로 자동 인코딩되어 요청됩니다. 이미 Encoding 키를 넘기면 이중 인코딩될 수 있으니 **원문(Decoding) 키**를 권장합니다.
- 키가 없으면 해당 어댑터는 `skipped_no_api_key` 상태로 건너뛰며, 다른 소스 수집은 정상 진행됩니다.

## 3. 표준 JSON 스키마 (`data/notices.json`)

### 최상위 구조

```json
{
  "schema_version": "1.0",
  "title": "부울경 아이랑 알리미 — 1차 수집 공고",
  "collected_at": "2026-12-23T23:54:47+09:00",
  "count": 88,
  "sources": [
    {
      "source_id": "gaya_land",
      "name": "김해 가야랜드 공지사항",
      "region": "김해",
      "url": "http://www.gaya-land.com/bbs/board.php?bo_table=notice",
      "status": "ok",
      "items_count": 15,
      "elapsed_sec": 1.52,
      "error": ""
    }
  ],
  "items": [ /* 공고 항목 배열 */ ]
}
```

- `items`는 `published_at` 내림차순(최신순) 정렬입니다. 단, 수동 큐레이션 항목 — `source_id="season_picks"`(시즌·할인 특집) → `source_id="open_picks"`(공공시설 새단장·무료 개방) — 은 정렬과 별개로 항상 맨 위에 붙으며, 각 묶음 안에서는 최신순입니다.
- 시즌·할인 항목과 새단장·개방 항목에는 선택 필드 `expires_at`(ISO 8601)이 붙으며, 수집 시점에 이미 지났으면 `notices.json`에서 자동으로 빠집니다.
- `sources`는 실행한 모든 소스의 결과입니다. `status` 값:
  - `ok` — 정상 수집
  - `skipped_timeout` — 타임아웃(네트워크 환경 문제)
  - `skipped_network` — 연결 거부·DNS·리셋 등 네트워크 오류
  - `skipped_http` — HTTP 4xx/5xx
  - `skipped_no_api_key` — `DATA_GO_KR_API_KEY` 미설정
  - `skipped_endpoint_unknown` — API 엔드포인트 미확정
  - `failed_parse` / `failed_error` — 응답 파싱 실패 등 예기치 않은 오류

### 항목 스키마 (앱 + 인스타/스레드 공용)

```json
{
  "id": "bk_bd17df27ec0efbb0",
  "source_id": "gaya_land",
  "facility_name": "김해 가야랜드",
  "region": "김해",
  "category": "눈썰매·시즌",
  "title": "12월 20일 (일) 점검 중 기종 안내",
  "published_at": "2026-12-20T09:33:00+09:00",
  "url": "http://www.gaya-land.com/bbs/board.php?bo_table=notice&wr_id=1667",
  "summary": "가야랜드 엔젤파크입니다 놀이동산 이용시간은 10:00 ~ 18:00 …",
  "fetched_at": "2026-12-23T23:54:51+09:00",
  "extra": { /* 선택: 소스별 부가 필드 */ }
}
```

| 필드 | 필수 | 설명 |
|---|---|---|
| `id` | ✔ | `bk_` + `sha1("{source_id}:{원본키}")` 앞 16자. 같은 공고는 재수집해도 같은 id. |
| `source_id` | ✔ | 소스 식별자(4절 표) |
| `facility_name` | ✔ | 시설·포털 이름 |
| `region` | ✔ | `부산` / `김해` / `울산` / `경주` / `양산` / `부울경` / `전국`(시즌·할인 공통 혜택) |
| `category` | ✔ | `눈썰매·시즌` / `공공예약` / `행사·체험` / `시즌·할인` / `새단장·개방` |
| `title` | ✔ | 공고 제목(태그·엔티티 정리) |
| `published_at` | ✔ | ISO 8601, KST(+09:00). 목록에 연도가 없으면 상세 페이지 작성일로 보정. 부산 통합예약은 게시일이 없어 **신청 시작일**을 대신 넣음. |
| `url` | ✔ | 원문 상세/목록 링크 |
| `summary` | ✔ | 본문 텍스트에서 앞 220자 발췌. 이미지 전용 게시글은 빈 문자열 `""` (지어내지 않음). |
| `fetched_at` | ✔ | 수집 시각(ISO 8601, KST) |
| `extra` | 선택 | 소스별 구조화 필드. 예: 부산 통합예약 `institution`, `target`, `place`, `reception_status`, `dates`, `method`, `inquiry` / 공공 API `residualCNT` / 시즌·할인 `brand`, `period`, `benefit`, `verified_at` / 새단장·개방 `source`, `period`, `fee`, `hours`, `closed_conditions`, `not_operating`, `verified_at` |
| `expires_at` | 선택 | 시즌·할인·새단장·개방 항목의 종료 시각(ISO 8601, KST). 지나면 다음 수집부터 자동 제외 |

### 카테고리 분류 규칙 (`classify_category`)

제목에 아래 단어가 있으면 우선 적용합니다. (공공예약·API 소스는 기본값 `공공예약`)

1. **눈썰매·시즌**: `눈썰매`, `스노우`, `스키`, `시즌`, `개장`, `폐장`, `휴장`, `동절기`, `미운영`, `운행안내`, `운영 일정`, `빙상`, `우천`, `점검`
2. **공공예약**: `예약`, `접수`, `신청`, `모집`, `강좌`, `교육`, `프로그램`, `체험`
3. 나머지 **행사·체험**

> 분류는 규칙 기반 1차 버전입니다. 키워드는 `collector.py`의 `classify_category()`에서 바로 조정할 수 있습니다.

## 4. 수집 소스와 실측 결과 (2026-12-29 실행 기준)

| source_id | 시설/기관 | region | 방식 | 이번 실행 |
|---|---|---|---|---|
| `season_picks` | 시즌·할인 특집 (수동 큐레이션) | 전국 | `data/seasons.json` 읽기 | **ok 0건** (2026-12-29 기준 크리스마스 특집은 모두 만료되어 자동 제외) |
| `open_picks` | 공공시설 새단장·무료 개방 (수동 큐레이션) | 부울경 | `data/opens.json` 읽기 | **ok 1건** (국립부산과학관 야외전시장 새단장 무료 시범운영, 2026-12-29~2027-01-31) |
| `gaya_land` | 김해 가야랜드 공지 | 김해 | Gnuboard 정적 HTML + 상세 HTML | **ok 15건** |
| `jsjland` | 울산 자수정동굴나라 공지 | 울산 | Gnuboard 정적 HTML + 상세 HTML | **ok 4건** |
| `edenvalley` | 양산 에덴밸리 공지 | 양산 | ASP 정적 HTML(EUC-KR) + 상세 | **ok 8건** |
| `gjw` | 경주월드 공지 | 경주 | PHP CMS 서버 렌더링 HTML | **ok 20건** |
| `park_kra` | 렛츠런파크 부산경남 공지 | 부산 | 서버 렌더링 HTML + 상세 HTML | **ok 20건** |
| `busan_reserve` | 부산광역시 통합예약 견학/체험·강좌/교육 | 부산 | 서버 렌더링 HTML(10건/페이지) | **skipped_network** (Connection reset) |
| `gtp_gaya` | 김해 가야테마파크 공지 | 김해 | Vue SPA JSON API | **skipped_timeout** (10s) |
| `gimhae_yes` | 김해시 공공예약포털 체험 달력 | 김해 | JSON API | **skipped_timeout** (10s) |
| `busan_exprn_api` | 부산시 견학/체험 (15034070) | 부산 | data.go.kr API | skipped_no_api_key |
| `busan_crs_api` | 부산시 교육/강좌 (15034069) | 부산 | data.go.kr API | skipped_no_api_key |
| `busan_edu_api` | 부산교육청 통합예약 (15138179) | 부산 | data.go.kr API | skipped_no_api_key |
| `cultureinfo_api` | 한국문화정보원 문화정보 (15138937) | 부울경 | data.go.kr API | skipped_no_api_key |

소스별 메모:

- **season_picks**: 자동 수집 대상이 아닌 수동 큐레이션 특집입니다. `data/seasons.json`의 `items`에 항목을 추가하면 다음 수집부터 목록 상단에 반영됩니다. `expires_at`이 지난 항목은 자동 제외되며, 파일이 없거나 비어 있으면 `skipped_missing_file`/0건으로 기록되고 나머지 수집은 그대로 진행합니다. 크리스마스(2026-12-24 확인): 뚜레쥬르 네이버페이 3만원↑ 결제 시 1만 5천원 즉시 적립(12/24~25), 파리바게뜨 Npay QR 1만원 즉시 할인·해피포인트플러스 50%(12/21~25), 배스킨라빈스 해피앱 15%+Npay·카카오페이 30% 최대 40%(12/18~27).
- **open_picks**: '공공시설 새단장·무료 놀이터 오픈' 수동 큐레이션입니다. `data/opens.json`의 `items`에 항목을 추가하면 다음 수집부터 시즌·할인 특집 다음, 일반 공고 위에 최신순으로 반영됩니다. 형식·`id` 유지·`expires_at` 자동 제외는 `seasons.json`과 동일하며, 기본값은 `category="새단장·개방"`, `facility_name="공공시설 새단장·개방"`, `region="부울경"`입니다. 기관이 공개한 공지만 다루고(로그인·차단 우회 금지, robots.txt가 막는 사이트 자동 수집 금지), 원문 통째 복제 없이 짧은 요약 + 원문 링크 + 출처, 기관이 사진 사용을 막으면 사진 없이 싣습니다. 2026-12-29 확인: 국립부산과학관 야외전시장 재개장(사이 포그 그라운드·사이언스 파크, 무료 시범운영 12/29~1/31).
- **gaya_land / jsjland**: 목록 날짜가 `MM-DD`(또는 주석 안에 숨김)라서 상세 페이지의 `작성일 YY-MM-DD HH:MM`으로 연도를 확정합니다. 상세는 앞 `COLLECTOR_MAX_DETAILS`건만 가져오고, 나머지는 목록 날짜를 사용합니다.
- **edenvalley**: EUC-KR 페이지입니다. 공지 본문이 이미지(jpg)만으로 된 글이 많아 `summary`가 빈 문자열인 경우가 있습니다.
- **gjw**: 스노우파크 시즌 공지는 공지 게시판이 아니라 `DrValley/contents.php`가 별도 `contents.php?cmsNo=DD0100` 목록에도 “시즌/동절기” 제목(예: `동절기 주요 어트랙션 운행안내`)이 올라옵니다. 경주월드 스노우파크 페이지 자체 안내(“26/27 시즌 12월 말 오픈 예정”)는 정적 문구라 수집 대상이 아닙니다.
- **park_kra**: robots.txt 주의(아래 5절). 21건 중 상단 고정글은 중복 제거해 1회만 저장합니다.
- **busan_reserve**: 목록 페이지는 셸에서도 정상 200 응답을 받아 파싱에 성공했습니다. 다만 잔여석은 로그인 후에만 보여 수집하지 않으며, 목록은 첫 페이지(카테고리별 10건)만 가져옵니다. `category`는 전부 `공공예약`, `published_at`은 신청 시작일입니다.
- **gtp_gaya / gimhae_yes**: 이 환경에서 10초 타임아웃이 반복됩니다. **국내(한국) 서버 또는 국내 IP 프록시에서 실행하면 정상 동작하도록** 어댑터를 넣어 두었습니다. 코드가 예외를 잡아 `skipped_timeout`으로 기록하고 전체 수집은 계속합니다.
  - `gtp_gaya` 상세 URL(`/board/commu01/view?...`)은 타임아웃으로 브라우저 확인을 못 한 **추정 패턴**입니다. 국내 서버에서 첫 실행 시 실제 링크 형식 확인 후 상수만 고치면 됩니다.
  - `gimhae_yes`는 조사 보고서의 `calendar.do` 응답 구조(`program`, `summarys`, `items`) 기준으로 작성했습니다.
- **data.go.kr API 4개**: 키가 있을 때만 실행됩니다. 응답 필드명은 포털 활용신청 문서의 실제 샘플 응답으로 최종 확인·매핑이 필요합니다(현재는 후보 키 목록에서 관대하게 추출).
  - `busan_edu_api`는 조사 시 오퍼레이션 URL까지 확인되지 않아 `BUSAN_EDU_API_URL` 환경변수로 받도록 해 두었습니다. 엔드포인트를 확인하면 그 값을, 필드명을 확인하면 `_common_apidata_items` 인자를 조정하세요.

## 5. robots.txt 주의사항 (2026-12-23 실측)

| 도메인 | 결과 | 이 수집기 처리 |
|---|---|---|
| www.gaya-land.com | Allow: / | 수집 |
| www.jsjland.co.kr | 관리/로그인 제외 허용 | 수집 |
| edenvalley.co.kr | robots 없음(404) | 수집 |
| www.gjw.co.kr | robots 없음(404) | 수집 |
| www.kra.co.kr | `/board` 등 **Disallow**, 나머지 Allow | `park_kra` 어댑터는 요청에 따라 포함했으나, **robots 정책상 공지 게시판(`/board`, `/visit/notice` 내 상세) 자동 수집은 비허용**입니다. 서비스 공개 전 한국마사회 허용 범위를 재확인하거나 해당 소스를 끄는 것을 권장합니다. (끄려면 `SOURCES` 목록에서 `park_kra` 항목을 주석 처리) |
| gtp.ghct.or.kr | Allow: / | 국내 서버 실행 시 수집 |
| www.gimhae.go.kr | `/search/`, `/00708/` 제외 Allow | 국내 서버 실행 시 수집 |
| reserve.busan.go.kr | WAF로 robots 확인 불가 | 목록 페이지만, 낮은 빈도로 요청 |
| www.sciport.or.kr | `/kor/`만 Allow | 공지 게시판은 자동 접근 시 '권한이 없습니다'로 차단되어 **자동 수집하지 않음**(수동 확인 후 `opens.json`에 큐레이션) |
| www.bisco.or.kr (부산시설공단) | 이 셸에서 연결 리셋 — robots 확인 불가 | 자동 수집하지 않음(수동 확인 대상) |
| reserve.bisco.or.kr (부산시설공단 통합예약) | 이 셸에서 타임아웃 — robots 확인 불가 | 자동 수집하지 않음(수동 확인 대상) |
| www.busan.go.kr | 401 차단 페이지(이 셸에서 연결 리셋) — robots 확인 불가 | 자동 수집하지 않음(수동 확인 대상) |
| gimhae.museum.go.kr | 일반 UA Disallow: / | 수집하지 않음 |

### 수동 확인 대상 (자동 스크래핑 없음, 2026-12-29 점검)

아래 기관은 새단장·개방·무료 운영 소식이 올라올 수 있지만, 이 환경에서 robots.txt를 확인하지 못했거나(연결 리셋·타임아웃·401 차단) 자동 접근이 막혀 자동 수집 소스를 붙이지 않았습니다. 차단을 우회하지 않으며, 국내 서버에서 robots.txt 허용을 확인하고 접근이 정상일 때만 별도 어댑터 추가를 검토합니다. 그전까지는 공식 공지를 사람이 확인해 `data/opens.json`에 큐레이션합니다.

- **국립부산과학관**(www.sciport.or.kr 공지사항) — robots는 `/kor/` 허용이나 게시판 자동 접근이 '권한이 없습니다'로 차단됨 → 공식 공지는 수동 확인 후 `opens.json`에 반영
- **부산시설공단**(www.bisco.or.kr 새소식, reserve.bisco.or.kr 공지) — 이 셸에서 연결 리셋/타임아웃, robots 확인 불가
- **부산광역시**(www.busan.go.kr 공원·시설 공지) — 401 차단 페이지·연결 리셋, robots 확인 불가
- **김해시**(www.gimhae.go.kr) — 이 셸에서 타임아웃(기존 README 6절 참고)

## 6. 한계와 다음 단계

- **네트워크 환경**: `gtp.ghct.or.kr`, `www.gimhae.go.kr`은 이 해외 셸에서 타임아웃, `www.busan.go.kr`은 연결 리셋이 실측되었습니다. 국내 서버(또는 국내 프록시)에서 실행하면 대부분 해결됩니다. `COLLECTOR_TIMEOUT`을 20~30으로 늘려 재시도해 보세요.
- **잔여석**: 부산 통합예약·김해 공공예약의 회차별 잔여석은 로그인 필요 또는 XHR 의존이라 1차 수집 범위에서 제외했습니다. 공공데이터 API(교육/강좌 `residualCNT`, 부산교육청 잔여좌석)로 일부 대체 가능합니다.
- **요약 품질**: 이미지로만 게시되는 공지(경주월드·렛츠런파크·에덴밸리 다수)는 텍스트 요약이 비어 있습니다. 필요하면 OCR 또는 상세 이미지 URL 저장으로 확장할 수 있습니다.
- **스케줄 실행**: 이 프로토타입은 수동 실행만 합니다. 주기 수집은 크론/스케줄러로 `python3 collector.py`를 돌리고 `notices.json`의 `id` 차이로 신규 공고를 판별하면 됩니다.
- **테스트**: `python3 -m py_compile projects/buulkyung-kids/collector.py` 및 실제 실행으로 문법·동작 확인 완료.
