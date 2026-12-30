#!/usr/bin/env python3
"""Create local runtime configuration without storing secrets in Git/image."""
import getpass
import os
from pathlib import Path
import secrets
import string

path = Path(__file__).resolve().parent / ".env"

def main():
    if path.exists():
        print(".env already exists. Edit it manually; no secrets changed.")
        return
    key = getpass.getpass("Gemini API key (optional now; required for real tasks): ").strip()
    if any(c not in string.ascii_letters + string.digits + "_-" for c in key):
        raise SystemExit("Unexpected API key characters. Edit .env manually if needed.")
    alphabet = string.ascii_letters + string.digits
    password = "".join(secrets.choice(alphabet) for _ in range(8))
    token = secrets.token_urlsafe(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(f"GOOGLE_API_KEY={key}\nVNC_PASSWORD={password}\nSPARKY_TOKEN={token}\n"
                  "AGENT_MODEL=gemini-3.5-flash-lite\nVNC_RESOLUTION=1280x720\nAGENT_OBJECTIVE=\n")
    print("Created .env. Keep it private; use SPARKY_TOKEN and VNC_PASSWORD from it to sign in locally.")

if __name__ == "__main__":
    main()

