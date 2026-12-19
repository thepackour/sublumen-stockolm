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

## 안드로이드 설치와 자동 업데이트

처음 한 번만 APK를 설치하고, 그다음부터는 EAS Update로 자동 업데이트합니다.

```bash
npx eas-cli@latest login
npx eas-cli@latest init               # app.json에 EAS projectId가 들어감
npx eas-cli@latest update:configure   # app.json에 업데이트 주소(updates.url)가 들어감
npx eas-cli@latest build --profile production --platform android
```

빌드가 끝나면 설치 링크(QR)가 나옵니다. 폰에서 열어 APK를 설치하세요
("출처를 알 수 없는 앱 설치"를 한 번 허용해야 합니다).

화면·로직을 고친 뒤에는 다시 빌드할 필요 없이 아래만 실행하면 됩니다.
앱을 다음에 열 때 새 버전을 내려받고, 그다음 실행부터 적용됩니다.

```bash
npx eas-cli@latest update --channel production --message "변경 내용"
```

새 네이티브 라이브러리를 추가하거나 Expo SDK를 올렸을 때만 `eas build`로 다시 빌드해서 설치합니다.
(`runtimeVersion`이 앱 버전을 따르므로, 그때는 `app.json`의 `version`도 올려 주세요.)

## 푸시 알림 준비 (처음 한 번)

푸시는 Expo Go가 아니라 개발 빌드에서 받습니다.

위의 `eas init` 후 빌드한 앱에서 동작합니다.

- Android: Firebase 프로젝트를 만들고 FCM v1 서비스 계정 키를 EAS에 올립니다 (`eas credentials`).
- iOS: Apple 개발자 계정이 필요하고, EAS가 푸시 키를 만들어 줍니다.

앱에 로그인하면 기기가 자동으로 등록되고, 홈의 "테스트 알림 보내기"로 확인할 수 있습니다.

## 확인

```bash
npm run typecheck
npx eslint .
```
