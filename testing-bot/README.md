# YouTube Premium sandbox

Separate from the existing root bot. No payments, passwords, or actual activation. Demo order state is in memory and resets on restart.

## Railway
Connect this repository to a separate service. Set Root Directory to `/testing-bot` and use its Dockerfile. Add `BOT_TOKEN` as a Railway service variable (create a separate bot using @BotFather). Optionally set `TEST_USER_ID` to your numeric Telegram ID for private testing. Run only one polling instance per token. Do not commit tokens to GitHub.

## Local
Python 3.12; no third-party dependencies. `python bot.py --self-test` for offline assertions; set `BOT_TOKEN` and run `python bot.py` to start polling.
