# Running Mealie on a home server

## 1. Start it
```bash
cd homelab
cp .env.example .env        # set POSTGRES_PASSWORD (openssl rand -hex 24) and BASE_URL
docker compose up -d
```
Open `http://<server-ip>:9925`. Default login: `changeme@example.com` / `MyPassword`. **Change it right away.**

## 2. Reach it from anywhere (pick one)
**Cloudflare Tunnel (public URL, no router changes, needs a domain on Cloudflare)**
1. Cloudflare dashboard → Zero Trust → Networks → Tunnels → Create tunnel (type: cloudflared).
2. Copy the token into `CLOUDFLARE_TUNNEL_TOKEN` in `.env`.
3. Add a public hostname, e.g. `recipes.yourdomain.com` → service `http://mealie:9000`.
4. Set `BASE_URL=https://recipes.yourdomain.com`, then `docker compose --profile tunnel up -d`.
5. Optional but recommended: add a Cloudflare Access policy so only your email can reach the login page.

**Tailscale (private, simplest, no domain needed)**
Install Tailscale on the server and your phone/laptop, then open `http://<server-tailscale-name>:9925`.
Only your own devices can reach it.

## 3. Adding recipes
| Method | How |
|---|---|
| Manual | **+ Create → Create Recipe** |
| Website link | **+ Create → Import from URL** (bulk URL import also available). Works on most recipe sites; with an OpenAI key, sites without structured data are read by AI. |
| Photo of a recipe card / cookbook page | **+ Create → Create from Image** (needs `OPENAI_API_KEY`). Handwriting works. |
| From your phone | Install Mealie as a PWA (browser → "Add to Home Screen"); on Android, share a link straight to it. iOS: use the Shortcut in the Mealie docs. |
| Video | See note below. |

**Video links:** pasting a YouTube/TikTok/Instagram link into Import from URL only works when the recipe is written in the
page/description. Recipes that are only spoken in the video are not handled yet. That would be a custom feature
(transcript → AI → recipe).

## 4. Backups
Everything lives in `homelab/data/`. Mealie also has **Settings → Backups** (one-click zip). Copy either off the server regularly.

## Updating
Read the release notes, bump `MEALIE_VERSION` in `.env`, then `docker compose pull && docker compose up -d`.
