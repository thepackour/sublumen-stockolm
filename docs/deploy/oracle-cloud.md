# Oracle Cloud 배포 가이드 (로드맵 0단계)

Oracle Always Free의 Ampere A1(ARM) VM 한 대에 Docker Compose로
`nginx · backend(API) · worker · postgres · frontend`를 올리는 순서입니다.
GitHub Actions가 `main`에 머지될 때마다 ARM64/AMD64 이미지를 GHCR에 올리고,
VM은 그 이미지를 받아서 실행만 합니다.

## 1. VM 만들기

| 항목 | 값 |
| --- | --- |
| 홈 리전 | 춘천 또는 서울 (가입 후 바꿀 수 없음, 무료 자원은 홈 리전에서만) |
| Shape | `VM.Standard.A1.Flex`, 2 OCPU / 12 GB |
| 이미지 | Ubuntu 24.04 (aarch64) |
| 부트 볼륨 | 100 GB 정도 (무료 합산 200 GB) |
| 보안 목록(Ingress) | TCP 22(내 IP만), 80, 443 |

5432(Postgres)는 열지 않습니다. compose도 `127.0.0.1`에만 묶어 두었습니다.
Ubuntu 이미지는 iptables에도 막혀 있으니 VM 안에서 80/443을 열어 줍니다.

```bash
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

> 유휴 회수: 7일 동안 CPU·네트워크·메모리 사용률이 모두 낮으면 Always Free 인스턴스가
> 회수될 수 있습니다. 실전 자동매매(4단계) 전에는 계정을 종량제(PAYG)로 바꾸고
> 예산 알림을 걸어 두는 것을 권합니다.

## 2. Docker 설치와 코드 받기

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker

sudo mkdir -p /opt/stockolm && sudo chown $USER /opt/stockolm
git clone https://github.com/thepackour/sublumen-stockolm /opt/stockolm
cd /opt/stockolm
```

저장소가 비공개라 GHCR 이미지도 비공개입니다. GitHub에서 `read:packages` 권한만 있는
토큰(classic PAT)을 만들어 로그인합니다.

```bash
echo <토큰> | docker login ghcr.io -u thepackour --password-stdin
```

## 3. 설정 파일

```bash
cp .env.example .env                  # POSTGRES_*, SERVER_NAME, IMAGE_TAG
cp backend/.env.example backend/.env  # API 키, JWT_SECRET, ADMIN_*
cp frontend/.env.example frontend/.env 2>/dev/null || echo "BACKEND_URL=http://backend:8000" > frontend/.env
```

`backend/.env`에서 꼭 채울 값:

- `DB_URL`: `.env`의 `POSTGRES_*`와 맞춥니다.
- `JWT_SECRET`: `openssl rand -hex 32`
- `ADMIN_EMAIL`, `ADMIN_PASSWORD_HASH`: 해시는 아래 명령으로 만들고 작은따옴표로 감쌉니다.

```bash
docker compose run --rm --no-deps backend python -m app.scripts.hash_password
# 선택: 2단계 인증(구글 OTP 등)
docker compose run --rm --no-deps backend python -m app.scripts.new_totp_secret me@example.com
```

## 4. HTTPS 인증서 (처음 한 번)

도메인의 A 레코드를 VM 공인 IP로 바꾼 뒤, nginx를 띄우기 전에 인증서를 받습니다.

```bash
sudo apt-get install -y certbot
sudo mkdir -p /var/www/certbot
sudo certbot certonly --standalone -d stock-olm.sublumen.xyz
```

갱신은 nginx가 떠 있는 상태에서 webroot 방식으로 합니다.

```bash
# /etc/cron.d/certbot-stockolm
0 4 * * 1 root certbot renew --webroot -w /var/www/certbot --quiet && docker exec nginx nginx -s reload
```

## 5. 실행

```bash
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.oracle.yml"
$COMPOSE pull
$COMPOSE up -d
$COMPOSE ps
curl -s https://stock-olm.sublumen.xyz/api/v1/auth/me   # 401이 나오면 정상(로그인 필요)
```

업데이트는 `main` 머지 후 Actions가 끝나면 같은 `pull && up -d`를 다시 실행합니다.
특정 버전으로 되돌리려면 `.env`의 `IMAGE_TAG`를 커밋 SHA로 바꿉니다.

## 6. 백업

```bash
sudo snap install oci-cli --classic   # 또는 공식 설치 스크립트
oci setup config
oci os bucket create --name stockolm-backups --compartment-id <compartment OCID>
crontab -e
# 15 3 * * * /opt/stockolm/scripts/backup_postgres.sh >> /var/log/stockolm-backup.log 2>&1
```

## 7. AWS에서 데이터 옮기기 (선택)

```bash
# AWS 쪽
pg_dump "$OLD_DB_URL" --no-owner | gzip > stockolm.sql.gz
# Oracle VM 쪽
gunzip -c stockolm.sql.gz | docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

## 8. 관문 확인 (0단계 → 1단계)

- [ ] 기존 기능(종목 검색, 차트, 뉴스, 백테스트, AI 채팅)이 Oracle 주소에서 그대로 동작
- [ ] `docker compose logs worker`에 뉴스 수집 작업이 한 번씩만 찍힘
- [ ] 앱 로그인 후 `/api/v1/trading/status`의 `worker_alive`가 `true`
