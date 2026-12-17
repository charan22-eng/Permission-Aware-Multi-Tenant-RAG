"""Issue a short-lived token locally. Never expose this utility as a service."""
import argparse
import time

import jwt
from dotenv import load_dotenv

load_dotenv()
from app.access import identity, signing_key


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tenant")
    parser.add_argument("user")
    parser.add_argument("roles", nargs="*")
    args = parser.parse_args()
    who = identity(args.tenant, args.user, args.roles)
    now = int(time.time())
    print(jwt.encode({"tenant_id": who.tenant, "user_id": who.user, "roles": list(who.roles),
                      "iat": now, "exp": now + 900}, signing_key(), algorithm="HS256"))


if __name__ == "__main__":
    main()
