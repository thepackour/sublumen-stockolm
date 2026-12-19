![header](docs/Gemini_Generated_Image_Stockolm.png)

# Stock-olm

Stock-olm 서비스 통합 레포지토리입니다.

[서비스 바로 가기](https://stock-olm.sublumen.xyz)

## 주요 기능

- 종목, 환율, 뉴스, 레포트 상세 검색
- 실시간 차트 데이터 조회
- 전략 비교, 백테스트
- 시황, 종목 분석

## 기술 스택

| 카테고리 | 기술 |
| --- | --- |
| App | Expo (React Native) · Expo Push |
| Frontend (웹) | Streamlit |
| Backend | FastAPI |
| AI Framework | LangGraph |
| Database | PostgreSQL , Redis |
| Cloud/Infra | Oracle Cloud (A1 ARM VM) · GHCR, 기존 AWS (EC2, RDS) |
| Architecture | Docker , Nginx |

## 구성

- `backend`: FastAPI API 서버 (화면 요청만 처리)
- `worker`: 같은 이미지로 `python -m app.worker` 실행. 뉴스 수집, 장 마감 후 신호 계산, 푸시 발송을 맡는 유일한 스케줄러
- `mobile`: Expo 앱 ([mobile/README.md](mobile/README.md))
- 배포: [docs/deploy/oracle-cloud.md](docs/deploy/oracle-cloud.md)

### 기타

- **LLM :** Gemini Flash (추후 변경 예정)
- **데이터 소스 :** FinanceDataReader , yfinance
- **외부 API :** NAVER API , DART API
- **라이브러리 :** TA-Lib , backtrader, PyTorch

<sub><sup> sublumen #1 </sub></sup>