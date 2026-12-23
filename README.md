# Portfolio Compass — Mobile App

This turns your Portfolio Compass dashboard into an installable Android app (APK).

There are **two parts**, and you set them up once:

1. **The data server** — your `compass_server.py`, hosted free in the cloud so your
   phone can get live prices/analysis without your PC being on.
2. **The app** — a thin Android wrapper around your dashboard that talks to that server.

You'll do three things: **(A) deploy the server**, **(B) put the server's URL in the app**,
**(C) build the APK on GitHub and install it**. ~20–30 minutes, no tools to install on your PC.

---

## A. Deploy the data server (free, on Render)

Render's free tier runs Python servers at no cost. (Railway, Fly.io, etc. work too — any
host that runs a Flask app. Instructions below are for Render.)

1. Go to **https://render.com** and sign up (free; sign in with your GitHub account).
2. Push **this whole folder** to a GitHub repo first (see step C1 below — you need the repo
   for both the server and the app). The server lives in the `server/` subfolder.
3. In Render: **New ➜ Web Service ➜ Build and deploy from a Git repository**, pick your repo.
4. Render should auto-detect the settings from `server/render.yaml`. If it asks, set:
   - **Root Directory:** `server`
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn compass_server:app --bind 0.0.0.0:$PORT --workers 1 --timeout 120`
   - **Instance type:** Free
5. Click **Create Web Service**. First build takes ~3–5 min.
6. When it's live you'll get a URL like **`https://portfolio-compass-server.onrender.com`**.
   Open `https://<that-url>/health` in a browser — you should see
   `{"ok": true, "service": "portfolio-compass", ...}`. **Copy that base URL** (no trailing slash).

> **Free-tier note:** the server **sleeps after 15 min of inactivity**. The first request
> after it sleeps takes ~50 seconds to wake it. The app knows this — it shows
> "waking data server…" and waits — so just give it a minute on first open. After that
> it's fast until it idles again. (If you want it always-on, Render's paid tier is ~$7/mo,
> or use a free "cron ping" service like cron-job.org to hit `/health` every 10 min.)

> **Gold/silver note:** the cloud server skips the AuraGold browser-scrape (too heavy for the
> free tier) and uses the free spot-price fallback instead. Everything else — stocks, mutual
> funds, crypto, indices, scores, annual reports — works fully.

---

## B. Put the server URL in the app

Open **`app/src/main/java/com/compass/tracker/Config.java`** and change the one line:

```java
public static final String SERVER_URL = "https://portfolio-compass-server.onrender.com";
```

Use **your** Render URL from step A6. **https://**, **no trailing slash**. Save the file.

---

## C. Build the APK on GitHub (no Android tools needed)

1. **Create a GitHub repo** and push this folder to it. From this folder on your PC:
   ```bash
   git init
   git add .
   git commit -m "Portfolio Compass mobile app"
   git branch -M main
   git remote add origin https://github.com/pechaathu/portfolio-compass-app.git
   git push -u origin main
   ```
   (Create the empty repo first at https://github.com/new — name it whatever you like.)

2. The push **automatically triggers the build** (see `.github/workflows/build.yml`).
   Go to your repo's **Actions** tab — you'll see a run called "Build APK" in progress
   (~3–5 min). You can also start it manually with **Run workflow**.

3. When it finishes (green check), get the APK two ways:
   - **Releases:** the build attaches `PortfolioCompass.apk` to a release tagged `latest`
     — open your repo's **Releases** page **on your phone's browser** and download it directly.
   - **Artifacts:** or, on the Actions run's summary page, download the
     `PortfolioCompass-APK` artifact (a zip containing the APK).

4. **Install on your phone:** open the downloaded `PortfolioCompass.apk`. Android will ask you
   to allow "install from unknown sources / this source" — allow it, then tap Install.
   (This is normal for apps not from the Play Store.)

5. Open the app. First launch: it loads your dashboard and wakes the server (give it ~a minute).
   Go to **Import** and load your Groww order-history files exactly like on desktop. Your data
   lives on the phone (in the app's storage) — holdings, transactions, Gold Chit, targets all persist.

---

## Updating later

- **Changed the dashboard** (`pc.html`)? Replace `app/src/main/assets/index.html` with the new
  version, commit, and push — GitHub rebuilds the APK. Reinstall it over the old one (your data stays).
- **Changed the server** (`compass_server.py`)? Push it; Render auto-redeploys.
- **Moved the server** to a new URL? Update `Config.java`, push, reinstall.

---

## What's where

```
compass-app/
├─ server/                     ← deploy THIS folder to Render
│  ├─ compass_server.py         (your data server, now cloud-ready)
│  ├─ requirements.txt          (Python deps)
│  ├─ render.yaml               (Render auto-config)
│  ├─ Procfile / runtime.txt    (for Railway/Heroku-style hosts)
│
├─ app/                         ← the Android app
│  ├─ src/main/assets/index.html   (your dashboard, bundled into the app)
│  ├─ src/main/java/.../Config.java     ← YOUR SERVER URL GOES HERE
│  ├─ src/main/java/.../MainActivity.java (the WebView shell)
│  └─ src/main/AndroidManifest.xml
│
├─ .github/workflows/build.yml  ← builds the APK automatically on push
├─ gradlew / gradle/            ← build wrapper (don't touch)
└─ README.md                    ← this file
```

## Honest limitations

- The **free Render tier sleeps** — first open after idle is slow (~50s). Handled gracefully,
  but it's the main trade-off of "free".
- **Gold/silver** uses a spot-price fallback on the cloud (no AuraGold scrape).
- The APK is **debug-signed** — perfect for installing on your own phone, but not for the
  Play Store. That's by design; it needs no key management from you.
- The dashboard runs in a WebView, so it behaves like the desktop version. Your data is stored
  **on the phone** — back it up occasionally with the dashboard's **Export** button
  (saves an Excel/JSON file to your Downloads).
