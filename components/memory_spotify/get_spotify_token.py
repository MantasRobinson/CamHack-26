#!/usr/bin/env python3
import base64, json, urllib.parse, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

CLIENT_ID = input("Paste SPOTIFY_CLIENT_ID: ").strip()
CLIENT_SECRET = input("Paste SPOTIFY_CLIENT_SECRET: ").strip()
REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = " ".join([
    "playlist-read-private",
    "playlist-modify-private",
    "playlist-modify-public",
    "streaming",
    "user-modify-playback-state",
    "user-read-playback-state",
])

auth_code = None


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global auth_code
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        auth_code = query.get("code", [None])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<h2>Authorized! You can close this tab and check your terminal.</h2>")

    def log_message(self, format, *args):
        pass


auth_url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
    "client_id": CLIENT_ID,
    "response_type": "code",
    "redirect_uri": REDIRECT_URI,
    "scope": SCOPES,
})

print("\nOpening Spotify authorization in your browser...")
print("If it does not open automatically, paste this URL:\n" + auth_url + "\n")
webbrowser.open(auth_url)

server = HTTPServer(("127.0.0.1", 8888), CallbackHandler)
server.handle_request()

if not auth_code:
    raise SystemExit("Authorization failed: no code received.")

creds = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
body = urllib.parse.urlencode({
    "grant_type": "authorization_code",
    "code": auth_code,
    "redirect_uri": REDIRECT_URI,
}).encode()

req = urllib.request.Request(
    "https://accounts.spotify.com/api/token",
    data=body,
    headers={
        "Authorization": f"Basic {creds}",
        "Content-Type": "application/x-www-form-urlencoded",
    },
)
with urllib.request.urlopen(req) as resp:
    tokens = json.loads(resp.read().decode())

# Verify token works and check Premium status
me_req = urllib.request.Request(
    "https://api.spotify.com/v1/me",
    headers={"Authorization": f"Bearer {tokens['access_token']}"},
)
with urllib.request.urlopen(me_req) as resp:
    me = json.loads(resp.read().decode())

print(f"\nAuthenticated as: {me.get('display_name')} (plan: {me.get('product')})")
print("\n--- Copy into your .env file (DO NOT commit to Git) ---")
print(f"SPOTIFY_CLIENT_ID={CLIENT_ID}")
print(f"SPOTIFY_CLIENT_SECRET={CLIENT_SECRET}")
print(f"SPOTIFY_REFRESH_TOKEN={tokens['refresh_token']}")    