# Stock-olm 앱 (Expo)

로드맵 1단계 앱입니다. 홈(자동매매 상태·긴급 정지), 신호함, 전략, 분석 네 화면이 있고,
장 마감 뒤 서버(worker)가 낸 매수·매도 신호를 푸시 알림으로 받습니다. 주문 기능은 아직 없습니다.

## 실행

```bash
cd mobile
npm install
echo "EXPO_PUBLIC_API_URL=http://<내 PC IP>:8000" > .env.local   # 서버 주소
npx expo start
```

- 기본 서버 주소는 `app.json`의 `expo.extra.apiUrl`입니다.
- 로그인 계정은 서버 `backend/.env`의 `ADMIN_EMAIL` / `ADMIN_PASSWORD_HASH`입니다.
- 웹(`w` 키)으로 화면을 볼 때는 서버 `CORS_ORIGINS`에 `http://localhost:8081`을 넣어 주세요.

## 푸시 알림 준비 (처음 한 번)

푸시는 Expo Go가 아니라 개발 빌드에서 받습니다.

```bash
npx eas-cli@latest login
npx eas-cli@latest init                 # app.json에 EAS projectId가 들어감
npx eas-cli@latest build --profile development --platform android   # 또는 ios
```

- Android: Firebase 프로젝트를 만들고 FCM v1 서비스 계정 키를 EAS에 올립니다 (`eas credentials`).
- iOS: Apple 개발자 계정이 필요하고, EAS가 푸시 키를 만들어 줍니다.

앱에 로그인하면 기기가 자동으로 등록되고, 홈의 "테스트 알림 보내기"로 확인할 수 있습니다.

## 확인

```bash
npm run typecheck
npx eslint .
```
