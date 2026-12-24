# News and stock alerts

Checks world news and US stocks about three times an hour on GitHub's computers, and sends the biggest ones to your phone.
Your PC can be off. It costs nothing.

## Setup (about 20 minutes, once)

### 1. Phone app
1. Install **ntfy** from Google Play. You don't need an account.
2. On your PC, open a terminal in this folder and run `.venv\Scripts\python app.py keys`.
   It prints two values. Keep them in your password manager and don't share them.
3. In ntfy, tap **+**, type the `NTFY_TOPIC` value exactly, and subscribe.

### 2. Free stock data
1. **Alpaca** (prices): sign up at https://alpaca.markets and stay on **paper trading**, which uses no real money.
   Create an API key in the paper dashboard. You get a key and a secret. The secret is shown only once.
2. **Finnhub** (company size, news): sign up at https://finnhub.io for the free personal plan and copy the API key.

News alerts work without these two, so you can add them later.

### 3. Put the project on GitHub
1. At https://github.com/new create a **public** repository called `news-alerts`. Don't add any files to it.
2. In the terminal, run these with your GitHub name filled in. A sign-in window opens the first time.
   - `git remote add origin https://github.com/YOUR-NAME/news-alerts.git`
   - `git push -u origin main`

### 4. Add the private values
In the repository: **Settings → Secrets and variables → Actions → New repository secret**. Add each one:

| Name | Value |
|---|---|
| `NTFY_TOPIC` | from step 1 |
| `DASHBOARD_KEY` | from step 1 |
| `ALPACA_KEY` | Alpaca key |
| `ALPACA_SECRET` | Alpaca secret |
| `FINNHUB_KEY` | Finnhub key |

### 5. Turn on the dashboard
**Settings → Pages → Source → GitHub Actions**.

### 6. Test it
1. **Actions → News and stock alerts → Run workflow**, tick the test box, and run. Your phone should buzz within two minutes.
2. Run it again with the box **unticked**. This is a real run.
3. On your phone, open `https://YOUR-NAME.github.io/news-alerts/#DASHBOARD_KEY`, with your name and your key filled in.
   You only need the key the first time. After that the plain address works on that phone.

## Good to know
- **Change settings:** edit `config.yaml` on GitHub and commit. The next run uses it.
- **Timing:** GitHub can start runs late, or skip one. The summary goes out on the first run after 08:00.
- **Repeats:** a story stays blocked while 4 or more outlets keep covering it, and for 3 days after. A stock can alert once
  per trading day in each direction. If it is unclear whether an alert arrived, it is not sent again.
- **Public repo:** anyone can see the code and `config.yaml`, including the watchlist. The dashboard data and alert history are
  encrypted. If the dashboard key leaks, delete the `data` branch and set a new key. This also clears the memory of sent alerts.
- **Preview on your PC:** `.venv\Scripts\python app.py preview` prints alerts and sends nothing.
- **Tests:** `.venv\Scripts\python -m unittest`
