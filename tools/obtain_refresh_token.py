"""OAuth2 Reddit refresh token helper. Adapted from reddit-mod-from-discord."""

from __future__ import annotations

import random
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import praw
from dotenv import load_dotenv

load_dotenv()

import os

CLIENT_ID = os.environ.get("REDDIT_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("REDDIT_CLIENT_SECRET", "")
REDIRECT_URI = os.environ.get("REDDIT_REDIRECT_URI", "http://localhost:8080")
USER_AGENT = os.environ.get("REDDIT_USER_AGENT", "reddit-wiki-linker/0.1 token-helper")

SCOPES = ["read", "submit", "identity", "wikiread"]


def _receive_connection(host: str, port: int) -> socket.socket:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(1)
    client, _ = server.accept()
    server.close()
    return client


def _send_response(client: socket.socket, message: str) -> None:
    body = f"<html><body><p>{message}</p></body></html>"
    response = (
        f"HTTP/1.1 200 OK\r\n"
        f"Content-Type: text/html\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"\r\n"
        f"{body}"
    )
    client.sendall(response.encode())
    client.close()


def main() -> None:
    if not CLIENT_ID or not CLIENT_SECRET:
        print("Error: REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET must be set in .env")
        sys.exit(1)

    reddit = praw.Reddit(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        user_agent=USER_AGENT,
    )

    state = str(random.randint(0, 65000))
    auth_url = reddit.auth.url(duration="permanent", scopes=SCOPES, state=state)

    print(f"Open this URL in your browser:\n\n  {auth_url}\n")
    print("Waiting for redirect...")

    parsed = urlparse(REDIRECT_URI)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8080

    client = _receive_connection(host, port)
    data = client.recv(4096).decode("utf-8")

    # Parse the GET request line
    request_line = data.split("\r\n")[0]
    path = request_line.split(" ")[1]
    params = parse_qs(urlparse(path).query)

    if "error" in params:
        _send_response(client, f"Error: {params['error'][0]}")
        print(f"Error from Reddit: {params['error'][0]}")
        sys.exit(1)

    received_state = params.get("state", [""])[0]
    if received_state != state:
        _send_response(client, "State mismatch! Possible CSRF attack.")
        print("Error: State mismatch!")
        sys.exit(1)

    code = params.get("code", [""])[0]
    if not code:
        _send_response(client, "No code received.")
        print("Error: No authorization code received.")
        sys.exit(1)

    refresh_token = reddit.auth.authorize(code)
    _send_response(client, "Authorization successful! You can close this tab.")

    print(f"\nSuccess! Add this to your .env:\n\n  REDDIT_REFRESH_TOKEN={refresh_token}\n")


if __name__ == "__main__":
    main()
