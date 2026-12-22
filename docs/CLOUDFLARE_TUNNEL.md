# Remote Access via Cloudflare Tunnel (Zero Port Forwarding)

JobFlow AI can be accessed securely from outside your home network over HTTPS **without** opening ports on your router and **without** migrating to a cloud database.

## Prerequisites

1. A domain managed by Cloudflare (free plan works).
2. `cloudflared` installed on your host machine.
3. **Mandatory security settings in `.env`:**

```env
BIND_HOST=127.0.0.1
VNC_BIND_HOST=127.0.0.1
INITIAL_ADMIN_PASSWORD=<strong-unique-password>
ALLOWED_HOSTS=jobs.yourdomain.com
```

> [!WARNING]
> Always keep `VNC_BIND_HOST=127.0.0.1` so noVNC (`:6080`) is never exposed directly to the public internet. Expose only port `8000` (the Web Panel) behind Cloudflare Tunnel + password authentication.

## Quick Tunnel Setup

```bash
# 1. Authenticate cloudflared
cloudflared tunnel login

# 2. Create a named tunnel
cloudflared tunnel create jobflow

# 3. Route your subdomain to the tunnel
cloudflared tunnel route dns jobflow jobs.yourdomain.com

# 4. Run the tunnel pointing at localhost:8000
cloudflared tunnel run --url http://127.0.0.1:8000 jobflow
```

## Verify

1. Open `https://jobs.yourdomain.com/api/health` — confirm `"status": "ok"` and `"security_mode": "password"`.
2. Sign in with your owner password (stored as an `HttpOnly; SameSite=Lax` cookie).
