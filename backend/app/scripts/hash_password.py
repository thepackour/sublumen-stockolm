"""Print a bcrypt hash for ADMIN_PASSWORD_HASH.

Usage: python -m app.scripts.hash_password
"""
from getpass import getpass

from app.core.security import hash_password


def main():
    password = getpass("관리자 비밀번호: ")
    if len(password) < 10:
        raise SystemExit("비밀번호는 10자 이상으로 정해 주세요.")
    if password != getpass("한 번 더 입력: "):
        raise SystemExit("두 비밀번호가 다릅니다.")
    print(hash_password(password))


if __name__ == "__main__":
    main()
