"""Print a new TOTP secret and its otpauth:// URI for ADMIN_TOTP_SECRET.

Usage: python -m app.scripts.new_totp_secret you@example.com
"""
import sys

import pyotp


def main():
    account = sys.argv[1] if len(sys.argv) > 1 else "admin"
    secret = pyotp.random_base32()
    print("ADMIN_TOTP_SECRET=" + secret)
    print(pyotp.TOTP(secret).provisioning_uri(name=account, issuer_name="Stock-olm"))


if __name__ == "__main__":
    main()
