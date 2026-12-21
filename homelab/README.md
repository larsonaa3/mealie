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
Mealie works with any OpenAI-compatible API, and Ollama provides one. Everything runs on your server, free.

**Pick a model.** It must handle images (for photo imports) and fit in your RAM:

| Model | Download | RAM needed | Notes |
|---|---|---|---|
| `gemma3:4b` | ~3.3 GB | ~6 GB | **Start here.** One model for text and photos. |
| `qwen2.5vl:7b` | ~6 GB | ~10 GB | Better at handwriting and messy cookbook scans. |

Newer small vision models come out often: check https://ollama.com/search?c=vision.

```bash
docker compose exec ollama ollama pull gemma3:4b
```

**Connect it in Mealie.** Go to *Group Settings → AI* and add a provider:

| Field | Value |
|---|---|
| Name | `Ollama` |
| Base URL | `http://ollama:11434/v1` |
| API key | `ollama` (any text; Mealie requires one, Ollama ignores it) |
| Model | `gemma3:4b` |

Set it as the **default provider** and the **image provider**, then click **Test**.

**Using an NVIDIA GPU (e.g. GTX 1080, 8 GB VRAM)**
1. Driver: Pascal cards (GTX 10-series) are only supported up to the **580** driver branch. Newer
   branches drop them, so install `nvidia-driver-580` (or your distro's 580 "legacy" package) and hold it there.
   Check with `nvidia-smi`.
2. Install the NVIDIA Container Toolkit, run `sudo nvidia-ctk runtime configure --runtime=docker`, and restart Docker.
3. Uncomment the `deploy:` GPU block under `ollama` in `docker-compose.yml`, then `docker compose up -d`.
4. Run an import, then `docker compose exec ollama ollama ps`. The PROCESSOR column should say `100% GPU`.
   If it shows a CPU/GPU split, the model plus context doesn't fit in VRAM: lower `OLLAMA_CONTEXT_LENGTH`
   to `8192` in `.env`, or use a smaller model.

With 8 GB of VRAM, a ~7-8B vision model at the default 4-bit size fits (for example `qwen2.5vl:7b`, or a newer
Qwen vision model of similar size; use an *instruct* tag rather than a *thinking* one, which is slower).

**Ollama installed on the host instead of in Docker?** Comment out the `ollama` service, make Ollama listen
on all interfaces (`OLLAMA_HOST=0.0.0.0` in its systemd service), and use Base URL
`http://host.docker.internal:11434/v1` in Mealie.

**Video imports (optional).** Ollama can't turn speech into text, so video imports need a small
Whisper server. See [Importing from videos](#6-importing-from-videos) below.

**What to expect from a small local model**
- **Speed:** with CPU only, a photo or video import takes about 30 seconds to a few minutes. A GPU makes it near-instant (see the commented block in `docker-compose.yml`).
- **Accuracy:** good on typed and printed recipes, weaker on messy handwriting. Check the result before saving. If handwriting is poor, try `qwen2.5vl:7b`.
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
1. Start it:
   ```bash
   docker compose --profile whisper up -d
   docker compose logs -f whisper     # first start downloads the model; wait for "Application startup complete"
   ```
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
Everything lives in `homelab/data/` (`data/ollama` is just downloaded models and can be re-pulled). Mealie also has **Settings → Backups** (one-click zip). Copy either off the server regularly.

## Updating
Read the release notes, bump `MEALIE_VERSION` in `.env`, then `docker compose pull && docker compose up -d`.
