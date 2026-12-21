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

## 3. Local AI with Ollama (no OpenAI key needed)
Mealie works with any OpenAI-compatible API, and Ollama provides one. This server already runs
Ollama in the separate `ai-stack` compose (on the GTX 1080, shared with Open WebUI), so Mealie just
connects to it — no Ollama is started here. (`ai-stack` must be up; this compose joins its
`ai-stack_default` network to reach it.)

**Connect it in Mealie.** Go to *Group Settings → AI* and add a provider:

| Field | Value |
|---|---|
| Name | `Ollama` |
| Base URL | `http://ollama:11434/v1` |
| API key | `ollama` (any text; Mealie requires one, Ollama ignores it) |
| Model | `qwen2.5vl:7b` |

Set it as the **default provider** and the **image provider**, then click **Test**.

**The model.** `qwen2.5vl:7b` (a ~7B vision model, ~6 GB) is already pulled in the ai-stack and runs
on the GPU — it handles both text and photo/video imports. To change it, pull into that stack
(`docker exec ollama ollama pull <model>`) and pick a *vision* model (https://ollama.com/search?c=vision);
with 8 GB VRAM a ~7-8B 4-bit vision model fits. Use an *instruct* tag, not a *thinking* one (slower).

**Forking this without a separate Ollama?** Add your own `ollama` service to this compose (GPU example:
see the `ai-stack` compose or this branch's history) and point the Base URL above at it. On Pascal cards
(GTX 10-series) hold the driver at the **580** branch — newer branches drop support.

**Video imports (optional).** Ollama can't turn speech into text, so video imports need a small
Whisper server. See [Importing from videos](#6-importing-from-videos) below.

**What to expect from a small local model**
- **Speed:** on the GPU, photo/video imports are near-instant; CPU-only would be 30 seconds to a few minutes.
- **Accuracy:** good on typed and printed recipes, weaker on messy handwriting. Check the result before saving.
- **Timeouts:** each provider has a 300-second timeout. Raise it in the provider settings if a slow server cuts off imports.

## 4. Adding recipes
| Method | How |
|---|---|
| Manual | **+ Create → Create Recipe** |
| Website link | **+ Create → Import from URL**. If a site has no structured recipe data, AI reads the page. |
| Photo(s) of a recipe card or cookbook page | **+ Create → Import with AI** → add images. Several photos count as pages of one recipe. |
| Video (YouTube, Instagram, TikTok…) | **+ Create → Import with AI** → paste the link (needs an audio provider). |
| Pasted text / notes | **+ Create → Import with AI** → paste into Content |
| From your phone | Install Mealie as a PWA (browser → "Add to Home Screen"). To skip copy-paste, see the shortcut tip under [Importing from videos](#6-importing-from-videos). |

## 5. Importing from Airtable
Export each Airtable view as CSV (view menu → **Download CSV**). Then, in Mealie, go to
**Profile → API Tokens** and create a token.

```bash
cd homelab
export MEALIE_TOKEN=<your token>
uv run airtable_import.py Recipes.csv --url http://localhost:9925 --dry-run   # preview, changes nothing
uv run airtable_import.py Recipes.csv --url http://localhost:9925             # import
uv run airtable_import.py Recipes.csv --url http://localhost:9925 --ai        # also read photo/video-only rows with AI
```
(`uv` installs `requests` automatically. Without uv: `pip install requests` and use `python3`.)

- **Photo links expire.** Airtable attachment links in a CSV only work for a few hours. The script prints
  the expiry time; if it has passed, download a fresh CSV.
- Recipes that already exist (same name) are skipped, so it's safe to re-run. Use `--only "name"` for one recipe.
- Ingredients and steps are split from your text automatically. The original text is kept as a note on each recipe.
  Afterwards, open a recipe → **Edit → Parse** to turn ingredient lines into amounts, units and foods.
- `--ai` sends only the rows with no recipe text (just a screenshot or video link) through Import with AI.
  `--ai-all` sends every row through AI instead of the built-in splitter.

## 6. Importing from videos
Mealie downloads the video (YouTube, TikTok, Instagram, Facebook and most other sites), then builds the
recipe from the video's caption/description plus what's said in it. Most YouTube videos have subtitles,
which Mealie uses directly. Everything else is transcribed by Whisper.

### Set up Whisper (once)
1. Start it, then install the model (the `latest-cpu` image does **not** auto-download it):
   ```bash
   docker compose --profile whisper up -d
   docker compose logs -f whisper     # wait for "Application startup complete", then Ctrl-C

   # one-time: download the transcription model (~460 MB, persists in the whisper-models volume)
   docker compose exec mealie curl -s -X POST \
     "http://whisper:8000/v1/models/Systran%2Ffaster-whisper-small"
   # -> {"message":"Model 'Systran/faster-whisper-small' downloaded"}
   ```
   (`%2F` is the URL-encoded `/` in the model id; match `WHISPER_MODEL` in `.env` if you changed it.)
   From now on, include `--profile whisper` whenever you run `docker compose up -d`, or add
   `COMPOSE_PROFILES=whisper` to `.env` so it's always included.
2. In Mealie, go to **Group Settings → AI** and **add a provider**:

   | Field | Value |
   |---|---|
   | Name | `Whisper` |
   | Base URL | `http://whisper:8000/v1` |
   | API key | `whisper` (anything; Mealie requires one) |
   | Model | `Systran/faster-whisper-small` (or whatever `WHISPER_MODEL` is in `.env`) |

3. Set **Audio provider** to `Whisper` and save. Keep Ollama as the **default** and **image** provider.
4. Click **Test** on the Whisper provider. Test it *after* step 3: only then does Mealie test it as a transcriber.

### Import a video
- **Create → Import with AI**, paste the video link, and click import. You can add text too, such as
  "the video says 2 tbsp but I use 1", and it takes priority over the video.
- **Create → Import from URL** also works with video links.
- On your phone: in TikTok/Instagram/YouTube, tap **Share → Copy link**, then paste it into Mealie.
- **Shortcut tip:** opening `https://<your-mealie>/g/<group>/r/create/url?recipe_import_url=<video link>`
  opens Import from URL with the link already filled in; you just tap Import. `<group>` is in the address bar
  when you browse Mealie (usually `home`). An iPhone Shortcut or the Android "HTTP Shortcuts" app can build
  this from the share menu (URL-encode the video link).

A short video usually takes a minute or two. Mealie shows progress: downloading, transcribing,
building the recipe.

### If a video won't import
- **"Video" isn't recognized:** check Group Settings → AI has an audio provider set. Without one,
  Mealie treats the link as a normal web page.
- **Instagram / private / age-restricted videos:** these need you to be signed in. Export your browser's
  cookies for that site to a `cookies.txt` file (with a "Get cookies.txt" browser extension), put it in
  `homelab/data/mealie/`, and add `YTDLP_COOKIEFILE: /app/data/cookies.txt` to the `mealie` service's
  `environment` in `docker-compose.yml`. Cookies expire, so you'll need to export them again now and then.
- **A link fails to download:** open it in a browser and paste the full URL it lands on. If many
  videos from one site fail, the site probably changed; updating Mealie updates its video downloader (yt-dlp).
- **The recipe comes out vague:** videos that only show the recipe on screen, without saying it or
  writing it in the caption, can't be read this way. Take screenshots and use Import with AI with images.
- See what happened: `docker compose logs mealie whisper --tail 100`.

## 7. Backups
Everything lives in `homelab/data/` — `data/mealie` (files/images) and `data/postgres` (the recipe database, the source of truth). The easiest backup is Mealie's **Settings → Backups** (one-click zip); copy it off the server regularly. For Postgres directly: `docker compose exec postgres pg_dump -U mealie mealie > mealie.sql`.

## Updating
Read the release notes, bump `MEALIE_VERSION` in `.env`, then `docker compose pull && docker compose up -d`.
