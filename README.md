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
| Frontend | Expo (React Native) 앱, 공개 대시보드 (HTML) |
| Backend | FastAPI |
| AI Framework | LangGraph |
| Database | PostgreSQL , Redis |
| Cloud/Infra | Oracle Cloud (Docker Compose), GitHub Actions + GHCR |
| Architecture | Docker , Nginx |

### 기타

- **LLM :** Gemini Flash (추후 변경 예정)
- **데이터 소스 :** FinanceDataReader , yfinance
- **외부 API :** NAVER API , DART API
- **라이브러리 :** TA-Lib , backtrader, PyTorch

<sub><sup> sublumen #1 </sub></sup>