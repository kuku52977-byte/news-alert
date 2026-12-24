# News and stock alerts

Checks US stocks about three times an hour on GitHub's computers. Your phone gets a message only when a stock is affected.
World news is on the dashboard.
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

Phone alerts need both. Without them only the world news on the dashboard works.

### 3. Put the project on GitHub
1. At https://github.com/new create a **public** repository called `news-alert`. Don't add any files to it.
2. In the terminal, run these with your GitHub name filled in. A sign-in window opens the first time.
   - `git remote add origin https://github.com/YOUR-NAME/news-alert.git`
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
3. On your phone, open `https://YOUR-NAME.github.io/news-alert/#DASHBOARD_KEY`, with your name and your key filled in.
   You only need the key the first time. After that the plain address works on that phone.

## What you get on your phone
- **A company event that moved the price:** boss leaving, contract won or lost, weak outlook, lawsuit, recall, takeover and so on.
  The price must have moved 2% or more for your watchlist, or 5% or more for other big companies.
- **A big move on its own:** 5% for your watchlist, 10% for others. If no article explains it, it says "No clear reason found."
- **In each message:** the headline, today's move, how that kind of news usually affects a price, and how many analysts say
  buy, hold or sell. This is general information. It does not predict the price or tell you what to do.
- **Morning summary:** only on days when something was held back overnight or by the daily limit.

The app finds events by the wording of English headlines, so it will miss some and sometimes misread one. Tap to read the article.

## Good to know
- **Change settings:** edit `config.yaml` on GitHub and commit. The next run uses it.
- **Timing:** GitHub can start runs late, or skip one. A summary goes out on the first run after 08:00.
- **Repeats:** a world story (if you switch those on) stays blocked while 4 or more outlets keep covering it, and for 3 days after. A stock can alert once
  per trading day in each direction, and the same kind of event at one company stays quiet until it is out of the news for 5 days. If it is unclear whether an alert arrived, it is not sent again.
- **Public repo:** anyone can see the code and `config.yaml`, including the watchlist. The dashboard data and alert history are
  encrypted. If the dashboard key leaks, delete the `data` branch and set a new key. This also clears the memory of sent alerts.
- **Preview on your PC:** `.venv\Scripts\python app.py preview` prints alerts and sends nothing.
- **Tests:** `.venv\Scripts\python -m unittest`
